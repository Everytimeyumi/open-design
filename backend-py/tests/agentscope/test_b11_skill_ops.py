"""B11 skill.catalog 读 op 比对（空目录/分页参数校验）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas.ops_read import CanvasDomain
from opendesign_backend.domains.operations.identity import Request, manual_caller
from opendesign_backend.domains.ops.factory import build_ops_registry
from opendesign_backend.domains.operations.errors import OperationError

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


def _catalog(conn, uid, params):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="skill.catalog", params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_skill_catalog_empty(conn):
    res = _catalog(conn, _uid(conn), {})
    assert res.result["skills"] == [] and res.result["total"] == 0
    assert res.result["offset"] == 0 and res.result["limit"] == 50


def test_skill_catalog_invalid_limit(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"limit": 100})
    assert ei.value.reason == "invalid_skill_catalog_query"


def test_skill_catalog_negative_offset(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"offset": -1})
    assert ei.value.reason == "invalid_skill_catalog_query"


def test_skill_catalog_id_too_long(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"id": "x" * 81})
    assert ei.value.reason == "invalid_skill_catalog_query"


def _get(conn, uid, params):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="skill.get", params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_skill_get_requires_id(conn):
    with pytest.raises(OperationError) as ei:
        _get(conn, _uid(conn), {})
    assert ei.value.reason == "invalid_skill_read"


def test_skill_get_missing_skill(conn):
    with pytest.raises(OperationError):
        _get(conn, _uid(conn), {"skillId": "nonexistent-skill"})