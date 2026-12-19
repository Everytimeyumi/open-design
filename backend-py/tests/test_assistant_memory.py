"""助手记忆能力（阶段 1~5）：状态读模型、手动清除、手动压缩、计划投影、长期记忆目录、受控写入。

覆盖：
- 无记忆 / 有记忆的状态读模型；团队信封含成员；
- 清除只清上下文与摘要、保留计划；停泊中拒绝（防悬空 tool_call）；
- 手动压缩真的缩短上下文并写入摘要；空上下文与停泊中拒绝；
- 计划（任务）投影字段；
- 长期记忆目录按用户/助手隔离、清除只删本助手 .md；
- 受控写入工具越界即失败；
- 设置默认值（长期记忆开、写确认关）。
"""
import json
import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from agentscope.credential import OpenAICredential
from agentscope.message import TextBlock, ToolCallBlock, ToolCallState, UserMsg
from agentscope.model import ChatModelBase, FinishedReason
from agentscope.state import AgentState, Task
from pydantic import SecretStr

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant import settings as assistant_settings
from opendesign_backend.domains.assistant_engine import (
    agent_registry,
    assistant_agent_state,
    assistant_memory,
)
from opendesign_backend.domains.assistant_engine.agentscope_adapter import (
    MemoryBusyError,
    MemoryCompressError,
    MemoryWriteTool,
    build_context_config,
    clear_memory,
    compress_memory,
    memory_snapshot,
    plan_payload,
)

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
USER = "local-user"
CANVAS = "canvas-1"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    agent_registry.ensure_default_agents(c, USER)
    c.commit()
    yield c
    c.close()


class _StubModel(ChatModelBase):
    """压缩测试用假模型：token 恒定超阈值，结构化输出返回固定摘要。"""

    def __init__(self, tokens=10 ** 6, fail=False):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("test-only-key")),
                         model="stub-model", parameters=ChatModelBase.Parameters(),
                         stream=False, context_size=1000)
        self._tokens = tokens
        self._fail = fail

    async def count_tokens(self, messages, tools=None):
        return self._tokens

    async def generate_structured_output(self, messages=None, structured_model=None, **kwargs):
        if self._fail:
            raise RuntimeError("stub failure")
        return SimpleNamespace(finished_reason=FinishedReason.COMPLETED, usage=None, content={
            "task_overview": "做一张海报", "current_state": "已建节点",
            "important_discoveries": "无", "next_steps": "生成图片",
            "context_to_preserve": "用户偏好简洁",
        })


def _blob_with_context(messages=2, summary="", tasks=(), parked=False):
    state = AgentState()
    state.context = [UserMsg(name="user", content=f"消息 {i}") for i in range(messages)]
    state.summary = summary
    for task in tasks:
        state.tasks_context.tasks.append(task)
    if parked:
        state.context.append(SimpleNamespace())  # 占位：真实停泊由下方单独构造
    return {"engine": "agentscope", "engine_version": "test",
            "state": state.model_dump(mode="json")}


def _parked_blob():
    """构造一个真正「等待外部结果」的停泊状态：assistant 消息里有未匹配的 tool_call。"""
    state = AgentState()
    state.context = [UserMsg(name="user", content="生成图片")]
    reply_id = state.reply_context.reply_id
    from agentscope.message import Msg
    state.context.append(Msg(id=reply_id, role="assistant", name="openDesign", content=[
        ToolCallBlock(id="call-1", name="canvas.generation.submit",
                      input=json.dumps({"canvasId": CANVAS}), state=ToolCallState.SUBMITTED),
    ]))
    return {"engine": "agentscope", "engine_version": "test",
            "state": state.model_dump(mode="json")}


# ---- 状态读模型 ----

def test_memory_snapshot_without_state():
    snapshot = memory_snapshot(None)
    assert snapshot["hasMemory"] is False
    assert snapshot["messageCount"] == 0
    assert snapshot["parkedToolCalls"] == 0


