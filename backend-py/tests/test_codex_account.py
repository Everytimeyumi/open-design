"""设备登录状态与路由。只模拟官方进程，不发出授权请求。"""
import asyncio

from fastapi.testclient import TestClient
import pytest

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.codex import account
from opendesign_backend.domains.codex.protocol import DEVICE_URL, ProtocolError


class FakeServer:
    def __init__(self):
        self.signed = None
        self.queue = asyncio.Queue()
        self.calls = []
        self.closed = False

    async def request(self, method, params):
        self.calls.append(method)
        if method == "account/read":
            return {"account": self.signed, "requiresOpenaiAuth": True}
        if method == "account/login/start":
            assert params == {"type": "chatgptDeviceCode"}
            return {"type": "chatgptDeviceCode", "loginId": "test-id", "userCode": "FAKE-CODE",
                    "verificationUrl": DEVICE_URL}
        if method == "model/list":
            return {"data": [{"model": "demo"}]}
        if method == "account/rateLimits/read":
            return {}
        if method == "account/logout":
            self.signed = None
            return {}
        if method == "account/login/cancel":
            return {"status": "canceled"}
        raise AssertionError(method)

    async def completion(self):
        return await self.queue.get()

    async def close(self):
        self.closed = True


@pytest.fixture
def server(monkeypatch, tmp_path):
    fake = FakeServer()

    async def start(home):
        return fake

    monkeypatch.setattr(account, "connect", start)
    monkeypatch.setattr(account, "account_root", lambda: tmp_path / "isolated")
    return fake


@pytest.mark.asyncio
async def test_login_and_logout(server):
    service = account.AccountService()
    assert await service.action("start") == {"state": "pending", "userCode": "FAKE-CODE"}
    assert await service.action("start") == {"state": "pending"}
    assert await service.action("status") == {"state": "pending"}
    assert await account.AccountService().action("start") == {"state": "busy"}
    assert server.calls.count("account/login/start") == 1
    server.signed = {"type": "chatgpt", "email": "fake@example.invalid"}
    server.queue.put_nowait({"loginId": "wrong", "success": True})
    server.queue.put_nowait({"loginId": "test-id", "success": True})
    await asyncio.wait_for(service.waiter, 1)
    assert await service.action("status") == {"state": "connected"}
    assert server.closed
    assert await service.action("logout") == {"state": "disconnected"}
    assert server.calls.count("account/logout") == 1


@pytest.mark.asyncio
async def test_cancel_late_result(server):
    service = account.AccountService()
    await service.action("start")
    assert await service.action("cancel") == {"state": "disconnected"}
    server.queue.put_nowait({"loginId": "test-id", "success": True})
    assert server.closed and "account/login/cancel" in server.calls
    assert await service.action("status") == {"state": "disconnected"}


@pytest.mark.asyncio
async def test_timeout(server, monkeypatch):
    monkeypatch.setattr(account, "LOGIN_TIMEOUT", 0.01)
    service = account.AccountService()
    await service.action("start")
    await asyncio.wait_for(service.waiter, 1)
    assert "account/login/cancel" in server.calls and server.closed
    assert (await service.action("status"))["state"] == "expired"


@pytest.mark.asyncio
async def test_wrong_auth_never_falls_back(server):
    server.signed = {"type": "apiKey"}
    with pytest.raises(ProtocolError):
        await account.AccountService().action("start")
    assert server.closed and server.calls == ["account/read"]


@pytest.mark.asyncio
async def test_reject_alias(tmp_path, monkeypatch):
    root = tmp_path / "foreign"
    root.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(root)
    monkeypatch.setattr(account, "account_root", lambda: link)
    with pytest.raises(ProtocolError):
        await account.AccountService().action("status")
    assert not list(root.iterdir())


def test_route_checks(server, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDESIGN_UI_BOOTSTRAP", "1")
    app = create_app(Config().with_defaults(), str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as c:
        url = "/api/assistant/codex/status"
        headers = {"Origin": "http://127.0.0.1"}
        assert c.post(url, headers=headers).status_code == 403
        issued = c.post("/api/assistant/ui-session", headers=headers).json()["data"]
        headers["X-Opendesign-Ui-Session"] = issued["token"]
        for patch in ({"Origin": "https://untrusted.invalid"}, {"Origin": ""},
                      {"X-Opendesign-Client": "fake"}, {"X-Forwarded-For": "192.0.2.1"}):
            assert c.post(url, headers=headers | patch).status_code == 403
        inventory = "/api/assistant/codex/inventory"
        for action in ("chat", "image"):
            path = "/api/assistant/codex/" + action
            assert c.post(path, headers={"Origin": "http://127.0.0.1"}).status_code == 403
            assert c.post(path, headers=headers, json={"canvasId": "foreign"}).status_code == 404
            assert c.post(path, headers=headers, json={}).status_code == 400
        assert c.post(inventory, headers={"Origin": "http://127.0.0.1"}).status_code == 403
        assert c.post(inventory, headers=headers | {"Origin": "https://untrusted.invalid"}).status_code == 403
        assert not server.calls
        assert c.post(inventory, headers=headers).json()["data"] == {"connected": False}
        server.signed = {"type": "chatgpt", "email": "PRIVATE"}
        listing = c.post(inventory, headers=headers)
        assert listing.headers["cache-control"] == "no-store"
        assert listing.json()["data"]["models"][0]["model"] == "demo"
        assert "PRIVATE" not in listing.text
        server.signed = None
        response = c.post(url, headers=headers)
        assert response.json()["data"] == {"state": "disconnected"}
        assert response.headers["cache-control"] == "no-store"
        assert c.post("/api/assistant/codex/start", headers=headers).json()["data"]["userCode"] == "FAKE-CODE"
        assert c.post(inventory, headers=headers).status_code == 503
        assert "account/login/cancel" not in server.calls
        assert "FAKE-CODE" not in c.post(url, headers=headers).text
        assert c.post("/api/assistant/codex/cancel", headers=headers).json()["data"]["state"] == "disconnected"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "file", None])
