"""B12 external 停泊/恢复矩阵：直接驱动真实 AgentScope 引擎，不经过 HTTP。"""
import copy
import json
from collections import deque
from typing import Any

import agentscope
import pytest
from agentscope.credential import OpenAICredential
from agentscope.event import ReplyEndEvent, RequireExternalExecutionEvent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.tool import ToolBase
from pydantic import BaseModel, SecretStr

from opendesign_backend.domains.assistant_engine import agentscope_adapter as adapter
from opendesign_backend.domains.assistant_engine.engine_port import ToolSpec

TOOL_NAME = "external.spend"
OTHER_TOOL_NAME = "external.other"
INPUT_SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "string"}},
    "required": ["value"],
}


class ScriptedModel(ChatModelBase):
    """真实 ChatModelBase 脚本模型，并记录每次实际模型调用及其输入。"""

    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(
            credential=OpenAICredential(api_key=SecretStr("test")),
            model="scripted",
            stream=False,
            max_retries=0,
            parameters=self.Parameters(),
            context_size=8000,
        )
        self.formatter = OpenAIChatFormatter()
        self.responses = deque(responses)
        self.call_count = 0
        self.inputs = []

    async def _call_api(self, *args: Any, **kwargs: Any) -> ChatResponse:
        self.call_count += 1
        self.inputs.append(copy.deepcopy(kwargs["messages"]))
        if not self.responses:
            raise AssertionError("ScriptedModel received an unexpected extra call")
        return self.responses.popleft()


def _text_response(text: str) -> ChatResponse:
    return ChatResponse(content=[TextBlock(text=text)], is_last=True, usage=None)


def _call_response(*calls: tuple[str, str, dict]) -> ChatResponse:
    return ChatResponse(
        content=[
            ToolCallBlock(id=call_id, name=name, input=json.dumps(arguments))
            for call_id, name, arguments in calls
        ],
        is_last=True,
        usage=None,
    )


def _result(
    call_id: str,
    *,
    name: str = TOOL_NAME,
    state: str = "success",
    output: str = "external output",
) -> dict:
    return {"id": call_id, "name": name, "state": state, "output": output}


def _build_engine(responses, names=(TOOL_NAME,)):
    handler_calls = []

    def handler(**kwargs):
        handler_calls.append(kwargs)
        raise AssertionError("external tool handler must not run inside the agent")

    tools = [
        ToolSpec(
            name=name,
            description="Scripted external tool",
            input_schema=INPUT_SCHEMA,
            handler=handler,
            external=True,
        )
        for name in names
    ]
    model = ScriptedModel(responses)
    engine = adapter.AgentScopeEngine(model, tools, "external resume test")
    return engine, model, tools, handler_calls


async def _collect(stream) -> list:
    return [event async for event in stream]


def _only_require(events):
    required = [event for event in events if event.kind == "require_external"]
    assert len(required) == 1, [event.kind for event in events]
    return required[0]


def _awaiting_ids(engine) -> list[str]:
    return sorted(
        call.id
        for call in engine._agent.state.get_awaiting_tool_calls(engine._agent.name)
    )


def _result_blocks(messages, call_id):
    return [
        block
        for message in messages
        for block in message.get_content_blocks("tool_result")
        if block.id == call_id
    ]


@pytest.fixture(autouse=True)
def require_agentscope_version():
    assert agentscope.__version__ == "2.0.13"


pytestmark = pytest.mark.asyncio