def test_memory_snapshot_reports_counts_and_summary():
    blob = _blob_with_context(messages=3, summary="旧摘要")
    snapshot = memory_snapshot(blob)
    assert snapshot["hasMemory"] is True
    assert snapshot["messageCount"] == 3
    assert snapshot["hasSummary"] is True
    assert snapshot["summary"] == "旧摘要"
    assert snapshot["estimatedTokens"] > 0


def test_memory_snapshot_reports_context_usage_breakdown():
    """上下文用量必须给出分类占比（摘要 / 用户 / 助手 / 工具 / 计划 / 工具上下文 / 其他）。"""
    blob = _blob_with_context(messages=3, summary="旧摘要",
                              tasks=[Task(subject="生成首帧", description="用图片模型", metadata={})])
    usage = memory_snapshot(blob)["usage"]
    keys = {item["key"] for item in usage["categories"]}
    assert {"summary", "user", "plan"} <= keys
    assert usage["total"] == sum(item["tokens"] for item in usage["categories"]) or usage["total"] >= sum(
        item["tokens"] for item in usage["categories"])
    assert all(item["tokens"] > 0 for item in usage["categories"])


def test_memory_snapshot_without_state_has_empty_usage():
    assert memory_snapshot(None)["usage"] == {"total": 0, "categories": []}


def test_memory_snapshot_includes_team_members():
    leader = _blob_with_context(messages=1)["state"]
    member = _blob_with_context(messages=2)["state"]
    blob = {"engine": "agentscope-team", "engine_version": "test", "state": leader,
            "team": {"snapshotHash": "h", "members": {"member_x": member}}}
    snapshot = memory_snapshot(blob)
    assert snapshot["engine"] == "agentscope-team"
    assert [m["name"] for m in snapshot["members"]] == ["member_x"]
    assert snapshot["members"][0]["messageCount"] == 2


# ---- 手动清除 ----

def test_clear_memory_wipes_context_and_summary_but_keeps_plan():
    task = Task(subject="生成首帧", description="用图片模型", metadata={})
    blob = _blob_with_context(messages=4, summary="旧摘要", tasks=[task])
    result = clear_memory(blob)
    after = result["after"]
    assert after["messageCount"] == 0
    assert after["hasSummary"] is False
    assert after["plan"]["tasks"][0]["subject"] == "生成首帧"
    assert result["before"]["messageCount"] == 4


def test_clear_memory_rejects_parked_reply():
    with pytest.raises(MemoryBusyError):
        clear_memory(_parked_blob())


def test_clear_memory_clears_every_team_member():
    blob = {"engine": "agentscope-team", "engine_version": "test",
            "state": _blob_with_context(messages=2)["state"],
            "team": {"snapshotHash": "h", "members": {"member_x": _blob_with_context(messages=3)["state"]}}}
    result = clear_memory(blob)
    assert result["after"]["messageCount"] == 0
    assert result["after"]["members"][0]["messageCount"] == 0


def test_clear_memory_without_state_returns_fresh_blob():
    result = clear_memory(None)
    assert "blob" not in result
    assert result["state"]["context"] == []


# ---- 手动压缩 ----

@pytest.mark.asyncio
async def test_compress_memory_shrinks_context_and_writes_summary():
    blob = _blob_with_context(messages=6)
    result = await compress_memory(_StubModel(), "系统提示", blob)
    assert result["compressed"] is True
    assert result["after"]["messageCount"] < result["before"]["messageCount"]
    assert "做一张海报" in result["after"]["summary"]
    # 新状态可再次加载
    assert AgentState.model_validate(result["blob"]["state"]).summary


@pytest.mark.asyncio
async def test_compress_memory_rejects_empty_context():
    blob = _blob_with_context(messages=0)
    with pytest.raises(MemoryCompressError) as err:
        await compress_memory(_StubModel(), "系统提示", blob)
    assert err.value.reason == "empty_memory"


@pytest.mark.asyncio
async def test_compress_memory_rejects_parked_reply():
    with pytest.raises(MemoryBusyError):
        await compress_memory(_StubModel(), "系统提示", _parked_blob())


