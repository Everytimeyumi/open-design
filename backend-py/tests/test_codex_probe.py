"""Codex P0：仅模拟协议和内存画布，默认测试绝不启动真实引擎。"""
import asyncio
import base64
import json
from pathlib import Path
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine.assistant_tools import (
    AssistantScope, build_ops_tools, take_tool_log,
)
from opendesign_backend.domains.canvas.ops_read import register_canvas_read_ops
from opendesign_backend.domains.canvas.projects import upsert_canvas_project
from opendesign_backend.domains.operations.registry import Registry
from opendesign_backend.domains.codex import probe, transport
from opendesign_backend.domains.codex.protocol import (
    DeviceChallenge, ProtocolError, SelectionTool, image_candidate,
)

PROMPT = {"type": "chatgptDeviceCode", "loginId": "test-id", "userCode": "FAKE-CODE",
          "verificationUrl": "https://auth.openai.com/codex/device"}
CALL = dict(threadId="th", turnId="codex-probe-turn", callId="call", tool="od_canvas_selection", arguments={})


def test_device_binding_and_redaction():
    flow = DeviceChallenge.parse(PROMPT)
    assert flow.code == "FAKE-CODE" and flow.code not in repr(flow)
    assert not flow.accept({"loginId": "old", "success": True})
    assert flow.accept({"loginId": "test-id", "success": True})
    assert not flow.accept({"loginId": "test-id", "success": True})


@pytest.mark.parametrize("override", [
    {"verificationUrl": PROMPT["verificationUrl"] + "?redirect=elsewhere"},
    {"verificationUrl": "https://auth.openai.com.invalid/codex/device"},
    {"loginId": ""}, {"type": "apiKey"}, {"userCode": "x\nY"}, {"userCode": None},
])
def test_invalid_prompt(override):
    with pytest.raises(ProtocolError):
        DeviceChallenge.parse(PROMPT | override)


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_failure_is_final(cancel):
    flow = DeviceChallenge.parse(PROMPT)
    if cancel:
        assert flow.cancel() == {"loginId": "test-id"}
    else:
        assert not flow.accept({"loginId": "test-id", "success": False})
    assert not flow.accept({"loginId": "test-id", "success": True})


@pytest.fixture
def selection():
    db = sqlite3.connect(":memory:")
    db.executescript((Path(workspace.__file__).parents[1] / "runtime/schema_v29.sql").read_text())
    workspace.ensure_local_workspace(db)
    db.commit()
    uid = db.execute("SELECT id FROM workspaces LIMIT 1").fetchone()[0]
    upsert_canvas_project(db, uid, json.dumps({
        "id": "canvas", "revision": 0, "title": "private",
        "nodes": [{"id": "a", "type": "image", "metadata": {"content": "private"}},
                  {"id": "b", "type": "text"}], "connections": [],
    }).encode())
    registry = Registry()
    register_canvas_read_ops(registry)
    tools = build_ops_tools(registry, db, uid, "s", "codex-probe-turn", AssistantScope("canvas", plan_mode=True),
                            tool_ids=["canvas.get"], plan_mode=True)
    try:
        yield SelectionTool("th", "codex-probe-turn", tools[0], ("a",))
    finally:
        take_tool_log("codex-probe-turn")
        db.close()


@pytest.mark.asyncio
async def test_selected_read_via_real_ops(selection):
    assert selection.spec()["type"] == "function"
    res = await selection.call(CALL)
    assert res["success"] and "private" not in str(res)
    assert json.loads(res["contentItems"][0]["text"]) == {"selectedTypes": ["image"]}
    assert not (await selection.call(CALL))["success"]
    assert len(take_tool_log("codex-probe-turn")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"threadId": "old"}, {"turnId": "old"}, {"arguments": {"canvasId": "other"}},
    {"tool": "canvas.node.move"}, {"namespace": "other"}, {"callId": ""},
])
async def test_only_scoped_read(selection, override):
    assert not (await selection.call(CALL | override))["success"]
    assert not take_tool_log("codex-probe-turn")


def image_event(**override):
    item = {"id": "i", "type": "imageGeneration", "status": "completed"} | override
    return {"method": "item/completed", "params": {"threadId": "th", "turnId": "codex-probe-turn", "item": item}}


def test_generation_and_edit_are_separate():
    data = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII=")
    event = image_event(result=base64.b64encode(data).decode())
    assert image_candidate(event, "th", "codex-probe-turn") == data
    digest = "a" * 64
    assert image_candidate(event, "th", "codex-probe-turn", digest) is None
    event["params"]["item"]["inputImages"] = [{"path": "fixture", "sha256": digest}]
    assert image_candidate(event, "th", "codex-probe-turn", digest) == data
    assert image_candidate(event, "th", "codex-probe-turn", "b" * 64) is None
    assert image_candidate(event, "th", "old", digest) is None
    assert image_candidate(event, "old", "codex-probe-turn", digest) is None
    assert image_candidate(event, "th", "codex-probe-turn") is None


@pytest.mark.parametrize("values", [
    {}, {"savedPath": "/etc/hosts"}, {"result": "bad!"}, {"fileId": "test-file"},
    {"result": "abcd"}, {"status": "failed"}, {"failure": {}}, {"inputImages": [None]},
])
def test_unverified_image_is_not_a_result(values):
    assert image_candidate(image_event(**values), "th", "codex-probe-turn") is None


def test_no_inherited_login(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setenv("CODEX_HOME", "/personal")
    env = probe.isolated_env(tmp_path)
    assert env["CODEX_HOME"] == str(tmp_path / "codex")
    assert env["HOME"] == str(tmp_path)
    assert "OPENAI_API_KEY" not in env


@pytest.mark.asyncio
async def test_missing_binary(monkeypatch):
    monkeypatch.setattr(transport.os, "access", lambda *_: False)
    monkeypatch.setattr(transport.shutil, "which", lambda _: None)
    with pytest.raises(ProtocolError, match="codex_missing"):
        await probe.check()


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [b"not json\n", b"[]\n", b"", b'{"id":1,"error":{"message":"private"}}\n',
                                     b'{"id":2,"result":{}}\n', b'{"id":1,"method":"item/tool/call"}\n'])
async def test_rpc_rejects_invalid_response(response):
    reader = asyncio.StreamReader()
    reader.feed_data(response)
    reader.feed_eof()
    with pytest.raises(ProtocolError) as exc:
        await transport.response(reader, 1)
    assert "private" not in str(exc.value)


@pytest.mark.asyncio
async def test_notifications_and_deadline():
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"method":"status"}\n{"id":1,"result":{"ok":true}}\n')
    assert await transport.response(reader, 1) == {"ok": True}
    with pytest.raises(TimeoutError):
        await transport.response(reader, 2, timeout=0.01)


def test_inline_reference_binds_bytes_without_path():
    from opendesign_backend.domains.codex.protocol import inline_reference
    import hashlib

    data = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII=")
    item, digest = inline_reference(data)
    assert digest == hashlib.sha256(data).hexdigest()
    assert item == {"type": "image", "url": "data:image/png;base64," + base64.b64encode(data).decode()}
    for invalid in [b"", b"https://invalid.test", data[:23], b"/fake/path.png"]:
        with pytest.raises(ProtocolError):
            inline_reference(invalid)
