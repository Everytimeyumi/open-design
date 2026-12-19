"""助手记忆编排（不 import agentscope：状态操作全部委托 agentscope_adapter）。

四类能力：
1. 记忆状态读模型（条数 / 估算 token / 摘要 / 停泊 / 计划）
2. 手动清除短期记忆（上下文 + 压缩摘要），停泊中拒绝
3. 手动压缩上下文（重建无工具 Agent 跑一次压缩，不产生回合）
4. 长期记忆目录（本地文件式 MEMORY.md）的查看与清除

短期记忆落在 `assistant_agent_states` / `assistant_agent_contexts` 两张表；
长期记忆落在 `<dataDir>/agent-memory/<userId>/<agentId>/Memory/`（用户数据，卸载不删）。
"""
import os
import re
import secrets
import shutil
from pathlib import Path

from . import agent_registry
from . import assistant_agent_state
from . import assistant_sessions

LONG_TERM_ROOT = "agent-memory"
MEMORY_DIRNAME = "Memory"
INDEX_FILENAME = "MEMORY.md"
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MAX_MEMORY_FILES = 500
_MAX_PREVIEW = 400
_MAX_FILE_CHARS = 20000


class MemoryError(Exception):
    """记忆操作的业务错误：reason 为机器码，status 为 HTTP 状态。"""

    def __init__(self, reason, message, status=409):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.status = status


def _require_session(conn, user_id, canvas_id, session_id):
    if not session_id:
        raise MemoryError("session_required", "缺少会话 ID", status=400)
    if not assistant_sessions.owned(conn, user_id, canvas_id, session_id):
        raise MemoryError("session_not_found", "会话不存在", status=404)
    return session_id


def _require_agent(conn, user_id, agent_id):
    try:
        return agent_registry.require_agent(conn, user_id, agent_id or agent_registry.BUILTIN_DIRECTOR_ID)
    except agent_registry.AgentError as err:
        raise MemoryError(err.code, err.message, status=err.status) from err


def _load_blob(conn, session_id, agent_id):
    return assistant_agent_state.load_state_for(conn, session_id, agent_id)


def status(conn, user_id, canvas_id, session_id, agent_id, data_dir=None):
    """记忆状态读模型；无记忆时也返回稳定结构（hasMemory=false）。

    data_dir 传入时附带当前助手模型的上下文窗口（contextWindow），供界面展示窗口占用；
    模型未配置或未声明窗口时为 0，界面按「未知」处理。
    """
    _require_session(conn, user_id, canvas_id, session_id)
    agent = _require_agent(conn, user_id, agent_id)
    blob = _load_blob(conn, session_id, agent.agent_id)
    from .agentscope_adapter import memory_snapshot
    snapshot = memory_snapshot(blob)
    snapshot["agentId"] = agent.agent_id
    snapshot["agentName"] = agent.name
    snapshot["sessionId"] = session_id
    snapshot["contextWindow"] = _context_window(data_dir)
    return snapshot


def _context_window(data_dir):
    if not data_dir:
        return 0
    try:
        from ..assistant.provider import resolve_assistant_provider
        provider, _reason = resolve_assistant_provider(data_dir)
    except Exception:
        return 0
    if not provider:
        return 0
    try:
        return max(0, int(provider.get("contextWindow") or 0))
    except (TypeError, ValueError):
        return 0


def clear(conn, user_id, canvas_id, session_id, agent_id):
    """手动清除短期记忆：只清上下文与压缩摘要，保留会话、历史回合与计划。"""
    _require_session(conn, user_id, canvas_id, session_id)
    agent = _require_agent(conn, user_id, agent_id)
    blob = _load_blob(conn, session_id, agent.agent_id)
    from .agentscope_adapter import MemoryBusyError, clear_memory
    try:
        result = clear_memory(blob)
    except MemoryBusyError as err:
        raise MemoryError("memory_busy", str(err)) from err
    if "blob" not in result:
        # 本来就没有记忆：无需写库，直接返回空快照
        return {"cleared": False, "before": None, "after": None}
    assistant_agent_state.save_state_for(conn, session_id, user_id, agent.agent_id,
                                         result["blob"], reply_id="", parked_tool_calls=None)
    return {"cleared": True, "before": result["before"], "after": result["after"]}


