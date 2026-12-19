"""B4 分镜 append op 行为合同比对（rowId/镜号服务端分配 + 5 字段白名单 + 镜头列 UI 拥有）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.canvas import projects as canvas_projects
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


def _setup(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "sb1", "type": "script", "metadata": {"storyboard": {"rows": []}}}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    return uid, build_ops_registry()


def _exec(reg, conn, uid, op_id, params):
    req = Request(user_id=uid, op="canvas.script.rows.append", op_id=op_id,
                  params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def _rows(conn, uid):
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    node = next(n for n in doc["nodes"] if n["id"] == "sb1")
    return node["metadata"]["storyboard"]["rows"]


def test_append_assigns_id_and_shot_number(conn):
    uid, reg = _setup(conn)
    rev = canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]
    res = _exec(reg, conn, uid, "op-a", {"canvasId": "c1", "nodeId": "sb1", "expectedRevision": rev,
                                        "rows": [{"plotDescription": "开场"}, {"dialogue": "你好"}]})
    assert res.result["rowCount"] == 2 and len(res.result["created"]) == 2
    assert res.result["created"][0]["shotNumber"] == 1
    assert res.result["created"][1]["shotNumber"] == 2
    rows = _rows(conn, uid)
    assert rows[0]["id"].startswith("shot-") and rows[0]["plotDescription"] == "开场"
    assert rows[0]["durationSeconds"] == 6.0 and rows[0]["status"] == "idle"
    assert rows[1]["dialogue"] == "你好"


def test_whitelist_ignores_cinematography_columns(conn):
    uid, reg = _setup(conn)
    rev = canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]
    _exec(reg, conn, uid, "op-w", {"canvasId": "c1", "nodeId": "sb1", "expectedRevision": rev,
                                   "rows": [{"imageGenerationPrompt": "特写镜头，柔光打光",
                                             "shotSize": "特写", "lightingAndAtmosphere": "柔光", "camera": "推轨"}]})
    row = _rows(conn, uid)[0]
    assert row["imageGenerationPrompt"] == "特写镜头，柔光打光"
    # UI 拥有的结构化列：agent 写入被忽略，保持默认空
    assert row["shotSize"] == "" and row["lightingAndAtmosphere"] == "" and row["camera"] == ""


def test_append_replay(conn):
    uid, reg = _setup(conn)
    rev = canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]
    params = {"canvasId": "c1", "nodeId": "sb1", "expectedRevision": rev, "rows": [{"plotDescription": "x"}]}
    r1 = _exec(reg, conn, uid, "op-r", params)
    r2 = _exec(reg, conn, uid, "op-r", params)
    assert r1.replayed is False and r2.replayed is True
    assert len(_rows(conn, uid)) == 1  # 幂等：不重复追加


def test_append_node_not_found(conn):
    uid, reg = _setup(conn)
    rev = canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "op-n", {"canvasId": "c1", "nodeId": "ghost", "expectedRevision": rev,
                                       "rows": [{"plotDescription": "x"}]})
    assert ei.value.reason == "node_not_in_canvas"


def test_append_empty_rows_rejected(conn):
    uid, reg = _setup(conn)
    rev = canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "op-e", {"canvasId": "c1", "nodeId": "sb1", "expectedRevision": rev, "rows": []})
    assert ei.value.reason == "invalid_rows"