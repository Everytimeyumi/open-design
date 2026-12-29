"""使用合成目录验证只读探测，不启动子进程。"""
import json

import pytest

from opendesign_backend.domains.codex.inventory import inspect_inventory
from opendesign_backend.domains.codex.protocol import ProtocolError


class Stub:
    def __init__(self, connected=True, cursor=None, limits=None):
        self.calls = []
        self.connected = connected
        self.cursor = cursor
        self.limits = limits

    async def request(self, method, params):
        self.calls.append(method)
        if method == "account/read":
            return {"requiresOpenaiAuth": True, "account": {"type": "chatgpt", "email": "PRIVATE"}
                    if self.connected else None}
        if method == "model/list":
            return {"data": [{"model": "sample", "supportedReasoningEfforts": [
                {"reasoningEffort": "high", "description": "PRIVATE"}], "inputModalities": ["image"],
                "serviceTiers": [{"id": "fast", "description": "PRIVATE"}, {"id": "fast"}, None, {"id": "bad id"}]},
                {"model": "PRIVATE", "hidden": True}], "nextCursor": self.cursor}
        assert method == "account/rateLimits/read"
        return self.limits


@pytest.mark.asyncio
async def test_inventory():
    stub = Stub(limits={"rateLimits": {"primary": {"usedPercent": 0}, "credits": "PRIVATE"}})
    result = await inspect_inventory(stub)
    assert result["models"] == [{"model": "sample", "efforts": ["high"], "imageInput": True, "speeds": ["fast"]}]
    assert result["windows"] == [{"usedPercent": 0}]
    assert "PRIVATE" not in json.dumps(result)
    assert len(stub.calls) == 3


@pytest.mark.asyncio
async def test_disconnected():
    stub = Stub(False)
    assert await inspect_inventory(stub) == {"connected": False}
    assert stub.calls == ["account/read"]


@pytest.mark.asyncio
async def test_loop():
    with pytest.raises(ProtocolError):
        await inspect_inventory(Stub(cursor="repeat"))


@pytest.mark.asyncio
async def test_missing_limits():
    assert (await inspect_inventory(Stub(limits={})))["windows"] == []
