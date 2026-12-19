"""B6 NDJSON 投影比对（publicDurableTurn 白名单 + assistant_outputs outputs 强制 + change）。"""
from opendesign_backend.domains.assistant_engine.assistant_chat import _Projector
from opendesign_backend.domains.assistant_engine.engine_port import EngineEvent


def test_text_snapshot_accumulates():
    proj = _Projector("sess", "turn")
    out = list(proj.project(EngineEvent("text_delta", {"delta": "你好"})))
    out += list(proj.project(EngineEvent("text_delta", {"delta": "世界"})))
    assert out[-1] == {"type": "text_snapshot", "text": "你好世界"}


def test_reasoning_snapshot():
    proj = _Projector("sess", "turn")
    # pi openai-completions 通路流内静默累积，reply_end 才发 done 全量快照。
    assert list(proj.project(EngineEvent("thinking_delta", {"block_id": "b1", "delta": "思"}))) == []
    assert list(proj.project(EngineEvent("thinking_delta", {"block_id": "b1", "delta": "考"}))) == []
    out = list(proj.project(EngineEvent("reply_end", {})))
    assert out[0]["type"] == "reasoning_snapshot" and out[0]["segments"][0]["text"] == "思考"
    assert out[0]["segments"][0]["status"] == "done"


def test_tool_lifecycle():
    proj = _Projector("sess", "turn")
    out = list(proj.project(EngineEvent("tool_call", {"tool_call_id": "tc1", "name": "canvas.get"})))
    # pi lifecycle toolName 用下划线工具名（operation-bridge descriptors key），非点号 op.id。
    assert out[0] == {"type": "lifecycle", "phase": "tool", "toolName": "canvas_get"}
    out2 = list(proj.project(EngineEvent("tool_result", {"tool_call_id": "tc1", "state": "success"})))
    assert out2[0]["type"] == "lifecycle" and out2[0]["phase"] == "tool_end"


def test_turn_end_whitelist_and_forced_outputs():
    proj = _Projector("sess", "turn")
    list(proj.project(EngineEvent("tool_call", {"tool_call_id": "tc1", "name": "canvas.get"})))
    end = proj.turn_end()
    assert end["type"] == "turn_end" and end["turnId"] == "turn" and end["sessionId"] == "sess"
    assert end["outputs"] == []  # assistant_outputs 强制写入即使空
    assert end["proposalsInvalidated"] is False and end["cancelled"] is False
    assert end["permissionMode"] == "canvas" and end["status"] == "done"
    assert end["toolCalls"] == [{"id": "tc1", "name": "canvas.get"}]
    for key in ("reply", "proposals", "reasoning"):
        assert key in end
    assert "plan" not in end  # publicDurableTurn：plan 未定义不进投影


def test_turn_end_with_change():
    proj = _Projector("sess", "turn")
    change = {"revisionBefore": 1, "revisionAfter": 2, "updatedNodeIds": ["n1"]}
    end = proj.turn_end(change=change)
    assert end["change"] == change


def test_turn_end_error():
    proj = _Projector("sess", "turn")
    end = proj.turn_end(status="failed", error="模型错误", error_reason="model_error")
    # publicDurableTurn：model/provider 错误改写为固定文案，上游正文不能成为 UI 文案。
    assert end["error"] == "模型没有完成回复。已经完成的操作会保留，请检查结果后再继续。"
    assert end["errorReason"] == "model_error" and end["status"] == "failed"


def test_require_external_collects_proposals():
    proj = _Projector("sess", "turn")
    list(proj.project(EngineEvent("require_external", {"tool_calls": [{"id": "tc1", "name": "canvas.generation.propose"}]})))
    end = proj.turn_end()
    assert end["proposals"] == [{"id": "tc1", "name": "canvas.generation.propose"}]