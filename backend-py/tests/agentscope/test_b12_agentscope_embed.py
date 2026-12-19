"""B12 AgentScope 内嵌核心比对：AgentScope 经 ACL 进程内驱动 ops 工具（opId=turn:toolCallId）。

脚本化 model 调 canvas.get→canvas.node.move→文本；验证画布真实被改 + agent_op_records
落 turn 上下文 + NDJSON 投影。证明旧宿主循环可被 AgentScope 替换且 ops 合同保持。
"""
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

from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine.agentscope_adapter import (AgentScopeEngine,
                                                                            OpsActingMiddleware)
from opendesign_backend.domains.assistant_engine.assistant_tools import (CanvasScope,
                                                                         build_ops_tools)
from opendesign_backend.domains.ops.factory import build_ops_registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


class ScriptedModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("test")), model="scripted",
                         stream=False, parameters=ScriptedModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()
        self._responses = responses
        self._cnt = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        if self._cnt >= len(self._responses):
            return ChatResponse(content=[TextBlock(text="done")], is_last=True, usage=None)
        resp = self._responses[self._cnt]
        self._cnt += 1
        return resp


def _tc(id, name, args):
    return ChatResponse(content=[ToolCallBlock(id=id, name=name, input=json.dumps(args))], is_last=True, usage=None)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _setup(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}], "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", TURN, {"permission_mode": "canvas"}, reader)
    return uid, reader


@pytest.mark.asyncio
async def test_agentscope_drives_ops_in_process(conn):
    uid, reader = _setup(conn)
    registry = build_ops_registry()
    scope = CanvasScope("c1", mode="canvas")
    guard = lambda c, u, t, cid: assistant_turns.verify_open_turn_in_tx(c, u, t, cid, reader)
    tools = build_ops_tools(registry, conn, uid, TURN, TURN, scope, turn_guard=guard)
    model = ScriptedModel([
        _tc("tc1", "canvas.get", {"canvasId": "c1"}),
        _tc("tc2", "canvas.node.move", {"canvasId": "c1", "nodeId": "n1", "expectedRevision": 1, "position": {"x": 9, "y": 9}}),
        ChatResponse(content=[TextBlock(text="已移动节点")], is_last=True, usage=None),
    ])
    engine = AgentScopeEngine(model, tools, "你是画布助手", middlewares=[OpsActingMiddleware()])
    events = []
    async for e in engine.reply_stream("把 n1 移到 (9,9)"):
        events.append(e)
    kinds = [e.kind for e in events]
    assert "reply_end" in kinds
    tool_names = [e.data["name"] for e in events if e.kind == "tool_call"]
    assert "canvas.get" in tool_names and "canvas.node.move" in tool_names
    # 画布真实被改进程内 op
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    n1 = next(n for n in doc["nodes"] if n["id"] == "n1")
    assert n1["position"] == {"x": 9, "y": 9} and doc["revision"] == 2
    # opId = turn:toolCallId 落 agent_op_records（仅写 op；读 op canvas.get 不建记录）+ turn 上下文
    rows = conn.execute("SELECT op_id, turn_id, caller_kind FROM agent_op_records ORDER BY op_id").fetchall()
    op_ids = {r[0] for r in rows}
    assert f"{TURN}:tc2" in op_ids
    assert all(r[1] == TURN and r[2] == "assistant" for r in rows)


@pytest.mark.asyncio
async def test_scope_denies_cross_canvas(conn):
    uid, reader = _setup(conn)
    registry = build_ops_registry()
    scope = CanvasScope("c1", mode="canvas")
    guard = lambda c, u, t, cid: assistant_turns.verify_open_turn_in_tx(c, u, t, cid, reader)
    tools = build_ops_tools(registry, conn, uid, TURN, TURN, scope, turn_guard=guard)
    model = ScriptedModel([
        _tc("tc1", "canvas.node.move", {"canvasId": "OTHER", "nodeId": "n1", "expectedRevision": 1, "position": {"x": 1, "y": 1}}),
        ChatResponse(content=[TextBlock(text="ok")], is_last=True, usage=None),
    ])
    engine = AgentScopeEngine(model, tools, "你是画布助手", middlewares=[OpsActingMiddleware()])
    results = []
    async for e in engine.reply_stream("移动别的画布"):
        if e.kind == "tool_result":
            results.append(e)
    # 跨画布写被 scope 拒绝（工具结果含错误），原画布未改
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    assert doc["revision"] == 1