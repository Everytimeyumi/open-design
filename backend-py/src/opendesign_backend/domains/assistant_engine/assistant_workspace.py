"""助手工作区沙箱（文件/命令工具的根目录与敏感文件守卫）。

根目录可配置（决策 1）：默认 `<dataDir>/assistant-workspace/<userId>/`，用户可在
system_settings 里追加任意用户目录/项目目录（`assistant_workspace_roots:<userId>`）。
所有路径经 realpath 校验必须落在某个根目录内：拒绝 `..`、绝对路径逃逸与符号链接逃逸。
敏感文件/目录黑名单独立于根目录生效。
"""
import json
import os
import re
from pathlib import Path

from ...runtime.dbutil import _db_now

WORKSPACE_ROOT = "assistant-workspace"
_ROOTS_KEY = "assistant_workspace_roots:"
_MAX_ROOTS = 8

_SENSITIVE_NAMES = {
    ".env", ".envrc", ".netrc", ".npmrc", ".pypirc", ".gitconfig", ".gitmodules",
    ".git-credentials", ".settings-key", "agent_owner_token", "agent_host_token",
    "agent_clients.json", "credentials", "credentials.json", "secrets.json",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
}
_SENSITIVE_PREFIXES = (".env.",)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_SENSITIVE_DATABASES = ("open_ai_canvas.db",)
_SENSITIVE_SEGMENTS = {".ssh", ".gnupg", ".aws", ".kube"}


class WorkspaceError(Exception):
    """沙箱越界或敏感路径：message 直接作为工具错误回给模型。"""


def default_root(data_dir, user_id):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(user_id or "local"))[:80] or "local"
    return Path(data_dir) / WORKSPACE_ROOT / safe


def _configured_roots(conn, user_id):
    if conn is None:
        return []
    try:
        row = conn.execute("SELECT value_json FROM system_settings WHERE key = ? LIMIT 1",
                           (_ROOTS_KEY + str(user_id),)).fetchone()
    except Exception:
        return []
    if row is None:
        return []
    try:
        value = json.loads(row[0])
    except (ValueError, TypeError):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def workspace_roots(data_dir, user_id, conn=None, *, create=True):
    """返回 realpath 化的根目录列表：默认根目录排第一，其后是用户配置的目录。"""
    roots = []
    default = default_root(data_dir, user_id)
    if create:
        try:
            default.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    if default.is_dir() or create:
        roots.append(os.path.realpath(str(default)))
    for raw in _configured_roots(conn, user_id):
        try:
            resolved = os.path.realpath(os.path.expanduser(raw))
        except OSError:
            continue
        if os.path.isdir(resolved) and resolved not in roots:
            roots.append(resolved)
    return roots


def list_workspace_roots(conn, data_dir, user_id):
    default = os.path.realpath(str(default_root(data_dir, user_id)))
    configured = [os.path.realpath(os.path.expanduser(path)) for path in _configured_roots(conn, user_id)]
    configured = [path for path in configured if os.path.isdir(path)]
    return {"defaultRoot": default, "roots": [default] + [p for p in configured if p != default],
            "configured": configured}


def set_workspace_roots(conn, data_dir, user_id, roots):
    """保存用户选择的额外工作区目录；只接受已存在的绝对路径目录。"""
    if not isinstance(roots, list):
        raise WorkspaceError("工作区目录必须是列表")
    cleaned = []
    default = os.path.realpath(str(default_root(data_dir, user_id)))
    for raw in roots:
        if not isinstance(raw, str) or not raw.strip():
            raise WorkspaceError("工作区目录无效")
        expanded = os.path.expanduser(raw.strip())
        if not os.path.isabs(expanded):
            raise WorkspaceError("工作区目录必须是绝对路径")
        resolved = os.path.realpath(expanded)
        if resolved == os.path.sep or resolved == os.path.expanduser("~"):
            raise WorkspaceError("不能把根目录或用户主目录直接作为工作区")
        if not os.path.isdir(resolved):
            raise WorkspaceError("工作区目录不存在")
        if resolved != default and resolved not in cleaned:
            cleaned.append(resolved)
    if len(cleaned) > _MAX_ROOTS:
        raise WorkspaceError(f"最多配置 {_MAX_ROOTS} 个工作区目录")
    now = _db_now()
    key = _ROOTS_KEY + str(user_id)
    encoded = json.dumps(cleaned, ensure_ascii=False)
    existing = conn.execute("SELECT key FROM system_settings WHERE key = ? LIMIT 1", (key,)).fetchone()
    if existing is None:
        conn.execute("INSERT INTO system_settings (key,value_json,updated_by,created_at,updated_at) "
                     "VALUES (?,?,?,?,?)", (key, encoded, "", now, now))
    else:
        conn.execute("UPDATE system_settings SET value_json = ?, updated_at = ? WHERE key = ?",
                     (encoded, now, key))
    conn.commit()
    return {"defaultRoot": default, "roots": [default] + cleaned, "configured": cleaned}