async def compress(conn, data_dir, user_id, canvas_id, session_id, agent_id, instructions=""):
    """手动压缩上下文：需要真实模型请求（走助手模型解析），不产生回合记录。"""
    _require_session(conn, user_id, canvas_id, session_id)
    agent = _require_agent(conn, user_id, agent_id)
    blob = _load_blob(conn, session_id, agent.agent_id)
    from . import assistant_chat
    from .agentscope_adapter import MemoryBusyError, MemoryCompressError, compress_memory
    from ..assistant.provider import resolve_assistant_provider
    provider, reason = resolve_assistant_provider(data_dir)
    if provider is None:
        raise MemoryError("model_not_configured", "助手模型未配置", status=409)
    members = agent_registry.resolve_team(conn, user_id, agent)
    prompt = assistant_chat.system_prompt_for_turn(canvas_id, "canvas", (), agent=agent, members=members)
    from . import turn_budget
    try:
        budget, total = turn_budget.open_budgets(
            data_dir, session_id, "memory-compress-" + secrets.token_hex(8))
        def reserve_request():
            if assistant_chat._budget_enabled(budget.max_requests):
                budget.spend_request()
            total.reserve()
        reserve = reserve_request if (assistant_chat._budget_enabled(budget.max_requests)
                                     or assistant_chat._budget_enabled(total.limit)) else None
        model = assistant_chat._agent_model(data_dir, agent, provider, reserve_request=reserve)
    except turn_budget.BudgetError as err:
        raise MemoryError("budget_exceeded", err.message, status=429) from err
    except Exception as err:
        raise MemoryError("model_unavailable", f"助手模型不可用：{err}") from err
    try:
        result = await compress_memory(model, prompt, blob, instructions=instructions or "")
    except MemoryBusyError as err:
        raise MemoryError("memory_busy", str(err)) from err
    except MemoryCompressError as err:
        raise MemoryError(err.reason, err.message) from err
    except turn_budget.BudgetError as err:
        raise MemoryError("budget_exceeded", err.message, status=429) from err
    assistant_agent_state.save_state_for(conn, session_id, user_id, agent.agent_id,
                                         result["blob"], reply_id="", parked_tool_calls=None)
    return {"compressed": result["compressed"], "before": result["before"], "after": result["after"]}


# ---------------------------------------------------------------------------
# 长期记忆（本地文件式）
# ---------------------------------------------------------------------------

def _safe_segment(value, field):
    text = (value or "").strip()
    if not _SAFE_SEGMENT.match(text):
        raise MemoryError("invalid_" + field, f"非法的 {field}", status=400)
    return text


def long_term_dir(data_dir, user_id, agent_id, *, create=False):
    """长期记忆目录：<dataDir>/agent-memory/<userId>/<agentId>/Memory。"""
    root = Path(data_dir) / LONG_TERM_ROOT / _safe_segment(user_id, "user_id") \
        / _safe_segment(agent_id, "agent_id") / MEMORY_DIRNAME
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _frontmatter(text):
    """只读 frontmatter 的 type / description / name，避免引入额外依赖。"""
    meta = {}
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    if end < 0:
        return meta
    for line in text[3:end].splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key in ("name", "description", "type"):
            meta[key] = value.strip().strip("'\"")
    return meta


def long_term_status(data_dir, user_id, agent_id):
    """列出长期记忆文件（名称 / 类型 / 描述 / 大小 / 更新时间），不读全文。"""
    root = long_term_dir(data_dir, user_id, agent_id)
    files = []
    if root.is_dir():
        for path in sorted(root.rglob("*.md")):
            if len(files) >= _MAX_MEMORY_FILES:
                break
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
                stat = path.stat()
            except OSError:
                continue
            meta = _frontmatter(raw)
            files.append({
                "path": str(path.relative_to(root)),
                "name": meta.get("name") or path.stem,
                "type": meta.get("type") or "",
                "description": meta.get("description") or "",
                "bytes": stat.st_size,
                "updatedAt": int(stat.st_mtime),
                "preview": raw[:_MAX_PREVIEW],
            })
    index = ""
    index_path = root / INDEX_FILENAME
    if index_path.is_file():
        try:
            index = index_path.read_text(encoding="utf-8", errors="replace")[:_MAX_PREVIEW]
        except OSError:
            index = ""
    return {"dir": str(root), "rootPath": str(root.resolve()), "exists": root.is_dir(),
            "fileCount": len(files), "files": files, "index": index,
            "tree": _memory_tree(root, files)}


