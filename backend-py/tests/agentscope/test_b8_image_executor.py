"""B8 图片执行器比对（OpenAI Images generations：data[].url/b64_json→images + usage + 无图错误）。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains.generation import executor as ge
from opendesign_backend.domains.operations.errors import OperationError


class _Handler(BaseHTTPRequestHandler):
    response = {"data": [{"url": "https://cdn.example/img.png"}], "usage": {"total_tokens": 10}}
    last_body = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        _Handler.last_body = json.loads(self.rfile.read(length))
        assert self.headers.get("Authorization") == "Bearer test-key"
        body = json.dumps(_Handler.response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _config(base_url):
    return {"baseURL": base_url, "apiKey": "test-key", "model": "seedream"}


@pytest.mark.asyncio
async def test_image_url_result(upstream):
    _Handler.response = {"data": [{"url": "https://cdn.example/img.png"}], "usage": {"total_tokens": 10}}
    result = await ge.run_image_task(_config(upstream), "一只猫", {"size": "1024x1024", "count": 2})
    assert result["mode"] == "image"
    assert result["images"] == [{"dataUrl": "https://cdn.example/img.png"}]
    assert result["usage"] == {"total_tokens": 10}
    assert _Handler.last_body["model"] == "seedream" and _Handler.last_body["n"] == 2
    assert _Handler.last_body["size"] == "1024x1024" and _Handler.last_body["prompt"] == "一只猫"


@pytest.mark.asyncio
async def test_image_b64_result(upstream):
    _Handler.response = {"data": [{"b64_json": "QUJD"}]}
    result = await ge.run_image_task(_config(upstream), "猫")
    assert result["images"] == [{"dataUrl": "data:image/png;base64,QUJD"}]


@pytest.mark.asyncio
async def test_image_no_images_error(upstream):
    _Handler.response = {"data": []}
    with pytest.raises(OperationError) as ei:
        await ge.run_image_task(_config(upstream), "猫")
    assert ei.value.reason == "no_images"


def test_image_data_urls_mixed():
    images = ge.image_data_urls({"data": [{"b64_json": "QQ"}, {"url": "https://x/y.png"}, {}]})
    assert images == [{"dataUrl": "data:image/png;base64,QQ"}, {"dataUrl": "https://x/y.png"}]


def test_api_url():
    assert ge.api_url("https://api.x.com/", "/images/generations") == "https://api.x.com/images/generations"