async def test_external_tool_parks_via_real_require_event(monkeypatch):
    engine, model, _, handler_calls = _build_engine(
        [_call_response(("tc1", TOOL_NAME, {"value": "one"}))]
    )
    tool = await engine._agent.toolkit.get_tool(TOOL_NAME)
    assert isinstance(tool, ToolBase)
    assert tool.is_external_tool is True
    assert "__call__" not in type(tool).__dict__
    assert type(tool).__call__ is ToolBase.__call__

    raw_events = []
    translate = adapter._translate

    def record_translation(event):
        raw_events.append(event)
        return translate(event)

    monkeypatch.setattr(adapter, "_translate", record_translation)
    events = await _collect(engine.reply_stream("run external tool"))
    required = [
        event for event in raw_events if isinstance(event, RequireExternalExecutionEvent)
    ]
    assert len(required) == 1
    assert required[0].reply_id == engine.reply_id
    assert [call.id for call in required[0].tool_calls] == ["tc1"]
    assert not any(isinstance(event, ReplyEndEvent) for event in raw_events)

    normalized = _only_require(events)
    assert normalized.data["reply_id"] == engine.reply_id
    assert normalized.data["tool_calls"][0]["name"] == TOOL_NAME
    assert normalized.data["tool_calls"] == engine.parked_tool_calls()
    assert _awaiting_ids(engine) == ["tc1"]
    assert model.call_count == 1
    assert handler_calls == []


@pytest.mark.parametrize("state", ["success", "error"])
async def test_resume_success_and_error_continue_and_clear_awaiting(state):
    engine, model, _, handler_calls = _build_engine(
        [
            _call_response(("tc1", TOOL_NAME, {"value": state})),
            _text_response(f"resumed {state}"),
        ]
    )
    await _collect(engine.reply_stream("run external tool"))
    assert model.call_count == 1

    output = f"{state} payload"
    events = await _collect(
        engine.resume_external(engine.reply_id, [_result("tc1", state=state, output=output)])
    )
    assert [event.kind for event in events][-1] == "reply_end"
    assert not any(event.kind == "require_external" for event in events)
    assert [
        (event.data["tool_call_id"], event.data["state"])
        for event in events
        if event.kind == "tool_result"
    ] == [("tc1", state)]
    assert model.call_count == 2
    assert _awaiting_ids(engine) == []
    assert engine.parked_tool_calls() == []
    assert engine._agent.state.get_unfinished_tool_calls(engine._agent.name) == []

    blocks = _result_blocks(model.inputs[1], "tc1")
    assert len(blocks) == 1
    assert blocks[0].name == TOOL_NAME
    assert blocks[0].state == state
    assert [block.text for block in blocks[0].output] == [output]
    assert handler_calls == []


@pytest.mark.parametrize(
    ("case", "results", "message"),
    [
        pytest.param(
            "unknown-id",
            [_result("unknown")],
            "every parked tool call",
            id="unknown-id",
        ),
        pytest.param(
            "duplicate-id",
            [_result("tc1"), _result("tc1")],
            "every parked tool call",
            id="duplicate-id",
        ),
        pytest.param(
            "missing-id-key",
            [{"name": TOOL_NAME, "state": "success", "output": "ok"}],
            "every parked tool call",
            id="missing-id-key",
        ),
        pytest.param(
            "missing-result",
            [],
            "every parked tool call",
            id="missing-result",
        ),
        pytest.param(
            "wrong-name",
            [_result("tc1", name=OTHER_TOOL_NAME)],
            "tool name",
            id="wrong-name",
        ),
        pytest.param(
            "missing-state",
            [{"id": "tc1", "name": TOOL_NAME, "output": "ok"}],
            "success or error",
            id="missing-state",
        ),
        pytest.param(
            "running-state",
            [_result("tc1", state="running")],
            "success or error",
            id="running-state",
        ),
        pytest.param(
            "interrupted-state",
            [_result("tc1", state="interrupted")],
            "success or error",
            id="interrupted-state",
        ),
        pytest.param(
            "denied-state",
            [_result("tc1", state="denied")],
            "success or error",
            id="denied-state",
        ),
    ],
)
async def test_invalid_resume_is_rejected_without_model_call_or_state_change(
    case, results, message
):
    engine, model, _, handler_calls = _build_engine(
        [
            _call_response(("tc1", TOOL_NAME, {"value": case})),
            _text_response("must not be requested"),
        ]
    )
    await _collect(engine.reply_stream("run external tool"))
    state_before = engine.dump_state()
    calls_before = model.call_count
    emitted = []

    with pytest.raises(ValueError, match=message):
        async for event in engine.resume_external(engine.reply_id, results):
            emitted.append(event)

    assert emitted == []
    assert model.call_count == calls_before == 1
    assert engine.dump_state() == state_before
    assert _awaiting_ids(engine) == ["tc1"]
    assert handler_calls == []


