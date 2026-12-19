import asyncio
import json

from opendesign_backend.domains.assistant_engine.assistant_chat import system_prompt_for_turn
from opendesign_backend.domains.assistant_engine.assistant_tools import CanvasScope, build_ops_tools
from opendesign_backend.domains.operations.identity import Result
from opendesign_backend.domains.operations.registry import Op, Registry


class _CapturingRegistry(Registry):
    def __init__(self, op):
        super().__init__()
        self.register(op)
        self.params = None

    def execute(self, req, conn, binder, turn_guard=None, write_tracker=None):
        self.params = json.loads(req.params)
        return Result(result={"ok": True})


def _canvas_op():
    return Op(
        id="canvas.get",
        summary="读取画布",
        read_only=True,
        scope="canvas",
        assistant_canvas=True,
        params=json.dumps({
            "type": "object",
            "properties": {"canvasId": {"type": "string"}},
            "required": ["canvasId"],
        }).encode(),
    )


def test_turn_prompt_exposes_authoritative_current_canvas():
    prompt = system_prompt_for_turn("canvas-current", "canvas", ["node-1"])

    assert '"currentCanvasId": "canvas-current"' in prompt
    assert '"selectedNodeIds": ["node-1"]' in prompt
    assert "不要使用 main、default、canvas-1" in prompt


def test_canvas_tool_defaults_missing_id_to_current_canvas():
    registry = _CapturingRegistry(_canvas_op())
    scope = CanvasScope("canvas-current")
    tool = build_ops_tools(registry, None, "user-1", "session-1", "turn-1", scope)[0]

    assert tool.input_schema["properties"]["canvasId"]["default"] == "canvas-current"
    assert "canvasId" not in tool.input_schema["required"]
    assert asyncio.run(tool.handler()) == '{"ok": true}'
    assert registry.params == {"canvasId": "canvas-current"}


def test_canvas_tool_does_not_rewrite_explicit_foreign_id():
    registry = _CapturingRegistry(_canvas_op())
    scope = CanvasScope("canvas-current")
    tool = build_ops_tools(registry, None, "user-1", "session-1", "turn-1", scope)[0]

    asyncio.run(tool.handler(canvasId="canvas-other"))

    assert registry.params == {"canvasId": "canvas-other"}
