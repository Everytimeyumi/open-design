"""B8 worker 循环比对（领取→dispatch 执行→succeeded；空库停止）。"""
import json
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains.task import admission as task_admission, worker_loop as task_worker_loop
from opendesign_backend.domains import workspace

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"data": [{"url": f"http://127.0.0.1:{self.server.server_address[1]}/cat.png"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(PNG)))
        self.end_headers()
        self.wfile.write(PNG)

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


@pytest.mark.asyncio
async def test_worker_loop_processes_task(conn, upstream, tmp_path):
    uid = _uid(conn)
    summary = task_admission.admit(conn, uid, {"type": "canvas_image", "prompt": "猫",
                                               "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": "op-loop-001"}}})
    config_resolver = lambda task: {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    iterations = await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1",
                                                        config_resolver, max_iterations=5)
    assert iterations == 2  # 一次处理任务，一次空领取停止
    row = conn.execute("SELECT status, progress FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100


@pytest.mark.asyncio
async def test_worker_loop_empty(conn, upstream, tmp_path):
    config_resolver = lambda task: {"baseURL": upstream, "apiKey": "k", "model": "seedream"}
    iterations = await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1",
                                                        config_resolver, max_iterations=5)
    assert iterations == 1  # 空领取即停