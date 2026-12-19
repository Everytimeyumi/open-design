"""custom_proxy：自定义渠道中转。

URL/头/授权守卫见 outbound.py；本模块负责密钥注入、上游转发、响应脱敏（JSON/SSE/binary）
与错误分类。本地 profile 高限流/并发；密钥解析对自定义渠道返回空→用入站 Bearer。
"""
import json
import re

import httpx

from ..kernel.errors import AppError
from . import outbound
from .failure.classify import classify_http

CUSTOM_RELAY_REQUEST_MB = 999
CUSTOM_RELAY_RESPONSE_MB = 999
CUSTOM_RELAY_TIMEOUT_MINUTES = 10
_VIDEO_CONTENT_PATH = re.compile(r"(?:^|/)videos/[^/]+/content$")


def custom_relay_api_key(value):
    parts = (value or "").strip().split(" ", 1)
    if len(parts) != 2:
        raise AppError(401, "自定义渠道 API Key 无效", reason="unauthorized")
    scheme, api_key = parts[0], parts[1].strip()
    if scheme.lower() != "bearer" or not api_key or len(api_key) > 512 or "\r" in api_key or "\n" in api_key:
        raise AppError(401, "自定义渠道 API Key 无效", reason="unauthorized")
    return api_key


def redact_relay_secret(body, api_key):
    if not api_key:
        return body
    return body.replace(api_key.encode("utf-8"), b"[REDACTED]")


class RelayStreamRedactor:
    def __init__(self, secret):
        self.secret = secret.encode("utf-8") if secret else b""
        self.pending = b""

    def push(self, chunk, final):
        self.pending += chunk
        if not self.secret:
            result = self.pending
            self.pending = b""
            return result
        self.pending = self.pending.replace(self.secret, b"[REDACTED]")
        if final:
            result = self.pending
            self.pending = b""
            return result
        keep = self._prefix_suffix_length()
        cut = len(self.pending) - keep
        result = self.pending[:cut]
        self.pending = self.pending[cut:]
        return result

    def _prefix_suffix_length(self):
        limit = min(len(self.secret) - 1, len(self.pending))
        for length in range(limit, 0, -1):
            if self.pending[-length:] == self.secret[:length]:
                return length
        return 0


def _media_type(content_type):
    return (content_type or "").split(";")[0].strip().lower()


async def proxy_custom_relay(method, headers, body, user_id):
    target = outbound.validate_custom_relay_url(headers.get("x-canvas-upstream-url", ""))
    api_format = (headers.get("x-canvas-upstream-format") or "").strip().lower() or "openai"
    outbound.authorize_custom_relay(method, target, api_format, headers.get("content-type", ""))
    api_key = ""
    auth_header = (headers.get("authorization") or "").strip()
    if auth_header:
        api_key = custom_relay_api_key(auth_header)
    if not api_key:
        raise AppError(401, "自定义渠道 API Key 无效", reason="unauthorized")
    outbound_headers = outbound.decode_relay_outbound_headers(headers.get(outbound.CUSTOM_RELAY_HEADERS_HEADER.lower(), ""))
    request_limit = CUSTOM_RELAY_REQUEST_MB << 20
    if len(body) > request_limit:
        raise AppError(413, "自定义渠道请求超过配置上限", reason="invalid_argument")
    if method == "GET" and len(body) != 0:
        raise AppError(400, "模型列表请求不允许携带请求体", reason="invalid_argument")
    upstream_headers = {}
    content_type = headers.get("content-type")
    if content_type:
        upstream_headers["Content-Type"] = content_type
    if "text/event-stream" in (headers.get("accept") or "").lower():
        upstream_headers["Accept"] = "text/event-stream"
    else:
        upstream_headers["Accept"] = "application/json"
    for item in outbound_headers:
        upstream_headers[item["name"]] = item["value"]
    upstream_headers.setdefault("User-Agent", outbound.DEFAULT_OUTBOUND_USER_AGENT)
    if api_format == "gemini":
        upstream_headers["x-goog-api-key"] = api_key
    elif api_format == "claude":
        upstream_headers["x-api-key"] = api_key
        upstream_headers["anthropic-version"] = "2023-06-01"
    else:
        upstream_headers["Authorization"] = "Bearer " + api_key
    url = target.geturl()
    allow_binary = bool(_VIDEO_CONTENT_PATH.search(target.path)) or target.path.endswith("/audio/speech")
    response_limit = CUSTOM_RELAY_RESPONSE_MB << 20
    timeout = httpx.Timeout(CUSTOM_RELAY_TIMEOUT_MINUTES * 60.0)
    client = httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False)
    request = client.build_request(method, url, content=body, headers=upstream_headers)
    resp = await client.send(request, stream=True)
    return resp, client, api_key, response_limit, allow_binary


def project_relay_response(resp, api_key, response_limit, allow_binary):
    """非流式响应投影：返回 (status, headers, body_bytes) 或抛出 AppError。SSE 由路由流式处理。"""
    media_type = _media_type(resp.headers.get("content-type"))
    base_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if resp.status_code < 200 or resp.status_code >= 300:
        body = resp.content[: (64 << 10) + 1]
        if len(body) > (64 << 10):
            raise AppError(502, "自定义渠道上游请求失败", reason="bad_gateway")
        body = redact_relay_secret(body, api_key)
        if (media_type == "application/json" or media_type.endswith("+json")) and _json_valid(body):
            category = classify_http(resp.status_code, body.decode("utf-8", "replace")).category or ""
            if category:
                base_headers["X-Canvas-Failure-Category"] = category
            base_headers["Content-Type"] = "application/json; charset=utf-8"
            return resp.status_code, base_headers, body
        raise AppError(resp.status_code, _user_facing_provider_http_error(resp.status_code, body))
    if media_type == "text/event-stream":
        return None
    if allow_binary and (media_type.startswith("video/") or media_type.startswith("audio/") or media_type == "application/octet-stream"):
        body = resp.content
        if len(body) > response_limit:
            raise AppError(502, "自定义渠道上游返回了过大的媒体文件", reason="bad_gateway")
        base_headers["Content-Type"] = media_type
        return resp.status_code, base_headers, body
    if media_type != "application/json" and not media_type.endswith("+json"):
        raise AppError(502, "自定义渠道上游返回了不支持的内容类型", reason="bad_gateway")
    body = resp.content
    if len(body) > response_limit or not _json_valid(body):
        raise AppError(502, "自定义渠道上游返回无效或过大的 JSON", reason="bad_gateway")
    body = redact_relay_secret(body, api_key)
    base_headers["Content-Type"] = "application/json; charset=utf-8"
    return resp.status_code, base_headers, body


def _json_valid(body):
    try:
        json.loads(body)
        return True
    except (ValueError, TypeError):
        return False


def _user_facing_provider_http_error(status, body):
    text = body.decode("utf-8", "replace").strip()
    return text or f"自定义渠道上游请求失败（{status}）"