"""B11 asset.list 读 op 比对（分页素材/kind 过滤/facet 计数）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas.ops_read import CanvasDomain
from opendesign_backend.domains.operations.identity import Request, manual_caller
from opendesign_backend.domains.ops.factory import build_ops_registry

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


def _seed_asset(conn, uid, aid="a1", kind="image", title="猫"):
    conn.execute("INSERT INTO assets (id, user_id, kind, category, status, title, payload_json, "
                 "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                 (aid, uid, kind, "", "active", title, "{}", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
    conn.commit()


def _list(conn, uid, params):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="asset.list", params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_asset_list_returns_assets(conn):
    uid = _uid(conn)
    _seed_asset(conn, uid)
    res = _list(conn, uid, {"page": 1, "pageSize": 40})
    assert res.result["total"] == 1 and len(res.result["assets"]) == 1
    assert res.result["page"] == 1 and "kindCounts" in res.result


def test_asset_list_kind_filter(conn):
    uid = _uid(conn)
    _seed_asset(conn, uid, "a1", "image")
    _seed_asset(conn, uid, "a2", "video")
    res = _list(conn, uid, {"kind": "video"})
    assert res.result["total"] == 1 and len(res.result["assets"]) == 1
    assert res.result["kindCounts"].get("video") == 1


def test_asset_list_empty(conn):
    res = _list(conn, _uid(conn), {})
    assert res.result["total"] == 0 and res.result["assets"] == []