"""路由外层鉴权矩阵：按 business_catalog.json 逐路由声明鉴权主体与只读限制。"""
import hmac
import ipaddress
import json
from pathlib import Path

from ..runtime import instance_nonce
from ..runtime.credentials import ClientRegistry, owner_token_matches

BUSINESS_CATALOG = json.loads(
    (Path(__file__).parent / "business_catalog.json").read_text(encoding="utf-8")
)


def _loopback(scope) -> bool:
    client = scope.get("client")
    if not client:
        return False
    try:
        return ipaddress.ip_address(client[0]).is_loopback
    except ValueError:
        return False


def _match_business(method: str, path: str):
    if method == "GET" and path == "/api/business/tools":
        return {"readOnly": True}
    p = path.removeprefix("/api")
    for tool in BUSINESS_CATALOG:
        if method != tool["method"]:
            continue
        a, b = tool["path"].split("/"), p.split("/")
        if len(a) != len(b):
            continue
        match = True
        for i in range(1, len(a)):
            if b[i] in ("", ".", "..") or "\\" in b[i] or "%" in b[i] or (not a[i].startswith(":") and a[i] != b[i]):
                match = False
                break
        if match:
            return tool
    return None


def _is_ops_entry(method: str, path: str) -> bool:
    if method == "GET" and path in ("/api/ops", "/api/ops/orders", "/api/ops/external-writes"):
        return True
    if method != "POST" or not path.startswith("/api/ops/"):
        return False
    op = path[len("/api/ops/"):]
    if op.startswith("orders/") and op.endswith("/approve"):
        pid = op[len("orders/"):-len("/approve")]
        return bool(pid) and "/" not in pid
    if op.startswith("external-writes/") and op.endswith("/undo"):
        oid = op[len("external-writes/"):-len("/undo")]
        return bool(oid) and "/" not in oid
    return bool(op) and op != "clients" and "/" not in op


async def _send_json(send, status: int, body: dict):
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": raw})


class AuthMatrixMiddleware:
    def __init__(self, app, data_dir: str, launch_token: str = "", nonce: str = ""):
        self.app = app
        self.data_dir = data_dir
        self.launch_token = launch_token
        self.nonce = nonce
        self.clients = ClientRegistry(data_dir)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        method, path = scope["method"], scope["path"]
        loopback = _loopback(scope)
        client_id = headers.get("x-opendesign-client", "")
        bearer = headers.get("authorization", "").removeprefix("Bearer ").strip()
        owner = headers.get("x-opendesign-owner", "").strip()
        desktop_token = headers.get("x-desktop-token", "")

        # 桌面壳页面（opendesign://app）直连回环端口时浏览器会做 CORS 预检。
        # 只对本机回环 + 精确壳页面 origin 放行 CORS 头；实际业务请求仍必须通过下面的
        # token + nonce 鉴权，预检本身不返回任何数据。
        origin = headers.get("origin", "").strip()
        cors_origin = origin if loopback and origin == "opendesign://app" else ""
        if cors_origin:
            original_send = send

            async def send(message):
                if message.get("type") == "http.response.start":
                    response_headers = [(k, v) for k, v in (message.get("headers") or [])
                                        if k.lower() not in (b"access-control-allow-origin", b"access-control-allow-credentials")]
                    response_headers.append((b"access-control-allow-origin", cors_origin.encode("latin-1")))
                    response_headers.append((b"access-control-allow-credentials", b"true"))
                    if not any(k.lower() == b"vary" for k, _ in response_headers):
                        response_headers.append((b"vary", b"Origin"))
                    message = {**message, "headers": response_headers}
                await original_send(message)

            if method == "OPTIONS" and path.startswith("/api"):
                requested_headers = headers.get("access-control-request-headers", "").strip()
                allow_headers = requested_headers or (
                    "authorization, content-type, accept, x-desktop-token, "
                    "x-opendesign-instance-nonce, x-opendesign-ui-bootstrap, "
                    "x-opendesign-ui-session, x-opendesign-owner"
                )
                await send({"type": "http.response.start", "status": 204, "headers": [
                    (b"access-control-allow-methods", b"GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS"),
                    (b"access-control-allow-headers", allow_headers.encode("latin-1")),
                    (b"access-control-max-age", b"600"),
                ]})
                await send({"type": "http.response.body", "body": b""})
                return

        # 实例 nonce：父进程注入后，每个请求都必须出示。
        # 未配置 nonce 时整段跳过，保持 server 形态可用。
        if self.nonce and not instance_nonce.nonce_matches(
                self.nonce, headers.get(instance_nonce.INSTANCE_HEADER, "")):
            await _send_json(send, 403, {"code": 403, "data": None,
                                         "msg": "桌面运行时授权无效",
                                         "reason": "desktop_token_required"})
            return

        async def protected():
            if self.launch_token:
                # /health 是父进程探针，身份由 nonce 证明（上面已校验），不走桌面 token。
                if method == "OPTIONS" or path in ("/api/health/live", "/health"):
                    await self.app(scope, receive, send)
                    return
                if not hmac.compare_digest(desktop_token.encode(), self.launch_token.encode()):
                    await _send_json(send, 403, {"code": 403, "data": None,
                                                 "msg": "桌面运行时授权无效",
                                                 "reason": "desktop_token_required"})
                    return
            scope.setdefault("state", {})["desktop_authenticated"] = bool(self.launch_token)
            await self.app(scope, receive, send)

        tool = _match_business(method, path)
        if tool and loopback:
            reg = self.clients.lookup(client_id, bearer)
            if reg:
                if reg.get("mode") == "read-only" and not tool["readOnly"]:
                    await _send_json(send, 403, {"code": 403, "reason": "read_only_client", "msg": "此连接仅支持读取"})
                    return
                if headers.get("x-opendesign-agent-turn") or headers.get("x-opendesign-agent-token") or not loopback:
                    await _send_json(send, 403, {"code": 403, "reason": "invalid_external_identity", "msg": "外部调用不能使用助手身份"})
                    return
                scope.setdefault("state", {})["external_read_only"] = reg.get("mode") == "read-only"
                await self.app(scope, receive, send)
                return
            if client_id == "" and owner_token_matches(self.data_dir, owner) and loopback:
                if self.launch_token and not hmac.compare_digest(
                        desktop_token.encode(), self.launch_token.encode()):
                    await protected()
                    return
                scope.setdefault("state", {})["external_read_only"] = False
                await self.app(scope, receive, send)
                return
        if _is_ops_entry(method, path) and loopback:
            if self.clients.lookup(client_id, bearer):
                await self.app(scope, receive, send)
                return
            if client_id == "" and owner_token_matches(self.data_dir, owner) and loopback:
                await self.app(scope, receive, send)
                return
        if client_id != "":
            if self.launch_token and not hmac.compare_digest(
                    desktop_token.encode(), self.launch_token.encode()):
                await protected()
                return
            await _send_json(send, 403, {"code": 403, "reason": "external_business_forbidden", "msg": "该接口不支持外部调用"})
            return
        await protected()