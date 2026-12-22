"""自定义渠道模型目录：目录 URL 与请求 URL 的拼接规则。"""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains import channel_catalog as cc
from opendesign_backend.domains import modelconfig, providerpreset
from opendesign_backend.domains.catalog_video_capability import normalize_catalog_video_capability

OFFICIAL_VIDEO = {
    "references": {"promptMaxChars": 8000, "minImages": 0, "maxImages": 9, "maxVideos": 3,
                   "maxAudios": 1, "maxImageBytes": 1, "maxVideoBytes": 1,
                   "maxVideoDurationSeconds": 15, "maxAudioBytes": 1, "maxAudioDurationSeconds": 15},
    "duration": {"selection": "range", "min": 1, "max": 15, "step": 1, "default": 6},
    "ratios": ["16:9"], "defaultRatio": "16:9", "resolutions": ["720p"], "defaultResolution": "720p",
    "generateAudio": {"supported": True, "default": True}, "watermark": {"supported": False, "default": False},
    "operations": ["text_to_video", "image_to_video", "reference_to_video"], "defaultOperation": "text_to_video",
}


def _raises(fn, reason=None, status=None):
    with pytest.raises(AppError) as exc:
        fn()
    if reason is not None:
        assert exc.value.reason == reason
    if status is not None:
        assert exc.value.status == status
    return exc.value


def test_parse_openai_and_gemini():
    items = cc.parse_channel_model_catalog(
        b'{"data":[{"id":"models/b"},{"id":"a","display_name":"A","model_type":"image"}]}', "openai")
    assert [i["id"] for i in items] == ["a", "b"]
    assert items[0]["displayName"] == "A" and items[0]["modelType"] == "image"
    items = cc.parse_channel_model_catalog(b'{"models":[{"name":"models/gemini-pro"}]}', "gemini")
    assert len(items) == 1 and items[0]["id"] == "gemini-pro"


def test_parse_rejects_invalid_and_upstream_error():
    _raises(lambda: cc.parse_channel_model_catalog(b'{"message":"ok"}', "openai"), "catalog_response_invalid", 502)
    _raises(lambda: cc.parse_channel_model_catalog(b"not-json", "openai"), "catalog_response_invalid", 502)
    _raises(lambda: cc.parse_channel_model_catalog(b'{"error":{"message":"nope"}}', "openai"), "catalog_upstream_rejected", 502)
    _raises(lambda: cc.parse_channel_model_catalog(b'{"code":1}', "openai"), "catalog_upstream_rejected", 502)


def test_validate_catalog_request():
    _raises(lambda: cc.validate_catalog_request("", "k", ""), "invalid_argument", 400)
    _raises(lambda: cc.validate_catalog_request("https://example.com/v1", "", ""), "invalid_argument", 400)
    _raises(lambda: cc.validate_catalog_request("https://example.com/v1", "k", "claude"), "invalid_argument", 400)
    base, key, fmt = cc.validate_catalog_request(" https://example.com/v1/ ", " k ", "")
    assert (base, key, fmt) == ("https://example.com/v1", "k", "openai")


def test_overlay_official_contract_and_clears_invalid():
    items = cc.parse_channel_model_catalog(json.dumps({"data": [{
        "id": "seedance-2.0", "video_capabilities": OFFICIAL_VIDEO, "video_capabilities_version": " 1 ",
    }]}).encode(), "openai")
    items = cc.overlay_catalog_video_capabilities(items)
    assert items[0]["videoCapabilitiesVersion"] == "1"
    want, ok = normalize_catalog_video_capability(OFFICIAL_VIDEO)
    assert ok and items[0]["videoCapabilities"] == want
    cleared = cc.overlay_catalog_video_capabilities(cc.parse_channel_model_catalog(json.dumps({"data": [
        {"id": "bad", "video_capabilities": {"operations": ["text_to_video"]}, "video_capabilities_version": "1"},
        {"id": "empty", "video_capabilities": None},
    ]}).encode(), "openai"))
    for item in cleared:
        assert item["videoCapabilities"] is cc._ABSENT
        assert item["videoCapabilitiesVersion"] is None


def test_marshal_omitempty_shape():
    items = cc.load_channel_model_catalog(b'{"data":[{"id":"m1"}]}', "openai")
    assert items == [{"id": "m1", "defaultParameters": {}, "options": {}}]
    rich = cc.load_channel_model_catalog(json.dumps({"data": [{
        "id": "m2", "display_name": "M2", "model_type": "video", "supported_endpoint_types": ["video"],
        "supports_images": True, "min_images": 0, "max_images": 4,
        "default_parameters": {"aspect_ratio": "16:9"},
        "options": {"resolution": [{"value": "720p", "label": "高清"}, {"value": "1080p"}]},
    }]}).encode(), "openai")
    assert rich[0] == {
        "id": "m2", "displayName": "M2", "modelType": "video", "supportedEndpointTypes": ["video"],
        "defaultParameters": {"aspectRatio": "16:9"},
        "options": {"resolution": [{"value": "720p", "label": "高清"}, {"value": "1080p"}]},
        "supportsImages": True, "minImages": 0, "maxImages": 4,
    }


def test_channel_catalog_url():
    assert cc.channel_catalog_url("https://api.example.com", "openai") == "https://api.example.com/v1/models"
    assert cc.channel_catalog_url("https://api.example.com/v1", "openai") == "https://api.example.com/v1/models"
    assert cc.channel_catalog_url("https://googleapis.com", "gemini") == \
        "https://googleapis.com/v1beta/models"
    assert cc.channel_catalog_url("https://googleapis.com/v1beta", "gemini") == \
        "https://googleapis.com/v1beta/models"


