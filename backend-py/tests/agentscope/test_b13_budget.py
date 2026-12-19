"""B13 工具步预算：ReActConfig.max_iters 由 MAX_TOOL_STEPS 决定，超限以 ExceedMaxIters 停止。"""
import json
import pathlib
import sqlite3
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine.agentscope_adapter import AgentScopeEngine
from opendesign_backend.domains.assistant_engine.assistant_tools import CanvasScope, build_ops_tools
from opendesign_backend.domains.ops.factory import build_ops_registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class LoopModel(ChatModelBase):
    """永远返回工具调用（不给最终文本），触发 max_iters 预算。"""
    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="loop",
                         stream=False, parameters=LoopModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()
        self.cnt = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        self.cnt += 1
        return ChatResponse(content=[ToolCallBlock(id=f"tc{self.cnt}", name="canvas.get",
                                                   input=json.dumps({"canvasId": "c1"}))],
                            is_last=True, usage=None)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_max_iters_budget_stops_loop(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    registry = build_ops_registry()
    tools = build_ops_tools(registry, conn, uid, "sess", "turn", CanvasScope("c1"))
    engine = AgentScopeEngine(LoopModel(), tools, "助手", max_iters=2)
    events = []
    async for e in engine.reply_stream("读画布"):
        events.append(e)
    kinds = [e.kind for e in events]
    assert "error" in kinds
    assert any(e.data.get("reason") == "exceed_max_iters" for e in events if e.kind == "error")
    tool_calls = [e for e in events if e.kind == "tool_call"]
    assert len(tool_calls) <= 3  # 预算限制工具步数，不会无限循环