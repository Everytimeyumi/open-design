"""B12 chat 全链路集成实证（run_chat：mock 模型驱动 ops→NDJSON 流→turn_end change→画布改）。"""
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
from opendesign_backend.domains.assistant_engine import assistant_chat
from opendesign_backend.domains.generation.order_store import upsert_generation_order

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class ScriptedModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="scripted",
                         stream=False, parameters=ScriptedModel.Parameters(), context_size=128000)
        self.formatter = OpenAIChatFormatter()
        self.responses = responses
        self.cnt = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        if self.cnt >= len(self.responses):
            return ChatResponse(content=[TextBlock(text="完成")], is_last=True, usage=None)
        r = self.responses[self.cnt]
        self.cnt += 1
        return r


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_run_chat_full_flow(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0,
         "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}], "connections": []}).encode())
    move = ChatResponse(content=[ToolCallBlock(id="tc1", name="canvas.node.move",
                                               input=json.dumps({"canvasId": "c1", "nodeId": "n1",
                                                                 "expectedRevision": 1, "position": {"x": 3, "y": 4}}))],
                        is_last=True, usage=None)
    final = ChatResponse(content=[TextBlock(text="已移动节点 n1")], is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: ScriptedModel([move, final]))
    lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "移动 n1"):
        lines.append(json.loads(line))
    types = [l["type"] for l in lines]
    assert types[0] == "session"
    assert "text_snapshot" in types and "lifecycle" in types and types[-1] == "turn_end"
    turn_end = lines[-1]
    assert turn_end["reply"] == "已移动节点 n1"
    assert turn_end["change"]["revisionAfter"] == 2 and turn_end["change"]["updatedNodeIds"] == ["n1"]
    assert turn_end["outputs"] == []
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    assert doc["nodes"][0]["position"] == {"x": 3, "y": 4} and doc["revision"] == 2


@pytest.mark.asyncio
async def test_run_chat_no_model_graceful(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", lambda data_dir: (None, "model_not_configured"))
    lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "hi"):
        lines.append(json.loads(line))
    assert lines[-1]["type"] == "turn_end" and lines[-1]["status"] == "failed"
    assert lines[-1]["errorReason"] == "model_not_configured"

def test_system_prompt_does_not_hardcode_model_families():
    """宿主提示词只讲画布与工具，不内联模型家族用法（差异归协议/能力层与技能正文）。"""
    prompt = assistant_chat.SYSTEM_PROMPT
    for forbidden in ("H3 系列", "Seedance 2.5", "Kling", "Wan"):
        assert forbidden not in prompt
    assert "生成提示词" in prompt and "弹窗" in prompt
    assert "canvas.generation.propose" in prompt and "付费" not in prompt


def test_submit_proposal_projection_uses_persisted_generation_order(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    upsert_generation_order(conn, uid, {
        "orderId": "prop-test", "proposalId": "prop-test", "canvasId": "c1",
        "canvasRevision": 14, "modelConfigRevision": 2, "callerKind": "assistant",
        "approvalMode": "ask", "status": "pending", "kind": "image",
        "model": "MiniMax H3 Image", "modelKey": "channel::MiniMax/MiniMax-H3-Image",
        "nodeIds": ["n1"], "targets": [{"nodeId": "n1", "kind": "image", "modelKey": "channel::MiniMax/MiniMax-H3-Image"}],
        "createdAt": "2026-11-30T00:00:00Z", "updatedAt": "2026-11-30T00:00:00Z",
    })
    call = {"id": "call-1", "name": "canvas.generation.submit", "input": json.dumps({
        "canvasId": "c1", "proposalId": "prop-test", "nodeIds": ["n1"], "kind": "image",
    })}
    projector = assistant_chat._Projector("s1", "t1", conn=conn, user_id=uid, canvas_id="c1")
    list(projector.project(assistant_chat.EngineEvent("require_external", {"tool_calls": [call]})))

    proposal = projector.proposals[0]
    assert proposal["nodeIds"] == ["n1"]
    assert proposal["modelKey"] == "channel::MiniMax/MiniMax-H3-Image"
    assert proposal["source"] == {"canvasId": "c1", "canvasRevision": 14, "modelConfigRevision": 2}
    assert proposal["targets"][0]["nodeId"] == "n1"
    assert "input" not in proposal


def test_canvas_tools_expose_propose_but_never_submit(tmp_path):
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope, build_ops_tools
    from opendesign_backend.domains.ops.factory import build_ops_registry
    registry = build_ops_registry(tmp_path)
    scope = AssistantScope("c1", "canvas")
    tools = build_ops_tools(registry, None, "u", "s", "t", scope,
                            allow_generation=False, allow_proposals=True)
    names = {tool.name for tool in tools}
    assert "canvas.generation.propose" in names
    assert "canvas.generation.submit" not in names
    without_proposals = build_ops_tools(registry, None, "u", "s", "t", scope,
                                        allow_generation=False, allow_proposals=False)
    assert "canvas.generation.propose" not in {tool.name for tool in without_proposals}
    read_only = build_ops_tools(registry, None, "u", "s", "t", AssistantScope("c1", "read-only"),
                                allow_generation=False, allow_proposals=True)
    assert "canvas.generation.propose" not in {tool.name for tool in read_only}


@pytest.mark.asyncio
async def test_run_chat_propose_projects_pending_order_into_turn_end(conn, monkeypatch, tmp_path):
    from opendesign_backend.domains.generation import propose as generation_propose
    from opendesign_backend.domains.generation.order_store import lookup_generation_order
    from opendesign_backend.domains.operations.registry import Registry
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0,
         "nodes": [{"id": "n1", "type": "image", "title": "猫", "position": {"x": 0, "y": 0},
                    "metadata": {"prompt": "一只猫", "model": "opendesign::seedream"}}],
         "connections": []}).encode())
    snapshot = {"imageModel": "opendesign::seedream", "revision": 3,
                "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream"],
                              "modelAliases": {}, "modelProfiles": [{"model": "seedream", "capability": "image"}]}]}
    registry = Registry()
    generation_propose.register_generation_propose_op(registry, lambda: snapshot, lambda key: None)
    propose = ChatResponse(content=[ToolCallBlock(
        id="tc-prop", name="canvas.generation.propose",
        input=json.dumps({"canvasId": "c1", "nodeIds": ["n1"], "kind": "image"}))],
        is_last=True, usage=None)
    final = ChatResponse(content=[TextBlock(text="方案已准备好，请在弹窗中确认生成。")], is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "build_ops_registry", lambda data_dir: registry)
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: ScriptedModel([propose, final]))
    lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223355", "生成一只猫"):
        lines.append(json.loads(line))
    turn_end = lines[-1]
    assert turn_end["reply"] == "方案已准备好，请在弹窗中确认生成。"
    assert [call["tool"] for call in turn_end["toolCalls"]] == ["canvas.generation.propose"]
    assert len(turn_end["proposals"]) == 1, turn_end["proposals"]
    proposal = turn_end["proposals"][0]
    assert proposal["kind"] == "image"
    assert proposal["targets"][0]["prompt"] == "一只猫"
    order = lookup_generation_order(conn, uid, proposal["proposalId"])
    assert order["status"] == "pending"
    assert order["sourceTurnId"] == "aabbccdd11223355"
