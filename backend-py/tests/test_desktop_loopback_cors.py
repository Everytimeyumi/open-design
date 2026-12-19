# -*- coding: utf-8 -*-
"""桌面壳 opendesign://app 直连回环 sidecar 的 CORS 预检与鉴权边界。"""
import asyncio
import json

from opendesign_backend.api.auth import AuthMatrixMiddleware


async def _request(middleware, method, path, headers=None, client=("127.0.0.1", 50000)):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()],
        "client": client,
        "server": ("127.0.0.1", 43123),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await middleware(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    response_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start["headers"]}
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], response_headers, body


def _middleware(tmp_path, app_calls):
    async def app(scope, receive, send):
        app_calls.append(scope["method"])
        raw = json.dumps({"ok": True}).encode()
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": raw})

    return AuthMatrixMiddleware(app, str(tmp_path), launch_token="launch-token", nonce="nonce-1")


def test_preflight_allows_only_shell_origin_on_loopback(tmp_path):
    calls = []
    mw = _middleware(tmp_path, calls)
    status, headers, body = asyncio.run(_request(mw, "OPTIONS", "/api/tasks", {
        "Origin": "opendesign://app",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-desktop-token,x-opendesign-instance-nonce",
    }))
    assert status == 204 and body == b""
    assert headers["access-control-allow-origin"] == "opendesign://app"
    assert headers["access-control-allow-credentials"] == "true"
    assert "x-opendesign-instance-nonce" in headers["access-control-allow-headers"]
    assert "POST" in headers["access-control-allow-methods"]
    assert calls == []


def test_authenticated_loopback_response_carries_cors_headers(tmp_path):
    calls = []
    mw = _middleware(tmp_path, calls)
    status, headers, _ = asyncio.run(_request(mw, "GET", "/api/tasks", {
        "Origin": "opendesign://app",
        "X-Desktop-Token": "launch-token",
        "X-Opendesign-Instance-Nonce": "nonce-1",
    }))
    assert status == 200
    assert headers["access-control-allow-origin"] == "opendesign://app"
    assert headers["access-control-allow-credentials"] == "true"
    assert headers["vary"] == "Origin"
    assert calls == ["GET"]


def test_missing_nonce_still_rejected_even_with_cors_origin(tmp_path):
    calls = []
    mw = _middleware(tmp_path, calls)
    status, headers, _ = asyncio.run(_request(mw, "GET", "/api/tasks", {
        "Origin": "opendesign://app",
        "X-Desktop-Token": "launch-token",
    }))
    assert status == 403
    assert headers["access-control-allow-origin"] == "opendesign://app"
    assert calls == []


def test_untrusted_or_non_loopback_origins_get_no_cors_headers(tmp_path):
    calls = []
    mw = _middleware(tmp_path, calls)
    headers = {"X-Desktop-Token": "launch-token", "X-Opendesign-Instance-Nonce": "nonce-1"}
    status, response_headers, _ = asyncio.run(_request(mw, "GET", "/api/tasks", {
        **headers, "Origin": "https://evil.example",
    }))
    assert status == 200
    assert "access-control-allow-origin" not in response_headers

    status, response_headers, _ = asyncio.run(_request(mw, "OPTIONS", "/api/tasks", {
        "Origin": "opendesign://app",
    }, client=("192.168.1.20", 50000)))
    assert status == 403
    assert "access-control-allow-origin" not in response_headers
    assert calls == ["GET"]
