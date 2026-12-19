"""B8 媒体物化比对（图片 URL→下载→image MIME 校验→dataUrl；data: 直通；非 image 拒绝）。"""
import base64
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains.media import materialize as mm
from opendesign_backend.domains.operations.errors import OperationError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class _Handler(BaseHTTPRequestHandler):
    body = PNG
    content_type = "image/png"

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", _Handler.content_type)
        self.send_header("Content-Length", str(len(_Handler.body)))
        self.end_headers()
        self.wfile.write(_Handler.body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.mark.asyncio
async def test_materialize_url_to_data_url(upstream):
    _Handler.body = PNG
    _Handler.content_type = "image/png"
    images = [{"dataUrl": upstream + "/cat.png"}]
    result = await mm.materialize_image_data_urls(images)
    assert result[0]["dataUrl"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert result[0]["mimeType"] == "image/png"


@pytest.mark.asyncio
async def test_materialize_data_url_passthrough(upstream):
    images = [{"dataUrl": "data:image/png;base64,QUJD"}]
    result = await mm.materialize_image_data_urls(images)
    assert result[0]["dataUrl"] == "data:image/png;base64,QUJD"


@pytest.mark.asyncio
async def test_materialize_rejects_non_image(upstream):
    _Handler.body = b'{"error": "not an image"}'
    _Handler.content_type = "application/json"
    with pytest.raises(OperationError) as ei:
        await mm.materialize_image_data_urls([{"dataUrl": upstream + "/x"}])
    assert ei.value.reason == "invalid_media"


@pytest.mark.asyncio
async def test_materialize_rejects_non_http(upstream):
    with pytest.raises(OperationError) as ei:
        await mm.materialize_image_data_urls([{"dataUrl": "ftp://x/cat.png"}])
    assert ei.value.reason == "invalid_media_url"


def test_detect_mime_magic():
    assert mm._detect_mime(PNG, "application/octet-stream") == "image/png"
    assert mm._detect_mime(b"\xff\xd8\xff\xe0", "") == "image/jpeg"