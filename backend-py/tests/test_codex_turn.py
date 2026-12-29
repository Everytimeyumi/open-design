"""使用模拟 stdio 验证模型回合的权限和事件归属。"""
import asyncio
import json

import pytest

from opendesign_backend.domains.codex.protocol import ProtocolError
from opendesign_backend.domains.codex.turn import run_readonly


class Session:
    def __init__(self):
        self.budget = {"planType": "plus", "credits": {"hasCredits": False, "unlimited": False},
                       "primary": {"usedPercent": 43}, "secondary": {"usedPercent": 10}}
        self.calls = []
        self.events = []
        self.proc = self
        self.stdout = asyncio.StreamReader()

    async def request(self, method, args):
        self.calls.append(method)
        if method == "account/read":
            return {"requiresOpenaiAuth": True, "account": {"type": "chatgpt"}}
        if method == "account/rateLimits/read":
            return {"ordinaryUsageAllowed": True, "rateLimits": self.budget}
        if method == "model/list":
            return {"data": [{"model": "demo", "inputModalities": ["image"], "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}]}
        if method == "thread/start":
            assert args["isolatedDynamicTools"] and args["dynamicTools"] == []
            assert not args["allowProviderModelFallback"] and args["environments"] == []
            return {"thread": {"id": "t", "ephemeral": True}, "model": "demo", "isolatedDynamicTools": True}
        assert method == "turn/start"
        for m, p in self.events:
            self.stdout.feed_data(json.dumps({"method": m, "params": p}).encode() + b"\n")
        self.stdout.feed_eof()
        return {"turn": {"id": "r"}}


async def invoke(server, effort="low"):
    return [e async for e in run_readonly(server, model="demo", effort=effort,
                                          message="test", instructions="test")]


@pytest.mark.asyncio
async def test_completed():
    server = Session()
    item = {"type": "agentMessage", "text": "ok"}
    server.events = [
        ("item/completed", {"threadId": "t", "turnId": "wrong", "item": dict(item, text="foreign")}),
        ("item/completed", {"threadId": "t", "turnId": "r", "item": item}),
        ("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}})]
    events = await invoke(server)
    assert [e.kind for e in events] == ["text_delta", "reply_end"]
    assert events[0].data == {"delta": "ok"}


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [{"credits": {"hasCredits": True}}, {"primary": {"usedPercent": 100}},
                                   {"secondary": {}}, {"planType": "unknown"}, {"rateLimitReachedType": "limit"}])
async def test_denied(patch):
    server = Session()
    server.budget.update(patch)
    with pytest.raises(ProtocolError):
        await invoke(server)
    assert "thread/start" not in server.calls


@pytest.mark.asyncio
async def test_invalid_effort_and_disconnect():
    server = Session()
    with pytest.raises(ProtocolError):
        await invoke(server, "other")
    assert "turn/start" not in server.calls
    with pytest.raises(ProtocolError):
        await invoke(server)
    assert server.calls.count("turn/start") == 1


@pytest.mark.asyncio
async def test_selection_reply_only_has_types():
    from opendesign_backend.domains.assistant_engine.engine_port import ToolSpec

    class ToolSession(Session):
        async def request(self, method, args):
            if method == "thread/start":
                assert [t["name"] for t in args["dynamicTools"]] == ["od_canvas_selection"]
                return {"thread": {"id": "t", "ephemeral": True}, "model": "demo", "isolatedDynamicTools": True}
            return await super().request(method, args)

        def write(self, line):
            self.reply = json.loads(line)

        async def drain(self):
            pass

    async def get_canvas():
        return json.dumps({"canvas": {"nodes": [{"id": "private-id", "type": "text", "title": "private"}]}})

    server = ToolSession()
    server.stdin = server
    server.stdout.feed_data(json.dumps({"id": 10, "method": "item/tool/call", "params": {
        "tool": "od_canvas_selection", "arguments": {}, "threadId": "t", "turnId": "r", "callId": "call"
    }}).encode() + b"\n")
    server.events = [("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}})]
    events = [e.kind async for e in run_readonly(
        server, model="demo", effort="", instructions="test", message="test",
        tool=ToolSpec("canvas.get", "", {}, get_canvas, read_only=True), selected_ids=("private-id",))]
    assert events == ["tool_call", "tool_result", "reply_end"]
    assert server.reply["id"] == 10
    assert "private" not in json.dumps(server.reply)
    assert json.loads(server.reply["result"]["contentItems"][0]["text"]) == {"selectedTypes": ["text"]}


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2ioAAAAASUVORK5CYII="


class ImageSession(Session):
    async def request(self, method, args):
        if method == "thread/start":
            assert not args["allowProviderModelFallback"] and args["environments"] == []
            assert args["config"]["features.shell_tool"] is False
            return {"thread": {"id": "t", "ephemeral": True}, "model": "demo", "isolatedDynamicTools": False}
        return await super().request(method, args)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["", PNG])
async def test_preview_binding(source):
    from opendesign_backend.domains.codex.preview import image_preview
    server = ImageSession()
    item = {"type": "imageGeneration", "id": "i", "status": "completed", "result": PNG, "inputImages": []}
    server.events = [
        ("item/completed", {"threadId": "t", "turnId": "r", "item": item}),
        ("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}})]
    assert await image_preview(server, "/tmp", "demo", "low", "test", source) == {
        "png": PNG, "verified": not source}
    assert server.calls.count("turn/start") == 1


@pytest.mark.asyncio
async def test_image_confirmation_required(monkeypatch):
    from opendesign_backend.domains.codex import preview
    registry = preview.agent_registry
    monkeypatch.setattr(registry, "require_agent", lambda *_: registry.Agent("director", "导演"))
    body = {"message": "test", "model": "demo", "effort": "", "agentId": "director"}
    with pytest.raises(ProtocolError, match="confirmation_required"):
        await preview.preview(None, "user", "image", body)


@pytest.mark.asyncio
async def test_stream_without_duplicate_completion():
    server = Session()
    ref = {"threadId": "t", "turnId": "r", "itemId": "answer"}
    server.events = [
        ("item/agentMessage/delta", dict(ref, turnId="foreign", delta="other")),
        ("item/agentMessage/delta", dict(ref, delta="hel")),
        ("item/completed", dict(ref, item={"id": "answer", "type": "agentMessage", "text": "hello"})),
        ("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}}),
    ]
    events = await invoke(server)
    assert [e.data["delta"] for e in events if e.kind == "text_delta"] == ["hel", "lo"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {}, {"isolatedDynamicTools": True}, {"isolatedDynamicTools": None},
    {"sandbox": {"type": "readOnly", "networkAccess": True}},
    {"sandbox": {"type": "workspaceWrite", "networkAccess": False}},
    {"approvalPolicy": "on-request"}, {"cwd": "/other"},
    {"thread": {"id": "t", "ephemeral": True, "environments": [{}]}},
])
async def test_optional_image_thread_field(change):
    from opendesign_backend.domains.codex.preview import image_preview

    class CurrentSession(ImageSession):
        async def request(self, method, args):
            if method == "thread/start":
                return {"thread": {"id": "t", "ephemeral": True, "environments": []},
                        "sandbox": {"type": "readOnly", "networkAccess": False},
                        "model": "demo", "approvalPolicy": "never", "cwd": "/tmp"} | change
            return await super().request(method, args)

    server = CurrentSession()
    item = {"type": "imageGeneration", "id": "i", "status": "completed", "result": PNG}
    server.events = [
        ("item/completed", {"threadId": "t", "turnId": "r", "item": item}),
        ("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}})]
    if change:
        with pytest.raises(ProtocolError, match="unsafe_thread"):
            await image_preview(server, "/tmp", "demo", "", "relight", PNG)
        assert "turn/start" not in server.calls
    else:
        assert await image_preview(server, "/tmp", "demo", "", "relight", PNG) == {
            "png": PNG, "verified": False}
        assert server.calls.count("turn/start") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "expected"), [
    ("usageLimitExceeded", "image_quota"),
    ({"responseTooManyFailedAttempts": {}}, "image_connection"),
    ("other", "image_turn_failed"),
])
async def test_image_failure_categories(reason, expected):
    from opendesign_backend.domains.codex.preview import image_preview
    server = ImageSession()
    turn = {"id": "r", "status": "failed", "error": {"codexErrorInfo": reason}}
    server.events = [("turn/completed", {"threadId": "t", "turn": turn})]
    with pytest.raises(ProtocolError, match=expected):
        await image_preview(server, "/tmp", "demo", "", "relight", PNG)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 4, 8, 16])
@pytest.mark.parametrize("proof", ["exact", "missing", "reversed"])
async def test_ordered_image_inputs(count, proof):
    import base64
    import hashlib
    from opendesign_backend.domains.codex.preview import image_preview
    images = [base64.b64decode(PNG) + bytes([i]) for i in range(count)]
    sources = [base64.b64encode(img).decode() for img in images]

    class MultiSession(ImageSession):
        async def request(self, method, args):
            if method == "turn/start":
                assert [entry["url"].split(",")[1] for entry in args["input"][1:]] == sources
            return await super().request(method, args)

    server = MultiSession()
    item = {"type": "imageGeneration", "id": "i", "status": "completed", "result": PNG}
    if proof != "missing":
        item["inputImages"] = [{"sha256": hashlib.sha256(img).hexdigest()} for img in
                               (images if proof == "exact" else images[::-1])]
    server.events = [
        ("item/completed", {"threadId": "t", "turnId": "r", "item": item}),
        ("turn/completed", {"threadId": "t", "turn": {"id": "r", "status": "completed"}})]
    if proof == "reversed":
        with pytest.raises(ProtocolError, match="invalid_image"):
            await image_preview(server, "/tmp", "demo", "", "test", sources)
    else:
        assert await image_preview(server, "/tmp", "demo", "", "test", sources) == {
            "png": PNG, "verified": proof == "exact"}
    assert server.calls.count("turn/start") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", [[], [PNG] * 17, [None], ["", PNG], ["a" * (8 << 20), PNG], "bad"])
async def test_invalid_multi_sources_rejected_before_account(sources):
    from opendesign_backend.domains.codex.preview import preview
    body = dict(agentId="director", message="test", model="demo", effort="", confirmed=True, sources=sources)
    with pytest.raises(ProtocolError, match="invalid_input"):
        await preview(None, "u", "image", body)
    with pytest.raises(ProtocolError, match="invalid_input"):
        await preview(None, "u", "image", dict(body, sources=[PNG], source=PNG))
