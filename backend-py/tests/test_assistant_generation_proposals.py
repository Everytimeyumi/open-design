"""助手生成提案的权限矩阵与公开投影：generation_capabilities 判定、
public_generation_proposal 投影，以及 submit 侧的续跑交叉校验。

覆盖：
- 谁可以提出生成方案、谁只有 external submit；
- 公开投影去掉 pricing/estimate，模型可见 JSON 与回合缓存同样干净；
- targets 比较忽略费用字段，但真实参数被篡改仍然拒绝；
- 没有停泊的 external 提交时不武装 continuation（不产生孤儿续跑）。
"""
import json
import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from opendesign_backend.domains import modelconfig, workspace
from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.assistant_engine import assistant_chat, assistant_generation_proposals, assistant_tools
from opendesign_backend.domains.assistant_engine.agent_registry import Agent, BUILTIN_DIRECTOR_ID
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.generation import order_store as generation_order_store
from opendesign_backend.domains.generation import submit as generation_submit
from opendesign_backend.domains.operations.registry import Op
from opendesign_backend.domains.operations.errors import OperationError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


@pytest.fixture(autouse=True)
def managed_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENDESIGN_MEDIA_BASE_URL", "https://example.test")
    modelconfig.ProviderConfig(str(tmp_path)).save(json.dumps({
        "channels": [{"id": "opendesign", "apiKey": "managed-test-key", "baseUrl": "https://example.test"}]
    }).encode())


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _agent(agent_id, tool_mode="edit", members=(), builtin=False):
    return Agent(agent_id=agent_id, name=agent_id, tool_mode=tool_mode,
                 team_member_ids=tuple(members), builtin=builtin)


# ---- 权限矩阵 ----

def test_director_solo_can_propose_and_submit():
    allow_generation, allow_proposals = assistant_chat.generation_capabilities(
        _agent(BUILTIN_DIRECTOR_ID, "director"), (), "canvas")
    assert (allow_generation, allow_proposals) == (True, True)


def test_editable_custom_assistant_can_propose_but_not_submit():
    allow_generation, allow_proposals = assistant_chat.generation_capabilities(
        _agent("agent_custom", "edit"), (), "canvas")
    assert allow_generation is False
    assert allow_proposals is True


def test_team_leader_can_propose_but_not_submit():
    leader = _agent("agent_team", "edit", members=["agent_member"])
    allow_generation, allow_proposals = assistant_chat.generation_capabilities(
        leader, [_agent("agent_member", "read")], "canvas")
    assert allow_generation is False
    assert allow_proposals is True


def test_preset_proposals_require_edit_access():
    assert assistant_chat.generation_capabilities(_agent("agent_read", "read"), (), "canvas") == (False, False)
    assert assistant_chat.generation_capabilities(
        _agent("preset-agent", "edit", builtin=True), (), "canvas") == (False, True)
    assert assistant_chat.generation_capabilities(
        _agent("preset-agent", "edit", builtin=True), (), "read-only") == (False, False)


def test_team_member_cannot_propose():
    leader = _agent("agent_team", "edit", members=["agent_member"])
    members = [_agent("agent_member", "edit")]
    assert assistant_chat.generation_capabilities(leader, members, "canvas") == (False, True)
    # 成员身份不因自身可编辑而拿到提案权：只有领导持有工具。
    assert assistant_chat.generation_capabilities(members[0], members, "canvas") == (False, False)


def test_readonly_permission_mode_blocks_proposals():
    assert assistant_chat.generation_capabilities(
        _agent("agent_custom", "edit"), (), "read-only") == (False, False)


# ---- 公开投影 ----

def _payload():
    return {
        "proposalId": "prop-1",
        "orderId": "prop-1",
        "kind": "image",
        "nodeIds": ["n1"],
        "model": "seedream",
        "modelKey": "opendesign::seedream",
        "pricing": {"currency": "CNY"},
        "estimate": {"amount": 1.8},
        "status": "pending",
        "targets": [{
            "nodeId": "n1", "title": "首帧", "kind": "image", "model": "seedream",
            "modelKey": "opendesign::seedream", "prompt": "猫", "parameters": {"count": "1"},
            "referenceNodeIds": [], "estimate": {"amount": 1.8},
        }],
        "order": {
            "orderId": "prop-1", "pricing": {"currency": "CNY"}, "estimate": {"amount": 1.8},
            "targets": [{"nodeId": "n1", "prompt": "猫", "estimate": {"amount": 1.8}}],
            "targetViews": [{"nodeId": "n1", "estimate": {"amount": 1.8}}],
        },
    }


