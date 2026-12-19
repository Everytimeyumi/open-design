"""B15 按回合切换助手：身份投影、上下文分区与团队整链。

导演沿用旧状态表（历史/恢复合同不变）；自定义助手写 assistant_agent_contexts；
团队把领导状态与成员状态装进带快照哈希的信封，成员工具日志不进 turn_end。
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

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import agent_registry
from opendesign_backend.domains.assistant_engine import assistant_chat
from opendesign_backend.domains.assistant_engine import assistant_agent_state
from opendesign_backend.domains.canvas import projects as canvas_projects

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class ScriptModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="script",
                         stream=False, parameters=ScriptModel.Parameters(), context_size=128000)
        self.formatter = OpenAIChatFormatter()
        self.responses = list(responses)
        self.calls = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResponse(content=self.responses[index], is_last=True, usage=None)


def _text(value):
    return [TextBlock(type="text", text=value)]


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.fixture()
def env(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    conn.commit()
    return uid


def _fake_provider(_data_dir):
    return ({"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}, "")


async def _drain(conn, tmp_path, uid, turn_id, agent_id, message="画个分镜"):
    lines = []
    async for line in assistant_chat.run_chat(
            conn, str(tmp_path), uid, "c1", turn_id, message, turn_input={"permission_mode": "canvas"},
            begin_turn=True, agent_id=agent_id):
        lines.append(json.loads(line))
    return lines


def test_snapshot_hash_tracks_team_and_skill_scope():
    leader = agent_registry.Agent(agent_id="team-1", name="组", tool_mode="read",
                                  team_member_ids=("visual-analyst",))
    first = agent_registry.turn_snapshot(None, "", leader, members=[])
    again = agent_registry.turn_snapshot(None, "", leader, members=[])
    assert first == again and len(first["snapshotHash"]) == 64
    changed = agent_registry.turn_snapshot(None, "", leader, members=[agent_registry.Agent(
        agent_id="visual-analyst", name="视觉分析", tool_mode="read")])
    assert changed["snapshotHash"] != first["snapshotHash"]
    assert changed["members"] == [{"agentId": "visual-analyst", "name": "视觉分析", "description": "",
                                   "toolMode": "read", "toolIds": [], "skillIds": ()}]


def test_permission_ceiling_and_skill_scope():
    read = agent_registry.Agent(agent_id="a", name="A", tool_mode="read")
    edit = agent_registry.Agent(agent_id="b", name="B", tool_mode="edit")
    director = agent_registry.Agent(agent_id="director", name="导演", tool_mode="director")
    assert agent_registry.effective_permission_mode("full-access", read) == "read-only"
    assert agent_registry.effective_permission_mode("canvas", read) == "read-only"
    assert agent_registry.effective_permission_mode("full-access", edit) == "canvas"
    assert agent_registry.effective_permission_mode("full-access", director) == "full-access"
    assert agent_registry.effective_permission_mode("bogus", edit) == "canvas"
    assert agent_registry.skill_ids_for_turn(agent_registry.Agent(
        agent_id="all", name="全部", skill_ids="*")) is None
    assert agent_registry.skill_ids_for_turn(read) == set()
    assert agent_registry.skill_ids_for_turn(agent_registry.Agent(
        agent_id="c", name="C", skill_ids=("s1", "s2"))) == {"s1", "s2"}
    assert agent_registry.participant_name("team id!", "member") == "member_team_id_"


def test_state_partition_between_director_and_custom(conn):
    director_blob = {"engine": "agentscope", "state": {"session_id": "s"}}
    custom_blob = {"engine": "agentscope", "state": {"session_id": "s2"}}
    assistant_agent_state.save_state_for(conn, "sess", "u", "director", director_blob)
    assistant_agent_state.save_state_for(conn, "sess", "u", "visual-analyst", custom_blob)
    assert assistant_agent_state.load_state_for(conn, "sess", "director") == director_blob
    assert assistant_agent_state.load_state_for(conn, "sess", "visual-analyst") == custom_blob
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_contexts").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_states").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_custom_agent_turn_identity_and_context_partition(conn, env, monkeypatch, tmp_path):
    uid = env
    agent = agent_registry.create_agent(conn, uid, {"name": "视觉分析二", "toolMode": "read"},
                                        str(tmp_path))
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", _fake_provider)
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: ScriptModel([_text("只读结论")]))
    lines = await _drain(conn, tmp_path, uid, "aaaa000000000001", agent.agent_id)
    end = lines[-1]
    assert end["type"] == "turn_end" and end["status"] == "done"
    assert end["agentId"] == agent.agent_id and end["agentName"] == "视觉分析二"
    assert end["agentKind"] == "custom" and end["permissionMode"] == "read-only"
    assert end["reply"] == "只读结论" and end["toolCalls"] == [] and end["delegations"] == []

    session_id = end["sessionId"]
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_states WHERE session_id = ?",
                        (session_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_contexts "
                        "WHERE session_id = ? AND agent_id = ?",
                        (session_id, agent.agent_id)).fetchone()[0] == 1
    bound = assistant_agent_state.load_turn_agent(conn, "aaaa000000000001")
    assert bound["agentId"] == agent.agent_id and bound["snapshot"]["toolMode"] == "read"


@pytest.mark.asyncio
async def test_director_keeps_legacy_state(conn, env, monkeypatch, tmp_path):
    uid = env
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", _fake_provider)
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: ScriptModel([_text("导演结论")]))
    end = (await _drain(conn, tmp_path, uid, "aaaa000000000002", "director"))[-1]
    assert end["status"] == "done" and end["agentId"] == "director" and end["agentKind"] == "director"
    assert end["permissionMode"] == "canvas"
    session_id = end["sessionId"]
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_states WHERE session_id = ?",
                        (session_id,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_contexts WHERE session_id = ?",
                        (session_id,)).fetchone()[0] == 0


@pytest.mark.asyncio
async def test_team_turn_records_delegation_and_leader_context(conn, env, monkeypatch, tmp_path):
    uid = env
    member = agent_registry.get_agent(conn, uid, "visual-analyst")
    team = agent_registry.create_agent(conn, uid, {
        "name": "分镜组", "toolMode": "read",
        "teamMemberIds": [member.agent_id]}, str(tmp_path))
    leader_model = ScriptModel([
        [ToolCallBlock(id="call-9", name="TeamAssign",
                       input=json.dumps({"member": "member_visual-analyst", "prompt": "看构图"}))],
        _text("团队结论：先定机位"),
    ])
    member_model = ScriptModel([_text("构图偏紧，建议拉开")])
    models = iter([leader_model, member_model])
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", _fake_provider)
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: next(models))

    end = (await _drain(conn, tmp_path, uid, "aaaa000000000003", team.agent_id))[-1]
    assert end["status"] == "done" and end["agentKind"] == "team"
    assert end["reply"] == "团队结论：先定机位"
    assert len(end["delegations"]) == 1
    delegation = end["delegations"][0]
    assert delegation["status"] == "completed" and delegation["reply"] == "构图偏紧，建议拉开"
    assert delegation["memberAgentId"] == "visual-analyst" and delegation["memberName"] == "视觉分析"
    assert delegation["prompt"] == "看构图"
    assert end["toolCalls"] == []

    session_id = end["sessionId"]
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_contexts "
                        "WHERE session_id = ? AND agent_id = ?",
                        (session_id, team.agent_id)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_contexts "
                        "WHERE session_id = ? AND agent_id = ?",
                        (session_id, member.agent_id)).fetchone()[0] == 0
    stored = json.loads(conn.execute("SELECT state_json FROM assistant_agent_contexts "
                                     "WHERE session_id = ? AND agent_id = ?",
                                     (session_id, team.agent_id)).fetchone()[0])
    assert stored["engine"] == "agentscope-team"
    assert stored["team"]["snapshotHash"]
    assert "member_visual-analyst" in stored["team"]["members"]
