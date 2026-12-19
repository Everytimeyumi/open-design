"""B8 task worker 端到端比对（准入 canvas_image→上游执行→succeeded+result 落库；失败→failed）。"""
import json
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains.task import admission as task_admission, worker as task_worker
from opendesign_backend.domains import workspace

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class _Handler(BaseHTTPRequestHandler):
    response = {"data": [{"url": "https://cdn.example/cat.png"}]}
    status = 200
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps(_Handler.response).encode()
        self.send_response(_Handler.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(_Handler.png)))
        self.end_headers()
        self.wfile.write(_Handler.png)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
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


def _admit(conn, uid):
    return task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只猫", "provider": "managed", "model": "seedream",
        "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": "op-img-001", "size": "1024x1024"}}})


@pytest.mark.asyncio
async def test_admit_execute_succeeded(conn, upstream):
    uid = _uid(conn)
    _Handler.status = 200
    _Handler.response = {"data": [{"url": upstream + "/cat.png"}]}
    summary = _admit(conn, uid)
    assert summary["status"] == "queued"
    config = {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    result = await task_worker.execute_image_task(conn, uid, summary["id"], config)
    assert result["images"][0]["dataUrl"].startswith("data:image/png;base64,")
    assert result["images"][0]["mimeType"] == "image/png"
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    assert json.loads(row[2])["images"][0]["dataUrl"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_execute_failure_marks_failed(conn, upstream):
    uid = _uid(conn)
    _Handler.status = 500
    _Handler.response = {"error": "boom"}
    summary = _admit(conn, uid)
    config = {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    with pytest.raises(Exception):
        await task_worker.execute_image_task(conn, uid, summary["id"], config)
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed"


@pytest.mark.asyncio
async def test_execute_idempotent_admit_single_task(conn, upstream):
    uid = _uid(conn)
    _Handler.status = 200
    _Handler.response = {"data": [{"b64_json": "QUJD"}]}
    s1 = _admit(conn, uid)
    s2 = _admit(conn, uid)
    assert s1["id"] == s2["id"]
    config = {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    await task_worker.execute_image_task(conn, uid, s1["id"], config)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_image_worker_stores_resource(conn, upstream, tmp_path):
    uid = _uid(conn)
    _Handler.status = 200
    _Handler.response = {"data": [{"url": upstream + "/cat.png"}]}
    summary = _admit(conn, uid)
    config = {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    result = await task_worker.execute_image_task(conn, uid, summary["id"], config, data_dir=str(tmp_path))
    image = result["images"][0]
    assert image["resourceId"]
    row = conn.execute("SELECT status, mime_type, object_key FROM resources WHERE id = ?", (image["resourceId"],)).fetchone()
    assert row[0] == "ready" and row[1] == "image/png"
    assert (tmp_path / "resources" / row[2]).read_bytes().startswith(b"\x89PNG")