async def test_resume_rejects_mismatched_reply_id_without_model_call():
    engine, model, _, _ = _build_engine(
        [
            _call_response(("tc1", TOOL_NAME, {"value": "one"})),
            _text_response("must not be requested"),
        ]
    )
    await _collect(engine.reply_stream("run external tool"))
    state_before = engine.dump_state()

    with pytest.raises(ValueError, match="reply_id"):
        await _collect(engine.resume_external("unknown-reply", [_result("tc1")]))

    assert model.call_count == 1
    assert engine.dump_state() == state_before


async def test_multiple_external_calls_resolve_in_one_resume():
    engine, model, _, handler_calls = _build_engine(
        [
            _call_response(
                ("tc1", TOOL_NAME, {"value": "one"}),
                ("tc2", TOOL_NAME, {"value": "two"}),
            ),
            _text_response("all external calls resolved"),
        ]
    )
    events = await _collect(engine.reply_stream("run two external tools"))
    parked = _only_require(events)
    assert {call["id"] for call in parked.data["tool_calls"]} == {"tc1", "tc2"}
    assert _awaiting_ids(engine) == ["tc1", "tc2"]

    state_before = engine.dump_state()
    with pytest.raises(ValueError, match="every parked tool call"):
        await _collect(engine.resume_external(engine.reply_id, [_result("tc1")]))
    assert model.call_count == 1
    assert engine.dump_state() == state_before

    resumed = await _collect(
        engine.resume_external(
            engine.reply_id,
            [_result("tc1"), _result("tc2", state="error")],
        )
    )
    assert [event.kind for event in resumed][-1] == "reply_end"
    assert not any(event.kind == "require_external" for event in resumed)
    assert model.call_count == 2
    assert _awaiting_ids(engine) == []
    assert handler_calls == []


async def test_resume_can_park_again_and_parked_state_survives_rehydrate():
    engine, model, tools, handler_calls = _build_engine(
        [
            _call_response(("tc1", TOOL_NAME, {"value": "one"})),
            _call_response(("tc2", TOOL_NAME, {"value": "two"})),
            _text_response("must not be requested"),
        ]
    )
    await _collect(engine.reply_stream("run external tool"))
    reply_id = engine.reply_id

    events = await _collect(
        engine.resume_external(reply_id, [_result("tc1")])
    )
    parked = _only_require(events)
    assert parked.data["reply_id"] == reply_id
    assert [call["id"] for call in parked.data["tool_calls"]] == ["tc2"]
    assert "reply_end" not in [event.kind for event in events]
    assert _awaiting_ids(engine) == ["tc2"]
    assert model.call_count == 2

    restored_model = ScriptedModel([_text_response("restored and completed")])
    restored = adapter.AgentScopeEngine(
        restored_model,
        tools,
        "external resume test",
        state_blob=engine.dump_state(),
    )
    assert restored.reply_id == reply_id
    assert _awaiting_ids(restored) == ["tc2"]

    completed = await _collect(
        restored.resume_external(reply_id, [_result("tc2")])
    )
    assert [event.kind for event in completed][-1] == "reply_end"
    assert restored_model.call_count == 1
    assert _awaiting_ids(restored) == []
    assert restored._agent.state.get_unfinished_tool_calls(restored._agent.name) == []
    assert handler_calls == []
