"""阿里云 Token Plan 原生媒体协议（图片 / 视频 / 语音）适配。

覆盖：
- 三条协议在 builtin registry 注册（能力分类正确）；
- create/poll 请求规格（原生 DashScope 路径、异步头、请求体形状）；
- 协议 → 能力映射（modelcatalog defaults）；
- 音频协议白名单放行 dashscope-token-plan-tts（不影响 openai-audio / async-audio）；
- worker_loop 端到端：canvas_image / canvas_audio / canvas_video 三种任务都走原生路径并物化产物。

上游全部用本地 mock 服务 + 合成密钥，绝不使用真实 sk-sp- key。
"""
import json
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.generation import executor as generation_executor
from opendesign_backend.domains.modelcatalog import defaults as modelcatalog_defaults
from opendesign_backend.domains.protocol import builtin as protocol_builtin
from opendesign_backend.domains.task import capability as task_capability
from opendesign_backend.domains.task import admission as task_admission
from opendesign_backend.domains.task import worker as task_worker
from opendesign_backend.domains.task import worker_loop as task_worker_loop

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (2).to_bytes(4, "big") + (3).to_bytes(4, "big") + b"\x00" * 20
WAV = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + b"\x00" * 24 + b"data" + b"\x00" * 4
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32

IMAGE_PROTOCOL = "dashscope-token-plan-image"
VIDEO_PROTOCOL = "dashscope-token-plan-video"
TTS_PROTOCOL = "dashscope-token-plan-tts"


# ---------------------------------------------------------------- 协议注册与请求规格


def test_token_plan_protocols_are_registered_with_capabilities():
    registry = protocol_builtin.builtins()
    expected = {IMAGE_PROTOCOL: "image", VIDEO_PROTOCOL: "video", TTS_PROTOCOL: "audio"}
    for protocol_id, capability in expected.items():
        adapter = protocol_builtin.resolve(registry, protocol_id)
        assert adapter is not None, f"{protocol_id} 未注册"
        assert adapter["info"]["categories"] == [capability]


def test_token_plan_image_create_spec_uses_native_multimodal_path():
    adapter = protocol_builtin.resolve(protocol_builtin.builtins(), IMAGE_PROTOCOL)
    spec = adapter["create"]({"model": "qwen-image-3.0-pro", "prompt": "一只猫", "size": "1024x1024"})
    assert spec["method"] == "POST"
    assert spec["path"] == "/api/v1/services/aigc/multimodal-generation/generation"
    assert spec["body"]["model"] == "qwen-image-3.0-pro"
    assert spec["body"]["input"]["messages"][0]["content"][0]["text"] == "一只猫"
    # 上游只认 <宽>*<高>
    assert spec["body"]["parameters"]["size"] == "1024*1024"


def test_token_plan_video_create_spec_carries_async_header_and_poll_path():
    adapter = protocol_builtin.resolve(protocol_builtin.builtins(), VIDEO_PROTOCOL)
    spec = adapter["create"]({"model": "wan3.0-video", "prompt": "苹果旋转", "size": "1920x1080"})
    assert spec["method"] == "POST"
    assert spec["path"] == "/api/v1/services/aigc/video-generation/video-synthesis"
    assert spec["headers"]["X-DashScope-Async"] == "enable"
    assert spec["body"]["model"] == "wan3.0-video"
    assert spec["body"]["input"]["prompt"] == "苹果旋转"
    assert spec["body"]["parameters"]["size"] == "1920*1080"
    poll = adapter["poll"]({"taskId": "task-tp-1"})
    assert poll["method"] == "GET"
    assert poll["path"] == "/api/v1/tasks/task-tp-1"


def test_token_plan_tts_create_spec_keeps_voice_inside_input():
    adapter = protocol_builtin.resolve(protocol_builtin.builtins(), TTS_PROTOCOL)
    spec = adapter["create"]({"model": "qwen-audio-3.0-tts-plus", "prompt": "你好",
                              "voice": "longanlingxin", "format": "wav"})
    assert spec["method"] == "POST"
    assert spec["path"] == "/api/v1/services/audio/tts/SpeechSynthesizer"
    assert spec["body"]["model"] == "qwen-audio-3.0-tts-plus"
    assert spec["body"]["input"]["text"] == "你好"
    assert spec["body"]["input"]["voice"] == "longanlingxin"
    assert spec["body"]["input"]["format"] == "wav"


def test_token_plan_protocols_map_to_capabilities():
    assert modelcatalog_defaults.default_capability_for_protocol(IMAGE_PROTOCOL) == "image"
    assert modelcatalog_defaults.default_capability_for_protocol(VIDEO_PROTOCOL) == "video"
    assert modelcatalog_defaults.default_capability_for_protocol(TTS_PROTOCOL) == "audio"


