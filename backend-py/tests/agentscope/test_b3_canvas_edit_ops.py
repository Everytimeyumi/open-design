"""B3 canvas 编辑 ops 行为合同比对（node.move/node.delete/edge.delete + revision CAS + 幂等）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas.ops_edit import register_canvas_edit_ops
from opendesign_backend.domains.canvas.ops_read import CanvasDomain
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


def _setup(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}, {"id": "n2", "position": {"x": 5, "y": 5}}],
           "connections": [{"id": "e1", "fromNodeId": "n1", "toNodeId": "n2"}]}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    reg = Registry()
    register_canvas_edit_ops(reg)
    return uid, reg


def _rev(conn, uid):
    return canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]


def _exec(reg, conn, uid, op, op_id, params):
    req = Request(user_id=uid, op=op, op_id=op_id, params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_node_move(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.node.move", "op-move",
                {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "position": {"x": 10, "y": 20}})
    assert res.result["revision"] == rev + 1 and res.result["nodeId"] == "n1"
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    n1 = next(n for n in doc["nodes"] if n["id"] == "n1")
    assert n1["position"] == {"x": 10, "y": 20}


def test_node_delete_removes_edges(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.node.delete", "op-del",
                {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev})
    assert res.result["deletedNodeIds"] == ["n1"] and "e1" in res.result["deletedEdgeIds"]
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    assert all(n["id"] != "n1" for n in doc["nodes"])
    assert all(e["id"] != "e1" for e in doc["connections"])


def test_edge_delete(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.edge.delete", "op-edge",
                {"canvasId": "c1", "edgeId": "e1", "expectedRevision": rev})
    assert res.result["deletedEdgeIds"] == ["e1"]


def test_edit_replay(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    params = {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "position": {"x": 1, "y": 2}}
    r1 = _exec(reg, conn, uid, "canvas.node.move", "op-r", params)
    r2 = _exec(reg, conn, uid, "canvas.node.move", "op-r", params)
    assert r1.replayed is False and r2.replayed is True and r2.result == r1.result


def test_stale_revision_conflict(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    _exec(reg, conn, uid, "canvas.node.move", "op-a",
          {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "position": {"x": 1, "y": 2}})
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "canvas.node.move", "op-b",
              {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "position": {"x": 3, "y": 4}})
    assert ei.value.code == "conflict"


def test_node_not_in_canvas(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "canvas.node.delete", "op-x",
              {"canvasId": "c1", "nodeId": "ghost", "expectedRevision": rev})
    assert ei.value.reason == "node_not_in_canvas"


def test_invalid_position(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, uid, "canvas.node.move", "op-p",
              {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "position": {"x": 1e9, "y": 0}})
    assert ei.value.reason == "invalid_position"