def test_public_projection_drops_cost_fields():
    public = assistant_generation_proposals.public_generation_proposal(_payload())
    assert "pricing" not in public
    assert "estimate" not in public
    assert "estimate" not in public["targets"][0]
    assert "pricing" not in public["order"]
    assert "estimate" not in public["order"]
    assert "estimate" not in public["order"]["targets"][0]
    assert "estimate" not in public["order"]["targetViews"][0]
    # 执行必需字段保留
    assert public["proposalId"] == "prop-1"
    assert public["targets"][0]["prompt"] == "猫"
    assert public["targets"][0]["parameters"] == {"count": "1"}


def test_public_projection_is_idempotent():
    once = assistant_generation_proposals.public_generation_proposal(_payload())
    twice = assistant_generation_proposals.public_generation_proposal(once)
    assert once == twice


def test_public_projection_keeps_non_dict_payload():
    assert assistant_generation_proposals.public_generation_proposal(None) is None
    assert assistant_generation_proposals.public_generation_proposal("x") == "x"


class _FakeRegistry:
    """最小注册表：只跑一个提案 op，回执里带费用字段。"""

    def __init__(self, result):
        self.ops = {
            "canvas.generation.propose": Op(
                id="canvas.generation.propose", summary="冻结生成单", read_only=True,
                scope="canvas", assistant_canvas=True, assistant_proposal=True,
                params=b'{"type":"object","properties":{}}'),
        }
        self._result = result

    def execute(self, req, conn, binder, turn_guard=None):
        return SimpleNamespace(result=self._result, replayed=False)


@pytest.mark.asyncio
async def test_tool_result_and_turn_cache_are_public(conn):
    payload = _payload()
    tools = assistant_tools.build_ops_tools(
        _FakeRegistry(payload), conn, "u1", "s1", "t1",
        assistant_tools.CanvasScope("c1", "canvas"), allow_generation=False, allow_proposals=True)
    tool = next(item for item in tools if item.name == "canvas.generation.propose")
    raw = await tool.handler(canvasId="c1", nodeIds=["n1"], kind="image")
    decoded = json.loads(raw)
    assert "pricing" not in decoded
    assert "estimate" not in decoded
    assert "estimate" not in decoded["targets"][0]
    cached = assistant_tools.take_turn_proposals("t1")
    assert len(cached) == 1
    assert "pricing" not in cached[0]
    assert "estimate" not in cached[0]


# ---- 续跑交叉校验与 targets 比较 ----

def _seed_order(conn, user_id, turn_id, canvas_id):
    order = {
        "orderId": "prop-1", "proposalId": "prop-1", "canvasId": canvas_id,
        "canvasRevision": 1, "modelConfigRevision": 1, "callerKind": "assistant",
        "approvalMode": "ask", "status": "pending", "kind": "image",
        "model": "seedream", "modelKey": "opendesign::seedream",
        "pricing": {"currency": "CNY"},
        "note": "", "nodeIds": ["n1"],
        "targets": [{
            "nodeId": "n1", "title": "首帧", "kind": "image", "model": "seedream",
            "modelKey": "opendesign::seedream", "prompt": "猫", "parameters": {"count": "1"},
            "referenceNodeIds": [], "estimate": {"amount": 1.8},
        }],
        "sourceTurnId": turn_id, "createdAt": "2026-01-01 00:00:00.000000+00:00",
        "updatedAt": "2026-01-01 00:00:00.000000+00:00",
    }
    generation_order_store.upsert_generation_order(conn, user_id, order)
    return order


def _seed_turn(conn, user_id, canvas_id, session_id="s1"):
    doc = {"id": canvas_id, "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "猫", "model": "opendesign::seedream"}}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, user_id, json.dumps(doc).encode())
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, user_id, canvas_id, TURN, {"permission_mode": "canvas"}, reader, session_id)
    return assistant_turns._row(conn, TURN)


def _public_target():
    """前端回传的公开 targets：没有 estimate。"""
    return [{"nodeId": "n1", "title": "首帧", "kind": "image", "model": "seedream",
             "modelKey": "opendesign::seedream", "prompt": "猫", "parameters": {"count": "1"},
             "referenceNodeIds": []}]


