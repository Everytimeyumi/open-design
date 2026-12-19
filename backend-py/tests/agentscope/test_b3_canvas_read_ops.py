"""B3 canvas 读 ops 行为合同比对（canvas.get/search 经注册表 + sanitizeForClient 洗敏）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas.ops_read import (CanvasDomain, register_canvas_read_ops,
                                                        sanitize_for_client)
from opendesign_backend.domains.operations.identity import Request, manual_caller
from opendesign_backend.domains.operations.registry import Registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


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


def _seed_canvas(conn, uid, cid="c1", title="T"):
    raw = json.dumps({"id": cid, "title": title, "revision": 0, "nodes": [], "connections": []}).encode()
    canvas_projects.upsert_canvas_project(conn, uid, raw)


def _exec(reg, conn, uid, op, params):
    req = Request(user_id=uid, op=op, params=params, caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_canvas_get(conn):
    uid = _uid(conn)
    _seed_canvas(conn, uid)
    reg = Registry()
    register_canvas_read_ops(reg)
    res = _exec(reg, conn, uid, "canvas.get", b'{"canvasId":"c1"}')
    assert res.result["canvasId"] == "c1"
    assert res.result["canvas"]["title"] == "T"
    assert res.replayed is False


def test_canvas_get_missing(conn):
    uid = _uid(conn)
    reg = Registry()
    register_canvas_read_ops(reg)
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "canvas.get", b'{"canvasId":"nope"}')
    assert ei.value.reason == "canvas_not_found"


def test_canvas_get_requires_canvas_id(conn):
    uid = _uid(conn)
    reg = Registry()
    register_canvas_read_ops(reg)
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "canvas.get", b'{}')
    assert ei.value.reason == "invalid_params"


def test_canvas_search(conn):
    uid = _uid(conn)
    _seed_canvas(conn, uid, "c1", "Alpha")
    _seed_canvas(conn, uid, "c2", "Beta")
    reg = Registry()
    register_canvas_read_ops(reg)
    res = _exec(reg, conn, uid, "canvas.search", b'{"page":1,"pageSize":20}')
    assert isinstance(res.result, dict)


def test_sanitize_redacts_secrets():
    doc = {"apiKey": "sk-123", "nested": {"token": "t", "ok": 1},
           "url": "https://x.com?api_key=secret", "plain": "hello"}
    out = sanitize_for_client(doc)
    assert out["apiKey"] == "[redacted]"
    assert out["nested"]["token"] == "[redacted]" and out["nested"]["ok"] == 1
    assert out["url"] == "https://x.com"
    assert out["plain"] == "hello"