async def test_refuse_storage_fallback(tmp_path, monkeypatch, mode):
    from opendesign_backend.domains.codex import transport
    called = []

    async def request(self, method, params):
        called.append(method)
        if method == "initialize":
            return {"codexHome": str(tmp_path / "codex")}
        if method == "config/read":
            return {"config": {"cli_auth_credentials_store": mode}}

    async def create(*args, **kwargs):
        assert 'cli_auth_credentials_store="keyring"' in args
        return None

    async def closed(proc):
        called.append("closed")

    monkeypatch.setattr(transport.Server, "request", request)
    monkeypatch.setattr(transport.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(transport, "close_process", closed)
    with pytest.raises(ProtocolError, match="unsafe_home"):
        await transport.open_server("fake", tmp_path)
    assert called == ["initialize", "initialized", "config/read", "closed"]


@pytest.mark.asyncio
async def test_late_sign_in_during_cancel_is_revoked(server):
    service = account.AccountService()
    await service.action("start")
    server.signed = {"type": "chatgpt"}
    assert await service.action("cancel") == {"state": "disconnected"}
    assert "account/logout" in server.calls
    assert await service.action("status") == {"state": "disconnected"}


@pytest.mark.asyncio
async def test_cancel_cannot_log_out_preexisting_account(server):
    service = account.AccountService()
    server.signed = {"type": "chatgpt"}
    assert await service.action("cancel") == {"state": "connected"}
    assert "account/logout" not in server.calls


def test_desktop_requires_launch_token_nonce_and_ui_session(server, tmp_path):
    cfg = Config(profile="desktop", launch_token="fake-launch", instance_nonce="fake-instance")
    app = create_app(cfg.with_defaults(), str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as c:
        url = "/api/assistant/codex/status"
        headers = {"Origin": "opendesign://app", "X-Desktop-Token": "fake-launch",
                   "X-Opendesign-Instance-Nonce": "fake-instance"}
        issued = c.post("/api/assistant/ui-session", headers=headers)
        headers["X-Opendesign-Ui-Session"] = issued.json()["data"]["token"]
        for key in headers:
            assert c.post(url, headers={k: v for k, v in headers.items() if k != key}).status_code == 403
        assert not server.calls
        assert c.post(url, headers=headers).json()["data"]["state"] == "disconnected"


@pytest.mark.asyncio
async def test_cancel_from_another_instance(server):
    owner, other = account.AccountService(), account.AccountService()
    await owner.action("start")
    try:
        assert await other.action("cancel") == {"state": "disconnected"}
        assert owner.waiter.done()
        assert server.calls.count("account/login/cancel") == 1
        assert "account/logout" not in server.calls
        assert "userCode" in await other.action("start")
    finally:
        await owner.close()
        await other.close()


@pytest.mark.asyncio
async def test_persisted_login_without_notification(server, monkeypatch):
    monkeypatch.setattr(account, "RECHECK_SECONDS", 0, raising=False)
    service = account.AccountService()
    await service.action("start")
    server.signed = {"type": "chatgpt"}
    try:
        await asyncio.wait_for(asyncio.shield(service.waiter), 1.5)
        assert await service.action("status") == {"state": "connected"}
        assert "account/logout" not in server.calls
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("message,state", [
    ("token exchange failed FAKE-PRIVATE", "exchange_failed"),
    ("failed to save credentials in keyring FAKE-PRIVATE", "storage_failed"),
    ("unexpected FAKE-PRIVATE", "failed"),
])
async def test_login_notice_survives_polling(server, message, state):
    service = account.AccountService()
    await service.action("start")
    server.queue.put_nowait({"loginId": "test-id", "success": False, "error": message})
    await asyncio.wait_for(service.waiter, 1)
    for _ in range(2):
        assert await service.action("status") == {"state": state}
    server.signed = {"type": "chatgpt"}
    assert await service.action("status") == {"state": "connected"}
    server.signed = None
    assert await service.action("status") == {"state": "disconnected"}


@pytest.mark.parametrize("platform,ephemeral", [("darwin", False), ("darwin", True), ("linux", False)])
@pytest.mark.asyncio
async def test_server_keyring_home(monkeypatch, tmp_path, platform, ephemeral):
    """只有 macOS 系统凭据库需要通过系统解析主目录，禁止继承父进程账号配置。"""
    from opendesign_backend.domains.codex import transport

    monkeypatch.setattr(transport.sys, "platform", platform)
    monkeypatch.setenv("HOME", "/fake-parent")
    monkeypatch.setenv("CODEX_HOME", "/fake-personal")
    monkeypatch.setenv("OPENAI_API_KEY", "FAKE-ONLY")

    async def check(*args, **kwargs):
        env = kwargs["env"]
        assert env["CODEX_HOME"] == str(tmp_path / "codex")
        assert "OPENAI_API_KEY" not in env
        if platform == "darwin" and not ephemeral:
            assert "HOME" not in env
        else:
            assert env["HOME"] == str(tmp_path)
        raise OSError("fake stop")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", check)
    with pytest.raises(OSError, match="fake stop"):
        await transport.open_server("fake", tmp_path, ephemeral=ephemeral)