def _memory_tree(root, files):
    """把长期记忆文件组织成目录树节点（文件夹/文件），路径相对记忆根目录。"""
    resolved_root = root.resolve()
    tree = []
    folders = {}

    def folder_node(relative):
        if not relative:
            return {"kind": "folder", "name": "记忆", "path": "", "children": tree}
        if relative in folders:
            return folders[relative]
        node = {"kind": "folder", "name": Path(relative).name or "记忆", "path": relative,
                "children": []}
        folders[relative] = node
        return node

    for item in sorted(files, key=lambda f: f["path"]):
        relative = item["path"]
        parts = Path(relative).parts
        parent = folder_node("")
        for index in range(len(parts) - 1):
            child = folder_node("/".join(parts[:index + 1]))
            if child not in parent["children"]:
                parent["children"].append(child)
            parent = child
        file_node = {"kind": "file", "name": item["name"], "path": relative,
                     "memoryType": item["type"], "description": item["description"],
                     "bytes": item["bytes"], "updatedAt": item["updatedAt"],
                     "summary": item["preview"][:200]}
        parent["children"].append(file_node)
    # 补充空目录（磁盘上存在但没有任何 .md 的子目录）
    if resolved_root.is_dir():
        try:
            for entry in sorted(root.iterdir()):
                if entry.is_dir():
                    target = entry.resolve()
                    try:
                        inside = target.is_relative_to(resolved_root)
                    except (OSError, ValueError):
                        inside = False
                    if inside and not any(child.get("name") == entry.name
                                          for child in tree if child.get("kind") == "folder"):
                        tree.append({"kind": "folder", "name": entry.name,
                                     "path": entry.name, "children": []})
        except OSError:
            pass

    def sort_nodes(nodes):
        nodes.sort(key=lambda node: (0 if node["kind"] == "folder" else 1, node["name"].lower()))
        for node in nodes:
            if node["kind"] == "folder":
                sort_nodes(node["children"])
    sort_nodes(tree)
    return tree

def long_term_reveal(data_dir, user_id, agent_id, relative_path=""):
    """返回可在系统文件管理器中打开的记忆路径（记忆根目录/子目录/选中文件）。

    路径必须落在该助手记忆目录内；越界（..、绝对路径、软链逃逸）一律拒绝。
    """
    root = long_term_dir(data_dir, user_id, agent_id, create=True)
    resolved_root = root.resolve()
    text = (relative_path or "").strip().replace("\\", "/")
    if not text:
        return {"path": str(resolved_root), "kind": "directory", "root": str(resolved_root)}
    if text.startswith("/") or ".." in Path(text).parts:
        raise MemoryError("invalid_path", "非法的记忆路径", status=400)
    target = (root / text).resolve()
    try:
        inside = target.is_relative_to(resolved_root)
    except (OSError, ValueError):
        inside = False
    if not inside:
        raise MemoryError("invalid_path", "非法的记忆路径", status=400)
    if not target.exists():
        raise MemoryError("memory_file_not_found", "记忆文件或目录不存在", status=404)
    return {"path": str(target), "kind": "file" if target.is_file() else "directory",
            "root": str(resolved_root)}


def long_term_file(data_dir, user_id, agent_id, relative_path):
    """读取单个长期记忆文件的正文（只读，用于界面点开查看）。

    只允许读取本助手记忆目录内的 .md 文件；任何越界（..、绝对路径、软链逃逸）都拒绝。
    """
    root = long_term_dir(data_dir, user_id, agent_id)
    text = (relative_path or "").strip()
    if not text or text.startswith(("/", "\\")) or ".." in Path(text).parts:
        raise MemoryError("invalid_path", "非法的记忆文件路径", status=400)
    target = (root / text).resolve()
    try:
        inside = target.is_relative_to(root.resolve())
    except (OSError, ValueError):
        inside = False
    if not inside or target.suffix.lower() != ".md" or not target.is_file():
        raise MemoryError("memory_file_not_found", "记忆文件不存在或无权访问", status=404)
    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
    except OSError as err:
        raise MemoryError("memory_file_unreadable", "记忆文件读取失败", status=404) from err
    return {
        "path": str(target.relative_to(root.resolve())),
        "name": target.stem,
        "bytes": len(raw.encode("utf-8")),
        "truncated": len(raw) > _MAX_FILE_CHARS,
        "content": raw[:_MAX_FILE_CHARS],
    }


def long_term_clear(data_dir, user_id, agent_id):
    """清除长期记忆：删除该助手记忆目录下的全部 Markdown 文件。

    ⚠️ 删除用户数据（规范 §5.4 G3 / §6 人工卡点）：只删本助手自己的记忆目录，
    不触碰 <dataDir> 下任何其他用户数据；调用点须登记 G3 白名单。
    """
    root = long_term_dir(data_dir, user_id, agent_id)
    if not root.is_dir():
        return {"cleared": False, "removed": 0}
    removed = 0
    for path in list(root.rglob("*")):
        if path.is_file() and path.suffix.lower() == ".md":
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
    return {"cleared": True, "removed": removed, "dir": str(root)}


def long_term_reset_dir(data_dir, user_id, agent_id):
    """测试与迁移用：整体移除该助手的长期记忆目录（同样属删除用户数据）。"""
    root = long_term_dir(data_dir, user_id, agent_id)
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
    return not os.path.exists(root)
