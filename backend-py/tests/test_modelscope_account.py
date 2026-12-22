"""ModelScope 账号校验端点：users/me 令牌校验、绑定/邮箱错误识别与路由鉴权。

全部使用合成令牌 `ms-test-...` 与本地 mock 上游，绝不访问真实 modelscope.cn 或使用真实凭据。
"""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.domains import modelscope_account as ma
from opendesign_backend.kernel.errors import AppError

SYNTHETIC_TOKEN = "ms-test-00000000-0000-0000-0000-000000000000"

ALIYUN_BIND_BODY = json.dumps({"error": {"message": "Please bind your Alibaba Cloud account before use."}}).encode()
EMAIL_VERIFY_BODY = json.dumps({
    "error": {"message": "For account security, please complete your profile via email verification."}
}).encode()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen_path = self.path
        self.server.seen_headers = {key.lower(): value for key, value in self.headers.items()}
        delay = getattr(self.server, "delay", 0)
        if delay:
            time.sleep(delay)
        status, body = self.server.reply
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


def _serve(reply, delay=0):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.reply = reply
    server.delay = delay
    server.seen_path = ""
    server.seen_headers = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


def _raises(fn, reason=None, status=None):
    with pytest.raises(AppError) as exc:
        fn()
    if reason is not None:
        assert exc.value.reason == reason
    if status is not None:
        assert exc.value.status == status
    return exc.value


# ---- 纯函数：token 规整与绑定错误识别 ----

def test_normalize_token_trims_and_accepts_valid():
    assert ma.normalize_token("  " + SYNTHETIC_TOKEN + "  ") == SYNTHETIC_TOKEN


@pytest.mark.parametrize("raw", [None, 123, "", "   ", "ms-fake bad space", "ms-fake\nline",
                                 "ms-" + "a" * (ma.MAX_TOKEN_LEN + 1)])
def test_normalize_token_rejects_bad_values(raw):
    _raises(lambda: ma.normalize_token(raw), "invalid_argument", 400)


def test_binding_issue_from_body_detects_aliyun_and_email():
    issue = ma.binding_issue_from_body(ALIYUN_BIND_BODY.decode())
    assert issue is not None and issue[0] == "modelscope_alibaba_cloud_unbound" and "阿里云" in issue[1]
    issue = ma.binding_issue_from_body(EMAIL_VERIFY_BODY.decode().upper())
    assert issue is not None and issue[0] == "modelscope_email_unverified" and "邮箱" in issue[1]
    assert ma.binding_issue_from_body('{"error":{"message":"invalid api key"}}') is None
    assert ma.binding_issue_from_body("") is None


# ---- verify_modelscope_token：成功与错误映射（本地 mock 上游） ----