def test_audio_capability_accepts_token_plan_tts_protocol(conn):
    config = {"baseUrl": "https://example.test", "model": "qwen-audio-3.0-tts-plus",
              "protocol": TTS_PROTOCOL}
    result = task_capability.validate_configured_task(conn, {"mode": "audio", "prompt": "台词",
                                                             "config": config})
    assert result["mode"] == "audio"


# ---------------------------------------------------------------- 上游 mock


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.captured["path"] = self.path
        self.server.captured["body"] = body
        self.server.captured["async_header"] = self.headers.get("X-DashScope-Async")
        if self.path.endswith("/multimodal-generation/generation"):
            self._json({"output": {"choices": [{"message": {"role": "assistant", "content": [
                {"type": "image", "image": f"http://127.0.0.1:{self.server.server_address[1]}/cat.png"}]}}]},
                "usage": {"output_image_count": 1}})
            return
        if self.path.endswith("/tts/SpeechSynthesizer"):
            self._json({"output": {"audio": {"url": f"http://127.0.0.1:{self.server.server_address[1]}/tts.wav",
                                             "id": "audio-1", "expires_at": 1796829575}},
                         "usage": {"characters": 2}})
            return
        if self.path.endswith("/video-generation/video-synthesis"):
            self._json({"output": {"task_id": "task-tp-1", "task_status": "PENDING"}})
            return
        self._json({"code": "InvalidParameter", "message": "url error"})

    def do_GET(self):
        if self.path == "/cat.png":
            self._binary(PNG, "image/png")
            return
        if self.path == "/tts.wav":
            self._binary(WAV, "audio/wav")
            return
        if self.path == "/clip.mp4":
            self._binary(MP4, "video/mp4")
            return
        if self.path.startswith("/api/v1/tasks/"):
            self.server.polls += 1
            if self.server.polls < 2:
                self._json({"output": {"task_id": "task-tp-1", "task_status": "RUNNING"}})
                return
            self._json({"output": {"task_id": "task-tp-1", "task_status": "SUCCEEDED",
                                   "video_url": f"http://127.0.0.1:{self.server.server_address[1]}/clip.mp4"}})
            return
        self.send_response(404)
        self.end_headers()

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _binary(self, payload, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    server.polls = 0
    server.captured = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


# ---------------------------------------------------------------- 端到端


@pytest.mark.asyncio
async def test_token_plan_image_task_materializes_output(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只猫",
        "input": {"config": {"baseUrl": base, "model": "qwen-image-3.0-pro"},
                  "metadata": {"clientOperationId": "op-tp-image-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "qwen-image-3.0-pro", "protocol": IMAGE_PROTOCOL}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    result = json.loads(row[2])
    assert result["mode"] == "image" and result["images"]
    assert result["images"][0]["resourceId"]
    assert upstream.captured["path"] == "/api/v1/services/aigc/multimodal-generation/generation"
    assert upstream.captured["body"]["input"]["messages"][0]["content"][0]["text"] == "一只猫"


@pytest.mark.asyncio
async def test_token_plan_tts_executor_returns_audio_reference(upstream):
    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    config = {"baseURL": base, "apiKey": "synthetic-key", "model": "qwen-audio-3.0-tts-plus",
              "protocol": TTS_PROTOCOL}
    result = await generation_executor.run_audio_task(config, "台词", {"audioVoice": "longanlingxin",
                                                                     "audioFormat": "wav"})
    assert result["mode"] == "audio"
    assert result["audio"]["url"].endswith("/tts.wav")
    assert upstream.captured["path"] == "/api/v1/services/audio/tts/SpeechSynthesizer"
    body = upstream.captured["body"]
    assert body["input"]["text"] == "台词"
    assert body["input"]["voice"] == "longanlingxin"
    assert body["input"]["format"] == "wav"


@pytest.mark.asyncio
async def test_token_plan_video_task_materializes_output(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    task_id = "video-task-tp-1"
    conn.execute(
        "INSERT INTO tasks (id, user_id, type, status, stage, prompt, model, input_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (task_id, uid, "canvas_video", "queued", "等待队列调度", "苹果旋转", "wan3.0-video",
         json.dumps({"mode": "video", "prompt": "苹果旋转",
                     "config": {"baseUrl": base, "model": "wan3.0-video"},
                     "metadata": {"clientOperationId": "op-tp-video-001"}}),
         "2026-01-01 00:00:00", "2026-01-01 00:00:00"))
    conn.commit()
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "wan3.0-video", "protocol": VIDEO_PROTOCOL}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    result = json.loads(row[2])
    assert result["mode"] == "video" and result["videos"]
    assert result["videos"][0]["resourceId"]
    assert upstream.captured["path"] == "/api/v1/services/aigc/video-generation/video-synthesis"
    assert upstream.captured["async_header"] == "enable"


# ---------------------------------------------------------------- Token Plan 网关地址与协议兜底


def test_token_plan_native_base_strips_compatible_mode_prefix():
    """用户常填 compatible-mode/v1 兼容地址；原生媒体接口必须回到站点根路径。"""
    from opendesign_backend.domains import channel_url

    assert channel_url.is_token_plan_base(
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
    assert channel_url.is_token_plan_base(
        "https://ws-team-1.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
    assert not channel_url.is_token_plan_base("https://example.com/v1")

    native = "https://token-plan.cn-beijing.maas.aliyuncs.com"
    assert channel_url.token_plan_native_base(
        "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1") == native
    assert channel_url.api_url(native, protocol_builtin.TOKEN_PLAN_IMAGE_PATH) == (
        native + "/api/v1/services/aigc/multimodal-generation/generation")
    # 本地 mock / 第三方地址保持原样，不吞掉它们的路径前缀。
    assert channel_url.token_plan_native_base("http://127.0.0.1:9000/v1") == "http://127.0.0.1:9000/v1"


def test_token_plan_protocol_override_for_generic_media_profiles():
    """Token Plan 渠道存成通用 OpenAI 协议时，媒体能力运行时改走原生协议。"""
    base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    image = protocol_builtin.apply_token_plan_protocol(
        {"baseUrl": base, "interfaceType": "openai-image", "model": "qwen-image-3.0-pro"}, "image")
    assert image["protocol"] == IMAGE_PROTOCOL
    assert image["interfaceType"] == IMAGE_PROTOCOL

    video = protocol_builtin.apply_token_plan_protocol(
        {"baseUrl": base, "interfaceType": "newapi", "model": "wan3.0-video"}, "video")
    assert video["protocol"] == VIDEO_PROTOCOL

    tts = protocol_builtin.apply_token_plan_protocol(
        {"baseUrl": base, "interfaceType": "openai-audio", "model": "qwen-audio-3.0-tts-plus"}, "audio")
    assert tts["protocol"] == TTS_PROTOCOL

    # 识别类模型、文本协议、用户显式选择的其他协议、非 Token Plan 渠道都不能被改写。
    for config, capability in [
        ({"baseUrl": base, "interfaceType": "openai-audio", "model": "qwen-audio-3.0-asr-flash"}, "audio"),
        ({"baseUrl": base, "interfaceType": "chat-completion", "model": "deepseek-v4.1-flash-1214"}, "text"),
        ({"baseUrl": base, "interfaceType": "gemini-image", "model": "qwen-image-3.0-pro"}, "image"),
        ({"baseUrl": "https://example.com/v1", "interfaceType": "openai-image", "model": "qwen-image-3.0-pro"}, "image"),
    ]:
        assert protocol_builtin.apply_token_plan_protocol(config, capability) is config


def test_token_plan_image_size_normalizes_ratio_to_pixels():
    """界面传来 16:9 这类比例时，要换成上游要求的 <宽>*<高>。"""
    assert generation_executor.token_plan_image_size("16:9") == "1536*864"
    assert generation_executor.token_plan_image_size(" 9:16 ") == "864*1536"
    assert generation_executor.token_plan_image_size("1024x1024") == "1024*1024"
    assert generation_executor.token_plan_image_size("auto") == ""
    assert generation_executor.token_plan_image_size("unknown") == ""


@pytest.mark.asyncio
async def test_token_plan_image_task_overrides_openai_profile_and_maps_ratio(
        conn, upstream, tmp_path, monkeypatch):
    """回归：协议存成 openai-image + compatible-mode 地址时，旧配置也能原生出图。"""
    from opendesign_backend.domains import channel_url

    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    monkeypatch.setattr(channel_url, "is_token_plan_base",
                        lambda value: "token-plan.test" in str(value or ""))
    monkeypatch.setattr(channel_url, "token_plan_native_base",
                        lambda value: base if "token-plan.test" in str(value or "")
                        else channel_url.clean_base(value))
    uid = _uid(conn)
    input_config = {
        "baseUrl": "https://token-plan.test/compatible-mode/v1",
        "interfaceType": "openai-image",
        "model": "qwen-image-3.0-pro",
        "size": "16:9",
    }
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只猫",
        "input": {"config": input_config,
                  "metadata": {"clientOperationId": "op-tp-image-ratio-001"}}})
    config_resolver = lambda task: {"baseURL": input_config["baseUrl"], "apiKey": "synthetic-key",
                                    "model": input_config["model"], "protocol": "openai-image",
                                    "size": input_config["size"]}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    result = json.loads(row[2])
    assert result["mode"] == "image" and result["images"][0]["resourceId"]
    assert upstream.captured["path"] == "/api/v1/services/aigc/multimodal-generation/generation"
    assert upstream.captured["body"]["parameters"]["size"] == "1536*864"