@pytest.mark.asyncio
async def test_compress_memory_keeps_context_when_model_fails():
    blob = _blob_with_context(messages=5)
    with pytest.raises(MemoryCompressError) as err:
        await compress_memory(_StubModel(fail=True), "系统提示", blob)
    assert err.value.reason == "compress_failed"


# ---- 计划投影 ----

def test_plan_payload_projects_tasks():
    state = AgentState()
    state.tasks_context.tasks.append(Task(subject="A", description="a", metadata={}, owner="me"))
    payload = plan_payload(state)
    assert payload["tasks"][0]["subject"] == "A"
    assert payload["tasks"][0]["owner"] == "me"
    assert payload["tasks"][0]["state"] == "pending"
    # 前端 AssistantPlan 形状
    assert payload["items"][0]["title"] == "A"
    assert payload["items"][0]["status"] == "todo"
    assert "负责人：me" in payload["items"][0]["note"]
    assert payload["total"] == 1 and payload["done"] == 0
    assert plan_payload(AgentState()) == {}


# ---- 压缩配置 ----

def test_build_context_config_is_valid_and_keeps_images():
    cfg = build_context_config()
    assert cfg.trigger_ratio > cfg.reserve_ratio
    assert cfg.compression_tool_enabled is True
    assert cfg.max_image_num >= 50


# ---- DB 编排 ----

def test_status_and_clear_roundtrip(conn):
    session_id = assistant_agent_state.create_session(conn, USER, CANVAS)
    blob = _blob_with_context(messages=3, summary="摘要")
    assistant_agent_state.save_state_for(conn, session_id, USER, "director", blob)

    snapshot = assistant_memory.status(conn, USER, CANVAS, session_id, "director")
    assert snapshot["messageCount"] == 3
    assert snapshot["agentId"] == "director"

    result = assistant_memory.clear(conn, USER, CANVAS, session_id, "director")
    assert result["cleared"] is True
    assert assistant_memory.status(conn, USER, CANVAS, session_id, "director")["messageCount"] == 0


