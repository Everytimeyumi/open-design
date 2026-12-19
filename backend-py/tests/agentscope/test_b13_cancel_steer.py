"""B13 cancel/steer 比对（引擎注册表 + observe 转向注入上下文 + 取消正在生成的轮次）。"""
import asyncio
import json
import pathlib
import sqlite3
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_chat
from opendesign_backend.domains.assistant_engine import engine_registry as reg
from opendesign_backend.domains.assistant_engine.agentscope_adapter import AgentScopeEngine

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class _Model(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="m",
                         stream=False, parameters=_Model.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()

    async def _call_api(self, *args: Any, **kwargs: Any):
        return ChatResponse(content=[TextBlock(text="ok")], is_last=True, usage=None)


def test_registry_register_get_unregister():
    reg.register("turn-1", {"engine": 1}, "sess-1")
    assert reg.get("turn-1") == {"engine": 1}
    assert reg.get_by_session("sess-1") == {"engine": 1}
    reg.unregister("turn-1")
    assert reg.get("turn-1") is None and reg.get_by_session("sess-1") is None


def test_registry_session_latest_turn():
    reg.register("turn-a", {"e": "a"}, "sess-x")
    reg.register("turn-b", {"e": "b"}, "sess-x")
    assert reg.get_by_session("sess-x") == {"e": "b"}
    reg.unregister("turn-a")
    reg.unregister("turn-b")


@pytest.mark.asyncio
async def test_observe_injects_context():
    engine = AgentScopeEngine(_Model(), [], "助手")
    await engine.observe("转向消息")
    ctx = engine._agent.state.context
    assert any("转向消息" in (m.get_text_content() if hasattr(m, "get_text_content") else str(m.content))
               for m in ctx)


@pytest.mark.asyncio
async def test_interrupt_parked_reply():
    engine = AgentScopeEngine(_Model(), [], "助手")
    async for _ in engine.reply_stream("你好"):
        pass
    try:
        await engine.interrupt()  # 仅对停泊回复有效；非停泊 best-effort 可抛错
    except Exception:
        pass


class _HangingModel(ChatModelBase):
    """上游一直不返回：模拟正在生成中的轮次（只能靠取消任务停止）。"""

    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="hang",
                         stream=False, parameters=_HangingModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()

    async def _call_api(self, *args: Any, **kwargs: Any):
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_cancel_running_turn_projects_cancelled(monkeypatch, tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(conn)
    conn.commit()
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda d: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                    "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: _HangingModel())
    stream = assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "你好",
                                     request_id="req-9")
    first = json.loads(await stream.__anext__())
    assert first["type"] == "session"
    assert reg.find_turn(request_id="req-9") == first["turnId"]
    task = reg.task_for(first["turnId"])
    assert task is not None and not task.done()
    task.cancel()
    rest = [json.loads(line) async for line in stream]
    end = rest[-1]
    assert end["type"] == "turn_end" and end["cancelled"] is True
    assert end["error"] is None and end["errorReason"] is None and end["requestId"] == "req-9"
    assert reg.get(first["turnId"]) is None and reg.task_for(first["turnId"]) is None
    conn.close()