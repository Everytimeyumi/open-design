"""B15 团队引擎（AgentScope TeamPipeline 防腐层）：委派事件、文本隔离、状态信封。

团队不变量：工具表不能含 external；领导只看到成员最终回复；成员正文/工具事件不外泄；
快照哈希不匹配时整套团队状态作废。
"""
import json
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.assistant_engine.agent_registry import participant_name
from opendesign_backend.domains.assistant_engine.agentscope_adapter import AgentScopeTeamEngine
from opendesign_backend.domains.assistant_engine.engine_port import ParticipantSpec, ToolSpec


class ScriptModel(ChatModelBase):
    """按调用顺序回放脚本；用尽后重复最后一条。"""

    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="script",
                         stream=False, parameters=ScriptModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()
        self.responses = list(responses)
        self.calls = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResponse(content=self.responses[index], is_last=True, usage=None)


LEADER = "leader_director"
MEMBER = participant_name("visual-analyst", "member")


def _specs(leader_model, member_model, member_tools=()):
    leader = ParticipantSpec(agent_id="director", asc_name=LEADER, display_name="导演",
                             system_prompt="你是导演", tools=(), model=leader_model)
    member = ParticipantSpec(agent_id="visual-analyst", asc_name=MEMBER, display_name="视觉分析",
                             system_prompt="你是视觉分析", tools=tuple(member_tools),
                             model=member_model, description="看画面")
    return leader, member


def _leader_responses(member=MEMBER, prompt="看这张画"):
    return [
        [ToolCallBlock(id="call-1", name="TeamAssign",
                       input=json.dumps({"member": member, "prompt": prompt}))],
        [TextBlock(type="text", text="团队结论：构图稳定")],
    ]


async def _drain(engine):
    return [event async for event in engine.reply_stream("帮我做分镜")]


@pytest.mark.asyncio
async def test_delegation_round_trip_and_text_isolation():
    leader_model = ScriptModel(_leader_responses())
    member_model = ScriptModel([[TextBlock(type="text", text="主体偏右上，建议左移")]])
    leader, member = _specs(leader_model, member_model)
    engine = AgentScopeTeamEngine(leader, [member], max_iters=6, snapshot_hash="h1")
    events = await _drain(engine)

    starts = [e for e in events if e.kind == "delegate" and e.data["phase"] == "start"]
    ends = [e for e in events if e.kind == "delegate" and e.data["phase"] == "end"]
    assert len(starts) == 1 and len(ends) == 1
    assert starts[0].data["memberAgentId"] == "visual-analyst"
    assert starts[0].data["memberName"] == "视觉分析"
    assert starts[0].data["prompt"] == "看这张画"
    assert starts[0].data["delegationId"] == "call-1"
    assert ends[0].data["status"] == "completed"
    assert ends[0].data["reply"] == "主体偏右上，建议左移"
    assert ends[0].data["delegationId"] == starts[0].data["delegationId"]

    text = "".join(e.data["delta"] for e in events if e.kind == "text_delta")
    assert text == "团队结论：构图稳定"
    assert all(e.kind != "tool_call" for e in events)
    assert [e.kind for e in events].count("reply_end") == 1


@pytest.mark.asyncio
async def test_team_state_envelope_and_snapshot_hash():
    leader, member = _specs(ScriptModel(_leader_responses()), ScriptModel([[TextBlock(text="ok")]]))
    engine = AgentScopeTeamEngine(leader, [member], max_iters=6, snapshot_hash="hash-a")
    await _drain(engine)
    envelope = engine.dump_state()
    assert envelope["engine"] == "agentscope-team"
    assert envelope["team"]["snapshotHash"] == "hash-a"
    assert MEMBER in envelope["team"]["members"]
    leader_session = envelope["state"]["session_id"]
    member_session = envelope["team"]["members"][MEMBER]["session_id"]

    restored = AgentScopeTeamEngine(leader, [member], state_blob=envelope,
                                    max_iters=6, snapshot_hash="hash-a").dump_state()
    assert restored["state"]["session_id"] == leader_session
    assert restored["team"]["members"][MEMBER]["session_id"] == member_session

    reset = AgentScopeTeamEngine(leader, [member], state_blob=envelope,
                                 max_iters=6, snapshot_hash="hash-b").dump_state()
    assert reset["state"]["session_id"] != leader_session


def test_team_toolkit_rejects_external_tools():
    def handler(_input, _ctx):
        return "never"

    external = ToolSpec(name="canvas.submit", description="付费生成", input_schema={},
                        handler=handler, read_only=False, external=True)
    leader, member = _specs(ScriptModel([[TextBlock(text="x")]]),
                            ScriptModel([[TextBlock(text="y")]]), member_tools=(external,))
    with pytest.raises(ValueError, match="external"):
        AgentScopeTeamEngine(leader, [member], snapshot_hash="h")


@pytest.mark.asyncio
async def test_team_assign_is_the_only_external_tool():
    leader, member = _specs(ScriptModel(_leader_responses()), ScriptModel([[TextBlock(text="ok")]]))
    engine = AgentScopeTeamEngine(leader, [member], max_iters=6, snapshot_hash="h")
    await _drain(engine)
    assert await engine._pipeline.leader.toolkit.get_tool("TeamAssign") is not None
    assert engine.parked_tool_calls() == []
