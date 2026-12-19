"""停泊→恢复：领取续跑后重建 AgentState 并以 resume_external 续跑。

external submit 停泊落盘后 run_resume(results) rehydrate parked AgentState + resume_external →
agent 续跑产 final text → turn_end 留痕（reply 非空、session 首行）。
"""
import json
import pathlib
import sqlite3
from unittest.mock import Mock

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.assistant import continuations as continuations
from opendesign_backend.domains.assistant import continuation_worker as worker
from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_agent_state, assistant_chat, engine_registry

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

    async def _call_api(self, *args, **kwargs):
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
async def test_park_then_resume(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [{"id": "n1", "type": "image"}],
         "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    park = ChatResponse(content=[ToolCallBlock(id="tc-sub", name="canvas.generation.submit",
                                               input=json.dumps({"canvasId": "c1", "nodeIds": ["n1"],
                                                                 "proposalId": "p1"}))],
                        is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "build_model", lambda provider, reserve_request=None: ScriptedModel([park]))
    parked_lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "提交生成"):
        parked_lines.append(json.loads(line))
    session = parked_lines[-1]["sessionId"]
    assert parked_lines[-1]["proposals"]

    final = ChatResponse(content=[TextBlock(text="已提交生成。")], is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "build_model", lambda provider, reserve_request=None: ScriptedModel([final]))
    # claim 插入业务轮次（恢复轮）后 run_resume 续跑。
    from opendesign_backend.domains.assistant import turns
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", "bbccddee11223344", {"permission_mode": "canvas"}, reader)
    conn.execute("UPDATE assistant_turns SET durable_session_id=? WHERE turn_id=?",
                 (session, "bbccddee11223344"))
    conn.commit()
    lines = []
    async for line in assistant_chat.run_resume(conn, str(tmp_path), uid, "c1", "bbccddee11223344", session,
                                                [{"id": "tc-sub", "name": "canvas.generation.submit", "state": "success",
                                                  "output": json.dumps({"orderId": "o1", "status": "submitted"})}]):
        lines.append(json.loads(line))
    assert lines[0]["type"] == "session"
    assert lines[-1]["type"] == "turn_end" and lines[-1]["reply"] == "已提交生成。", lines[-1]


async def _park_submit(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [{"id": "n1", "type": "image"}],
         "connections": []}).encode())
    provider = {"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", lambda data_dir: (provider, ""))
    park = ChatResponse(content=[ToolCallBlock(id="tc-sub", name="canvas.generation.submit",
                                               input=json.dumps({"canvasId": "c1", "nodeIds": ["n1"],
                                                                 "proposalId": "gp-stop"}))],
                        is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "build_model", lambda provider, reserve_request=None: ScriptedModel([park]))
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "提交生成")]
    sid = lines[-1]["sessionId"]
    conn.execute("UPDATE assistant_turns SET state='settled', durable_session_id=? WHERE turn_id='aabbccdd11223344'",
                 (sid,))
    conn.commit()
    view = continuations.arm_continuation(conn, uid, {
        "canvasId": "c1", "sessionId": sid, "sourceTurnId": "aabbccdd11223344",
        "proposalId": "gp-stop", "kind": "image", "nodeIds": ["n1"],
    })
    return uid, sid, view


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["waiting", "claimed", "cancelled"])
async def test_interrupt_parked_closes_external_call_in_all_stop_states(conn, monkeypatch, tmp_path, state):
    uid, sid, view = await _park_submit(conn, monkeypatch, tmp_path)
    if state == "claimed":
        monkeypatch.setattr(continuations, "_continuation_results", lambda conn, row: (["task-1"], ["n1"], None))
        continuations.claim_continuation(conn, uid, view["id"], expected_revision=view["revision"],
                                         lease_owner="worker-test")
    elif state == "cancelled":
        continuations.cancel_continuations(conn, uid, "c1", sid, False)
    before_state, before_reply, parked = assistant_agent_state.load_resume(conn, sid)
    assert parked and before_reply

    assert await worker.interrupt_parked(conn, str(tmp_path), uid, "c1", sid, view["requestId"]) is True

    after_state, after_reply, parked = assistant_agent_state.load_resume(conn, sid)
    assert parked == [] and after_reply == before_reply
    assert after_state != before_state
    row = conn.execute("SELECT state FROM assistant_continuations WHERE id=?", (view["id"],)).fetchone()
    assert row[0] == state


@pytest.mark.asyncio
async def test_resume_stop_before_register_never_calls_model_and_fences_turn(conn, monkeypatch, tmp_path):
    uid, sid, view = await _park_submit(conn, monkeypatch, tmp_path)
    monkeypatch.setattr(continuations, "_continuation_results", lambda conn, row: (["task-1"], ["n1"], None))
    claimed, needed = continuations.claim_continuation(conn, uid, view["id"], expected_revision=view["revision"])
    assert needed
    continuations.verify_continuation(conn, uid, view["id"], claimed["turnId"], sid)
    engine_registry.remember_stop("c1", sid, claimed["requestId"])
    forbidden = Mock(side_effect=AssertionError("model must not start after stop"))
    monkeypatch.setattr(assistant_chat, "build_model", forbidden)

    lines = [json.loads(line) async for line in assistant_chat.run_resume(
        conn, str(tmp_path), uid, "c1", claimed["turnId"], sid, [], request_id=claimed["requestId"])]

    forbidden.assert_not_called()
    assert lines[-1]["status"] == "unanswered" and lines[-1]["cancelled"] is True
    assert conn.execute("SELECT continuation_invalidated FROM assistant_turns WHERE turn_id=?",
                        (claimed["turnId"],)).fetchone()[0] == 1
    assert conn.execute("SELECT state FROM assistant_turns WHERE turn_id=?",
                        (claimed["turnId"],)).fetchone()[0] == "settled"


@pytest.mark.asyncio
async def test_resume_initialization_error_still_finalizes_turn(conn, monkeypatch, tmp_path):
    uid, sid, view = await _park_submit(conn, monkeypatch, tmp_path)
    monkeypatch.setattr(continuations, "_continuation_results", lambda conn, row: (["task-1"], ["n1"], None))
    claimed, needed = continuations.claim_continuation(conn, uid, view["id"], expected_revision=view["revision"])
    assert needed
    forbidden = Mock(side_effect=AssertionError("model must not start"))
    monkeypatch.setattr(assistant_chat, "build_model", forbidden)
    monkeypatch.setattr(assistant_chat, "build_ops_registry",
                        Mock(side_effect=RuntimeError("injected initialization failure")))

    lines = [json.loads(line) async for line in assistant_chat.run_resume(
        conn, str(tmp_path), uid, "c1", claimed["turnId"], sid, [],
        request_id=claimed["requestId"], expected_resume={
            "replyId": assistant_agent_state.load_resume(conn, sid)[1],
            "parkedToolCalls": assistant_agent_state.load_resume(conn, sid)[2], "results": []})]

    forbidden.assert_not_called()
    assert lines[-1]["type"] == "turn_end"
    assert lines[-1]["status"] == "unanswered" and lines[-1]["errorReason"] == "model_error"
    assert conn.execute("SELECT state FROM assistant_turns WHERE turn_id=?",
                        (claimed["turnId"],)).fetchone()[0] == "settled"
    assert assistant_agent_state.list_turns(conn, sid)