def _within(path, root):
    return path == root or path.startswith(root + os.sep)


def is_sensitive(path):
    name = os.path.basename(path).lower()
    if name in _SENSITIVE_NAMES or name.startswith(_SENSITIVE_PREFIXES) or name.endswith(_SENSITIVE_SUFFIXES):
        return True
    if name.startswith(_SENSITIVE_DATABASES):
        return True
    parts = {part.lower() for part in Path(path).parts}
    return bool(parts & _SENSITIVE_SEGMENTS)


def resolve_path(roots, raw_path, *, base_dir=None, for_write=False):
    """把模型给的路径解析到沙箱内的真实绝对路径；越界/敏感路径抛 WorkspaceError。"""
    candidate = (raw_path or "").strip()
    if not candidate:
        raise WorkspaceError("路径不能为空")
    if "\x00" in candidate:
        raise WorkspaceError("路径无效")
    expanded = os.path.expanduser(candidate)
    root_list = [os.path.realpath(root) for root in roots or () if root]
    if not root_list:
        raise WorkspaceError("工作区不可用")
    fallback = base_dir or root_list[0]
    if not os.path.isabs(expanded):
        expanded = os.path.join(fallback, expanded)
    resolved = os.path.realpath(expanded)
    if not any(_within(resolved, root) for root in root_list):
        raise WorkspaceError("路径超出助手工作区范围，已拒绝访问")
    if is_sensitive(resolved):
        raise WorkspaceError("该文件属于敏感文件，助手不能访问")
    if for_write:
        rel_parts = set(Path(resolved).parts)
        if ".git" in rel_parts:
            raise WorkspaceError("不能修改版本库元数据目录")
    return resolved


_MENTION_SUFFIXES = {".md", ".txt", ".json", ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html",
                     ".yaml", ".yml", ".csv", ".toml"}
_SKIP_DIRS = {".git", ".ssh", ".gnupg", ".aws", ".kube", "node_modules", "__pycache__", ".venv",
              "venv", "dist", "build"}


def list_workspace_files(data_dir, user_id, conn=None, limit=200):
    """列出默认工作区内可 @ 引用的文件（相对路径，跳过敏感文件与噪声目录）。"""
    root = os.path.realpath(str(default_root(data_dir, user_id)))
    files = []
    if os.path.isdir(root):
        for current, dirs, names in os.walk(root):
            dirs[:] = [name for name in sorted(dirs) if name not in _SKIP_DIRS and not name.startswith(".")]
            for name in sorted(names):
                if name.startswith("."):
                    continue
                target = os.path.realpath(os.path.join(current, name))
                if not _within(target, root) or is_sensitive(target):
                    continue
                if os.path.splitext(name)[1].lower() not in _MENTION_SUFFIXES:
                    continue
                relative = os.path.relpath(target, root).replace(os.sep, "/")
                if len(relative) > 400:
                    continue
                files.append({"path": relative, "name": name})
                if len(files) >= limit:
                    return {"root": root, "files": files}
    return {"root": root, "files": files}


def default_cwd(roots, base_dir=None):
    root_list = [os.path.realpath(root) for root in roots or () if root]
    if not root_list:
        raise WorkspaceError("工作区不可用")
    if base_dir:
        resolved = os.path.realpath(base_dir)
        if any(_within(resolved, root) for root in root_list):
            return resolved
    return root_list[0]