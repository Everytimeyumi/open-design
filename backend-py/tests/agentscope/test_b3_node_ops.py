"""B3 canvas 节点级 ops 比对（node.update patch/nodes.create 批量/edge.create 连线+重复+自环）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.canvas import projects as canvas_projects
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


def _setup(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "title": "旧", "type": "image"}, {"id": "n2", "type": "image"}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    return uid, build_ops_registry()


def _exec(reg, conn, uid, op, op_id, params):
    req = Request(user_id=uid, op=op, op_id=op_id, params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def _rev(conn, uid):
    return canvas_projects.get_canvas_project(conn, uid, "c1")["revision"]


def test_node_update_patch(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.node.update", "op-u",
                {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "patch": {"title": "新标题"}})
    assert res.result["node"]["title"] == "新标题" and res.result["revision"] == rev + 1


def test_nodes_create_batch(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.nodes.create", "op-c",
                {"canvasId": "c1", "expectedRevision": rev,
                 "nodes": [{"title": "A", "type": "image"}, {"title": "B", "type": "video"}]})
    assert len(res.result["created"]) == 2 and res.result["created"][0]["title"] == "A"
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    assert len(doc["nodes"]) == 4
    created = doc["nodes"][-2:]
    assert [node["width"] for node in created] == [720, 720]
    assert [node["height"] for node in created] == [405, 405]
    first, second = (node["position"] for node in created)
    assert first == {"x": 760, "y": 0}
    assert second == {"x": 1520, "y": 0}


def test_nodes_create_respects_explicit_position_and_type_size(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.nodes.create", "op-c2",
                {"canvasId": "c1", "expectedRevision": rev,
                 "nodes": [{"title": "T", "type": "text"}, {"title": "M", "type": "audio", "position": {"x": 12, "y": 34}}]})
    assert len(res.result["created"]) == 2
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    text_node, moved = doc["nodes"][-2:]
    assert (text_node["width"], text_node["height"]) == (350, 350)
    assert (moved["width"], moved["height"]) == (320, 320)
    assert moved["position"] == {"x": 12, "y": 34}
    assert text_node["position"] != moved["position"]


def test_edge_create_and_duplicate(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    res = _exec(reg, conn, uid, "canvas.edge.create", "op-e",
                {"canvasId": "c1", "fromNodeId": "n1", "toNodeId": "n2", "expectedRevision": rev})
    assert res.result["created"] is True and res.result["duplicate"] is False
    rev2 = _rev(conn, uid)
    res2 = _exec(reg, conn, uid, "canvas.edge.create", "op-e2",
                 {"canvasId": "c1", "fromNodeId": "n1", "toNodeId": "n2", "expectedRevision": rev2})
    assert res2.result["duplicate"] is True and res2.result["created"] is False


def test_edge_self_loop_rejected(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    with pytest.raises(OperationError) as ei:
        _exec(reg, conn, uid, "canvas.edge.create", "op-s",
              {"canvasId": "c1", "fromNodeId": "n1", "toNodeId": "n1", "expectedRevision": rev})
    assert ei.value.reason == "self_loop"


def test_node_update_empty_patch(conn):
    uid, reg = _setup(conn)
    rev = _rev(conn, uid)
    with pytest.raises(OperationError) as ei:
        _exec(reg, conn, uid, "canvas.node.update", "op-p",
              {"canvasId": "c1", "nodeId": "n1", "expectedRevision": rev, "patch": {}})
    assert ei.value.reason == "empty_patch"