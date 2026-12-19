"""B8 视频执行器比对（异步 create→轮询 processing→succeeded videos；failed→error）。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains.generation import video as gv
from opendesign_backend.domains.operations.errors import OperationError


class _Handler(BaseHTTPRequestHandler):
    polls = 0
    succeed_after = 2
    fail = False

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"id": "vid-1", "status": "pending"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        _Handler.polls += 1
        if _Handler.fail:
            payload = {"status": "failed", "message": "审核拒绝"}
        elif _Handler.polls >= _Handler.succeed_after:
            payload = {"status": "succeeded", "videos": [{"url": "https://cdn.example/v.mp4"}]}
        else:
            payload = {"status": "processing"}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    _Handler.polls = 0
    _Handler.fail = False
    _Handler.succeed_after = 2
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _config(base_url):
    return {"baseURL": base_url, "apiKey": "k", "model": "seedance"}


@pytest.mark.asyncio
async def test_video_create_poll_succeeded(upstream):
    result = await gv.run_video_task(_config(upstream), "/videos", {"model": "seedance", "prompt": "猫跑"},
                                     "/videos/{taskId}", interval=0.01, max_attempts=10)
    assert result["mode"] == "video" and result["providerRequestId"] == "vid-1"
    assert result["videos"] == [{"url": "https://cdn.example/v.mp4", "kind": "video"}]
    assert _Handler.polls >= 2


@pytest.mark.asyncio
async def test_video_failed(upstream):
    _Handler.fail = True
    with pytest.raises(OperationError) as ei:
        await gv.run_video_task(_config(upstream), "/videos", {"prompt": "x"}, "/videos/{taskId}",
                                interval=0.01, max_attempts=10)
    assert ei.value.reason == "generation_failed"


@pytest.mark.asyncio
async def test_video_poll_timeout(upstream):
    _Handler.succeed_after = 100
    with pytest.raises(OperationError) as ei:
        await gv.run_video_task(_config(upstream), "/videos", {"prompt": "x"}, "/videos/{taskId}",
                                interval=0.01, max_attempts=3)
    assert ei.value.reason == "poll_timeout"


@pytest.mark.asyncio
async def test_video_worker_succeeded(upstream, tmp_path):
    import pathlib
    import sqlite3
    from opendesign_backend.domains.task import admission as task_admission, worker as task_worker
    from opendesign_backend.domains import workspace
    schema = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema.read_text())
    workspace.ensure_local_workspace(conn)
    conn.commit()
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    _Handler.polls = 0
    _Handler.succeed_after = 2
    _Handler.fail = False
    summary = task_admission.admit(conn, uid, {"type": "canvas_video", "prompt": "猫跑",
                                               "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": "op-vid-001"}}})
    result = await task_worker.execute_video_task(conn, uid, summary["id"], _config(upstream),
                                                  "/videos", {"model": "seedance", "prompt": "猫跑"},
                                                  "/videos/{taskId}", interval=0.01, max_attempts=10)
    assert result["mode"] == "video" and result["videos"][0]["url"] == "https://cdn.example/v.mp4"
    row = conn.execute("SELECT status, progress FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    conn.close()


@pytest.mark.asyncio
async def test_video_materialize_to_resource(tmp_path):
    import pathlib
    import sqlite3
    from opendesign_backend.domains.media import materialize as media_materialize
    from opendesign_backend.domains import workspace
    mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64

    class _MP4Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(mp4)))
            self.end_headers()
            self.wfile.write(mp4)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _MP4Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v.mp4"
    schema = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema.read_text())
    workspace.ensure_local_workspace(conn)
    conn.commit()
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    videos = await media_materialize.materialize_video_resources([{"url": url}], conn, str(tmp_path), uid)
    server.shutdown()
    assert videos[0]["resourceId"] and videos[0]["mimeType"] == "video/mp4"
    assert "url" not in videos[0]
    row = conn.execute("SELECT kind, mime_type FROM resources WHERE id = ?", (videos[0]["resourceId"],)).fetchone()
    assert row[0] == "video" and row[1] == "video/mp4"
    conn.close()