def test_channel_request_urls():
    out = cc.channel_request_urls("https://api.example.com/v1", "openai", ["chat-completion", "openai-response", "claude-api"])
    assert out["catalog"] == "https://api.example.com/v1/models"
    assert out["text"] == {
        "chat-completion": "https://api.example.com/v1/chat/completions",
        "openai-response": "https://api.example.com/v1/responses",
        "claude-api": "https://api.example.com/v1/messages",
    }
    empty = cc.channel_request_urls("", "openai", ["chat-completion"])
    assert empty == {"catalog": "", "text": {}}
    gemini = cc.channel_request_urls("https://googleapis.com", "gemini", ["", "chat-completion"])
    assert "" not in gemini["text"]
    claude_default = cc.channel_request_urls("https://api.example.com", "claude", [""])
    assert claude_default["text"][""] == "https://api.example.com/v1/messages"
    assert claude_default["catalog"] == ""


def test_resolve_custom_channel_noop():
    payload = {"baseUrl": "https://api.modelscope.cn/v1", "apiKey": "user-key", "channelId": "custom-1"}
    cc.resolve_channel_models_request(payload, lambda: {"channels": [{"id": "opendesign", "apiKey": "managed", "baseUrl": "https://example.test"}]})
    assert payload["apiKey"] == "user-key" and payload["baseUrl"] == "https://api.modelscope.cn/v1"


def test_managed_channel_is_retired():
    """官方算力通道已下线：托管凭据不再可解析，历史配置拿到明确原因。"""
    payload = {"channelId": "opendesign", "apiKey": ""}
    with pytest.raises(AppError) as exc:
        cc.resolve_channel_models_request(payload, lambda: {"channels": [{"id": "opendesign", "apiKey": "managed"}]})
    assert exc.value.reason == "managed_channel_retired"
    assert "官方算力通道已下线" in str(exc.value)
    assert payload == {"channelId": "opendesign", "apiKey": ""}


def test_no_builtin_managed_channel_is_created():
    """本地配置不再内置官方算力渠道：只保留用户自己的渠道。"""
    assert modelconfig.merge_builtin_presets({})["channels"] == []
    config = {"channels": [{"id": "user-1", "baseUrl": "https://api.example.com",
                            "models": ["gpt-4o-mini"], "modelProfiles": []}]}
    merged = modelconfig.merge_builtin_presets(config)
    assert [channel["id"] for channel in merged["channels"]] == ["user-1"]
    assert merged["channels"][0]["baseUrl"] == "https://api.example.com"
    assert providerpreset.is_opendesign_endpoint("https://other.example.test") is False


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen_path = self.path
        self.server.seen_headers = self.headers
        status, body = self.server.reply
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _serve(reply):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.reply = reply
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


def test_fetch_success_and_auth_headers():
    server, base = _serve((200, b'{"data":[{"id":"m1"}]}'))
    try:
        data = asyncio.run(cc.fetch_channel_model_catalog_bytes(base, "openai", "tok", []))
        assert json.loads(data)["data"][0]["id"] == "m1"
        assert server.seen_path == "/v1/models"
        assert server.seen_headers.get("Authorization") == "Bearer tok"
    finally:
        server.shutdown()
    server, base = _serve((200, b'{"models":[]}'))
    try:
        asyncio.run(cc.fetch_channel_model_catalog_bytes(base, "gemini", "gkey", []))
        assert server.seen_headers.get("X-Goog-Api-Key") == "gkey"
        assert server.seen_path == "/v1beta/models"
    finally:
        server.shutdown()


@pytest.mark.parametrize("status,reason", [
    (401, "catalog_auth_failed"), (403, "catalog_auth_failed"),
    (404, "catalog_unsupported"), (405, "catalog_unsupported"), (501, "catalog_unsupported"),
    (429, "catalog_rate_limited"), (500, "catalog_upstream_failed"),
])
def test_fetch_http_error_mapping(status, reason):
    server, base = _serve((status, b'{"error":{"message":"boom"}}'))
    try:
        err = _raises(lambda: asyncio.run(cc.fetch_channel_model_catalog_bytes(base, "openai", "tok", [])), reason, 502)
        assert err.message
    finally:
        server.shutdown()


def test_fetch_ssrf_rejects_address():
    _raises(lambda: asyncio.run(cc.fetch_channel_model_catalog_bytes("ftp://example.com", "openai", "tok", [])),
            "catalog_address_invalid", 400)


def test_binding_errors_are_distinguished_for_catalog():
    aliyun = cc._http_catalog_error(
        401, b'{"error":{"message":"Please bind your Alibaba Cloud account before use."}}')
    assert aliyun.reason == "catalog_alibaba_cloud_unbound" and "阿里云" in aliyun.message
    email = cc._http_catalog_error(
        403, b'{"error":{"message":"For account security, please complete your profile via email verification."}}')
    assert email.reason == "catalog_email_unverified" and "邮箱" in email.message
    generic = cc._http_catalog_error(401, b'{"error":{"message":"invalid api key"}}')
    assert generic.reason == "catalog_auth_failed"


def test_fetch_maps_binding_error_reason():
    server, base = _serve((401, b'{"error":{"message":"Please bind your Alibaba Cloud account before use."}}'))
    try:
        err = _raises(lambda: asyncio.run(cc.fetch_channel_model_catalog_bytes(base, "openai", "tok", [])),
                      "catalog_alibaba_cloud_unbound", 502)
        assert "阿里云" in err.message
    finally:
        server.shutdown()
    server, base = _serve((403, b'{"error":{"message":"please complete your profile via email verification"}}'))
    try:
        _raises(lambda: asyncio.run(cc.fetch_channel_model_catalog_bytes(base, "openai", "tok", [])),
                "catalog_email_unverified", 502)
    finally:
        server.shutdown()