def test_targets_comparison_ignores_cost_fields():
    approved = {"n1": {"nodeId": "n1", "prompt": "猫", "parameters": {"count": "1"},
                        "estimate": {"amount": 1.8}}}
    requested = {"n1": {"nodeId": "n1", "prompt": "猫", "parameters": {"count": "1"}}}
    assert generation_submit._targets_match(approved, requested) is True


def test_targets_comparison_still_rejects_tampered_parameters():
    approved = {"n1": {"nodeId": "n1", "prompt": "猫", "parameters": {"count": "1"},
                        "estimate": {"amount": 1.8}}}
    requested = {"n1": {"nodeId": "n1", "prompt": "狗", "parameters": {"count": "1"}}}
    assert generation_submit._targets_match(approved, requested) is False


def test_parked_submit_ids_only_from_parked_calls(conn):
    from opendesign_backend.domains.assistant_engine import assistant_agent_state
    assistant_agent_state.ensure_tables(conn)
    conn.execute("INSERT INTO assistant_agent_states (session_id, user_id, state_json, reply_id, "
                 "parked_tool_calls_json, updated_at) VALUES (?,?,?,?,?,?)",
                 ("s1", "u1", "{}", "r1", json.dumps([
                     {"id": "call-1", "name": "canvas.generation.submit",
                      "input": json.dumps({"proposalId": "prop-1", "canvasId": "c1"})},
                 ]), "2026-01-01 00:00:00.000000+00:00"))
    conn.commit()
    assert generation_submit.parked_submit_proposal_ids(conn, "s1") == {"prop-1"}
    assert generation_submit.parked_submit_proposal_ids(conn, "s2") == set()


def _stub_submit(monkeypatch, armed):
    order = {"orderId": "prop-1", "proposalId": "prop-1", "status": "approved"}
    monkeypatch.setattr(generation_submit, "submit_generation",
                        lambda *args, **kwargs: {"taskIds": ["task-1"], "orderId": "prop-1", "order": order})
    monkeypatch.setattr(generation_submit, "_ensure_production_continuation",
                        lambda *args, **kwargs: armed.append(args) or "cont-1")


def test_propose_only_turn_never_arms_continuation(conn, monkeypatch):
    user_id = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    turn = _seed_turn(conn, user_id, "c1")
    session_id = turn["durable_session_id"]
    _seed_order(conn, user_id, TURN, "c1")
    armed = []
    _stub_submit(monkeypatch, armed)
    outcome = generation_submit.confirm_and_submit_production(
        conn, user_id, TURN, "c1", "prop-1", _public_target(), "image", ["n1"],
        session_id, True, data_dir=None)
    # 没有停泊的 external 提交 → 不武装 continuation
    assert armed == []
    assert not outcome.get("continuationId")


def test_parked_submit_turn_arms_continuation(conn, monkeypatch):
    from opendesign_backend.domains.assistant_engine import assistant_agent_state
    user_id = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    turn = _seed_turn(conn, user_id, "c1")
    session_id = turn["durable_session_id"]
    _seed_order(conn, user_id, TURN, "c1")
    assistant_agent_state.ensure_tables(conn)
    conn.execute("INSERT INTO assistant_agent_states (session_id, user_id, state_json, reply_id, "
                 "parked_tool_calls_json, updated_at) VALUES (?,?,?,?,?,?)",
                 (session_id, user_id, "{}", "r1", json.dumps([
                     {"id": "call-1", "name": "canvas.generation.submit",
                      "input": json.dumps({"proposalId": "prop-1", "canvasId": "c1"})},
                 ]), "2026-01-01 00:00:00.000000+00:00"))
    conn.commit()
    armed = []
    _stub_submit(monkeypatch, armed)
    outcome = generation_submit.confirm_and_submit_production(
        conn, user_id, TURN, "c1", "prop-1", _public_target(), "image", ["n1"],
        session_id, True, data_dir=None)
    assert len(armed) == 1
    assert outcome.get("continuationId") == "cont-1"


def test_confirm_rejects_scope_change(conn, monkeypatch):
    user_id = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    _seed_turn(conn, user_id, "c1")
    _seed_order(conn, user_id, TURN, "c1")
    armed = []
    _stub_submit(monkeypatch, armed)
    with pytest.raises(OperationError) as ei:
        generation_submit.confirm_and_submit_production(
            conn, user_id, TURN, "c1", "prop-1", _public_target(), "image", ["n2"], "s1", False)
    assert ei.value.reason == "production_changed"