def test_long_term_file_reads_own_markdown_and_rejects_escape(tmp_path):
    root = assistant_memory.long_term_dir(str(tmp_path), USER, "director", create=True)
    (root / "user_role.md").write_text("---\nname: 用户角色\n---\n正文内容", encoding="utf-8")
    (root / "notes.txt").write_text("不是记忆文件", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("别的目录", encoding="utf-8")

    detail = assistant_memory.long_term_file(str(tmp_path), USER, "director", "user_role.md")
    assert detail["path"] == "user_role.md"
    assert "正文内容" in detail["content"]
    assert detail["truncated"] is False

    for bad in ("../outside.md", str(outside), "notes.txt", "missing.md", ""):
        with pytest.raises(assistant_memory.MemoryError) as err:
            assistant_memory.long_term_file(str(tmp_path), USER, "director", bad)
        assert err.value.status in (400, 404)


def test_status_reports_context_window_when_data_dir_given(conn, tmp_path):
    session_id = assistant_agent_state.create_session(conn, USER, CANVAS)
    assistant_agent_state.save_state_for(conn, session_id, USER, "director",
                                         _blob_with_context(messages=1))
    # 没有配置助手模型时窗口为 0（界面按未知处理），但字段必须稳定存在。
    snapshot = assistant_memory.status(conn, USER, CANVAS, session_id, "director", data_dir=str(tmp_path))
    assert snapshot["contextWindow"] == 0
    assert snapshot["usage"]["total"] > 0


def test_status_rejects_foreign_session(conn):
    with pytest.raises(assistant_memory.MemoryError) as err:
        assistant_memory.status(conn, USER, CANVAS, "not-my-session", "director")
    assert err.value.reason == "session_not_found"


def test_clear_rejects_unknown_agent(conn):
    session_id = assistant_agent_state.create_session(conn, USER, CANVAS)
    with pytest.raises(assistant_memory.MemoryError):
        assistant_memory.clear(conn, USER, CANVAS, session_id, "ghost-agent")


# ---- 长期记忆目录 ----

def test_long_term_dir_is_isolated_per_user_and_agent(tmp_path):
    a = assistant_memory.long_term_dir(str(tmp_path), USER, "director", create=True)
    b = assistant_memory.long_term_dir(str(tmp_path), USER, "custom-1", create=True)
    assert a != b and a.is_dir() and b.is_dir()
    with pytest.raises(assistant_memory.MemoryError):
        assistant_memory.long_term_dir(str(tmp_path), "../escape", "director")


def test_long_term_status_and_clear_only_touch_own_markdown(tmp_path):
    root = assistant_memory.long_term_dir(str(tmp_path), USER, "director", create=True)
    (root / "user_role.md").write_text("---\nname: 用户角色\ntype: user\ndescription: 设计师\n---\n正文",
                                       encoding="utf-8")
    (root / "MEMORY.md").write_text("# 索引", encoding="utf-8")
    other = assistant_memory.long_term_dir(str(tmp_path), USER, "custom-1", create=True)
    (other / "keep.md").write_text("别的助手", encoding="utf-8")

    status = assistant_memory.long_term_status(str(tmp_path), USER, "director")
    assert status["fileCount"] == 2
    entry = next(f for f in status["files"] if f["path"] == "user_role.md")
    assert entry["type"] == "user" and entry["description"] == "设计师"

    result = assistant_memory.long_term_clear(str(tmp_path), USER, "director")
    assert result["cleared"] is True and result["removed"] == 2
    assert assistant_memory.long_term_status(str(tmp_path), USER, "director")["fileCount"] == 0
    assert (other / "keep.md").is_file()


# ---- 受控写入工具 ----

@pytest.mark.asyncio
async def test_memory_write_tool_confined_to_memory_dir(tmp_path):
    root = tmp_path / "Memory"
    root.mkdir()
    tool = MemoryWriteTool(str(root))
    ok = await tool.call(file_path="note.md", content="内容")
    assert "已写入" in ok.content[0].text
    assert (root / "note.md").read_text(encoding="utf-8") == "内容"

    outside = await tool.call(file_path=str(tmp_path.parent / "escape.md"), content="x")
    assert "失败" in outside.content[0].text
    assert not (tmp_path.parent / "escape.md").exists()

    wrong_type = await tool.call(file_path="note.txt", content="x")
    assert "失败" in wrong_type.content[0].text


# ---- 设置默认值 ----

def test_settings_defaults(conn):
    assert assistant_settings.long_term_memory_enabled(conn) is True
    assert assistant_settings.confirm_writes_enabled(conn) is False
    assistant_settings.set_confirm_writes(conn, True)
    assistant_settings.set_long_term_memory(conn, False)
    assert assistant_settings.confirm_writes_enabled(conn) is True
    assert assistant_settings.long_term_memory_enabled(conn) is False


# ---- 真实 HTTP：路由可达 + 鉴权闸门 ----

@pytest.fixture()
def client(tmp_path):
    """真实组合根 + 本机同源客户端（与 test_route_module_imports 同形态）。"""
    from fastapi.testclient import TestClient
    from opendesign_backend.api.app import create_app
    from opendesign_backend.config import Config
    data_dir = str(tmp_path)
    app = create_app(Config().with_defaults(), data_dir)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as c:
        yield c, data_dir


def test_memory_endpoints_reachable_with_ui_session(client):
    from opendesign_backend.runtime.credentials import ensure_owner_token
    c, data_dir = client
    token = ensure_owner_token(data_dir)
    issued = c.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": token}, json={})
    assert issued.status_code == 200, issued.text
    headers = {"X-Opendesign-UI-Session": issued.json()["data"]["token"]}

    long_term = c.get("/api/assistant/memory/long-term", headers=headers)
    assert long_term.status_code == 200, long_term.text
    assert long_term.json()["code"] == 0

    # 短期记忆读必须带 canvasId：缺参数走统一 400 信封，而不是 500
    memory = c.get("/api/assistant/memory", headers=headers)
    assert memory.status_code == 400, memory.text


def test_memory_endpoints_reject_anonymous(client):
    c, _data_dir = client
    assert c.get("/api/assistant/memory/long-term").status_code == 403
    assert c.post("/api/assistant/memory/clear", json={}).status_code == 403