def test_verify_success_returns_account_and_sends_bearer():
    body = json.dumps({"success": True, "data": {"username": "demo_user",
                       "avatar_url": "https://img.example.com/a.png"}}).encode()
    server, base = _serve((200, body))
    try:
        account = asyncio.run(ma.verify_modelscope_token(SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me"))
        assert account == {"username": "demo_user", "avatarUrl": "https://img.example.com/a.png"}
        assert server.seen_path == "/openapi/v1/users/me"
        assert server.seen_headers.get("authorization") == "Bearer " + SYNTHETIC_TOKEN
        assert server.seen_headers.get("accept") == "application/json"
    finally:
        server.shutdown()


def test_verify_drops_non_https_avatar():
    body = json.dumps({"success": True, "data": {"username": "demo_user",
                       "avatar_url": "http://insecure.example.com/a.png"}}).encode()
    server, base = _serve((200, body))
    try:
        account = asyncio.run(ma.verify_modelscope_token(SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me"))
        assert account == {"username": "demo_user", "avatarUrl": ""}
    finally:
        server.shutdown()


@pytest.mark.parametrize("body", [
    b'{"success":true,"data":{"avatar_url":"https://x/a.png"}}',
    b'{"success":true,"data":{"username":"   "}}',
    b"not-json",
])
def test_verify_rejects_incomplete_payload(body):
    server, base = _serve((200, body))
    try:
        err = _raises(lambda: asyncio.run(ma.verify_modelscope_token(SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me")),
                      "modelscope_upstream_invalid", 502)
        assert SYNTHETIC_TOKEN not in err.message
    finally:
        server.shutdown()


def test_verify_oversized_response_is_upstream_failed():
    big = b'{"success":true,"data":{"username":"' + b"a" * (ma.MAX_RESPONSE_BYTES + 16) + b'"}}'
    server, base = _serve((200, big))
    try:
        _raises(lambda: asyncio.run(ma.verify_modelscope_token(SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me")),
                "modelscope_upstream_failed", 502)
    finally:
        server.shutdown()


@pytest.mark.parametrize("status,body,reason,status_code", [
    (401, b'{"error":{"message":"Invalid token"}}', "modelscope_token_invalid", 502),
    (401, ALIYUN_BIND_BODY, "modelscope_alibaba_cloud_unbound", 502),
    (403, EMAIL_VERIFY_BODY, "modelscope_email_unverified", 502),
    (403, b'{"error":{"message":"forbidden"}}', "modelscope_forbidden", 502),
    (500, b'{"error":{"message":"boom"}}', "modelscope_upstream_failed", 502),
])
def test_verify_http_error_mapping(status, body, reason, status_code):
    server, base = _serve((status, body))
    try:
        err = _raises(lambda: asyncio.run(ma.verify_modelscope_token(SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me")),
                      reason, status_code)
        assert err.message and SYNTHETIC_TOKEN not in err.message
    finally:
        server.shutdown()


def test_verify_timeout_and_network_failure():
    server, base = _serve((200, b"{}"), delay=0.4)
    try:
        err = _raises(lambda: asyncio.run(ma.verify_modelscope_token(
            SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me", timeout=0.05)), "modelscope_timeout", 504)
        assert SYNTHETIC_TOKEN not in err.message
    finally:
        server.shutdown()
        server.server_close()

    # 端口已被关闭：连接拒绝 → 网络失败
    _raises(lambda: asyncio.run(ma.verify_modelscope_token(
        SYNTHETIC_TOKEN, url=base + "/openapi/v1/users/me", timeout=1)), "modelscope_network_failed", 502)


# ---- 路由层：鉴权闸门、参数校验、响应信封与限流 ----

@pytest.fixture()
def client(tmp_path):
    from opendesign_backend.api.app import create_app
    from opendesign_backend.config import Config
    app = create_app(Config().with_defaults(), str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as c:
        yield c, str(tmp_path)


def _auth_headers(c, data_dir):
    from opendesign_backend.runtime.credentials import ensure_owner_token
    token = ensure_owner_token(data_dir)
    issued = c.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": token}, json={})
    assert issued.status_code == 200, issued.text
    return {"X-Opendesign-UI-Session": issued.json()["data"]["token"]}


def test_verify_route_rejects_external_client(client):
    # 业务接口不接受外部客户端（与 /api/ai/models 一致，由鉴权矩阵按 business 主体约束）。
    c, _data_dir = client
    response = c.post("/api/ai/modelscope/verify", json={"token": SYNTHETIC_TOKEN},
                      headers={"X-Opendesign-Client": "external-client"})
    assert response.status_code == 403, response.text


def test_verify_route_validates_body(client):
    c, data_dir = client
    headers = _auth_headers(c, data_dir)
    bad_json = c.post("/api/ai/modelscope/verify", headers=headers, content=b"not-json")
    assert bad_json.status_code == 400 and bad_json.json()["reason"] == "invalid_argument"
    missing = c.post("/api/ai/modelscope/verify", headers=headers, json={})
    assert missing.status_code == 400
    wrong_type = c.post("/api/ai/modelscope/verify", headers=headers, json={"token": 123})
    assert wrong_type.status_code == 400


def test_verify_route_returns_account(client, monkeypatch):
    c, data_dir = client
    headers = _auth_headers(c, data_dir)
    calls = []

    async def fake_verify(token):
        calls.append(token)
        return {"username": "demo_user", "avatarUrl": "https://img.example.com/a.png"}

    monkeypatch.setattr(ma, "verify_modelscope_token", fake_verify)
    response = c.post("/api/ai/modelscope/verify", headers=headers, json={"token": SYNTHETIC_TOKEN})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 0
    assert payload["data"] == {"username": "demo_user", "avatarUrl": "https://img.example.com/a.png"}
    assert calls == [SYNTHETIC_TOKEN]


def test_verify_route_maps_domain_error(client, monkeypatch):
    c, data_dir = client
    headers = _auth_headers(c, data_dir)

    async def fake_verify(token):
        raise AppError(502, "令牌无效或已被重置，请重新复制", reason="modelscope_token_invalid")

    monkeypatch.setattr(ma, "verify_modelscope_token", fake_verify)
    response = c.post("/api/ai/modelscope/verify", headers=headers, json={"token": SYNTHETIC_TOKEN})
    assert response.status_code == 502
    payload = response.json()
    assert payload["reason"] == "modelscope_token_invalid"
    assert "令牌无效" in payload["msg"] and SYNTHETIC_TOKEN not in response.text


def test_verify_route_rate_limited(client, monkeypatch):
    c, data_dir = client
    headers = _auth_headers(c, data_dir)

    async def fake_verify(token):
        return {"username": "demo_user", "avatarUrl": ""}

    monkeypatch.setattr(ma, "verify_modelscope_token", fake_verify)
    last = None
    for _ in range(21):
        last = c.post("/api/ai/modelscope/verify", headers=headers, json={"token": SYNTHETIC_TOKEN})
    assert last is not None and last.status_code == 429 and last.json()["reason"] == "rate_limited"
