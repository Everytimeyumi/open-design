"""B10 turn change 重建 + undo 比对（回执重建 change→恢复前置文档为新 revision→undone）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.assistant import turns as at
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant.turns_change import change_from_receipts
from opendesign_backend.domains.canvas.ops_read import CanvasDomain
from opendesign_backend.domains.operations.identity import Request, manual_caller
from opendesign_backend.domains.ops.factory import build_ops_registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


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


def _reader(conn, user_id, canvas_id):
    return json.dumps(canvas_projects.get_canvas_project(conn, user_id, canvas_id)).encode()


def _setup(conn):
    uid = _uid(conn)
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}], "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    at.begin(conn, uid, "c1", TURN, {"permission_mode": "canvas"}, lambda c, u, cid: _reader(c, u, cid))
    return uid


def _move(conn, uid):
    reg = build_ops_registry()
    guard = lambda c, u, t, cid: at.verify_open_turn_in_tx(c, u, t, cid, lambda cc, uu, ci: _reader(cc, uu, ci))
    req = Request(user_id=uid, op="canvas.node.move", op_id=f"{TURN}:tc1",
                  params=json.dumps({"canvasId": "c1", "nodeId": "n1", "expectedRevision": 1,
                                     "position": {"x": 9, "y": 9}}).encode(),
                  caller=manual_caller(), turn_id=TURN)
    return reg.execute(req, conn, lambda c: CanvasDomain(c), turn_guard=guard)


def test_change_from_receipts(conn):
    uid = _setup(conn)
    _move(conn, uid)
    receipts = at._succeeded_by_turn(conn, uid, TURN)
    change = change_from_receipts({"turnId": TURN, "canvasId": "c1", "revisionBefore": 1}, receipts)
    assert change["revisionAfter"] == 2 and change["updatedNodeIds"] == ["n1"]
    assert change["operationIds"] == [f"{TURN}:tc1"]


def test_undo_restores_pre_turn_document(conn):
    uid = _setup(conn)
    _move(conn, uid)
    assert canvas_projects.get_canvas_project(conn, uid, "c1")["nodes"][0]["position"] == {"x": 9, "y": 9}
    restored_rev = at.undo_turn(conn, uid, "c1", TURN, lambda c, u, cid: _reader(c, u, cid))
    assert restored_rev == 3
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    assert doc["nodes"][0]["position"] == {"x": 0, "y": 0}
    assert at._row(conn, TURN)["undone"] == 1


def test_undo_no_change(conn):
    uid = _setup(conn)
    with pytest.raises(at.TurnError) as ei:
        at.undo_turn(conn, uid, "c1", TURN, lambda c, u, cid: _reader(c, u, cid))
    assert ei.value.reason == "turn_has_no_change"


def test_undo_canvas_changed_since(conn):
    uid = _setup(conn)
    _move(conn, uid)
    # 轮外再改画布（revision 3），undo 应拒绝
    reg = build_ops_registry()
    req = Request(user_id=uid, op="canvas.node.move", op_id="outside-op",
                  params=json.dumps({"canvasId": "c1", "nodeId": "n1", "expectedRevision": 2,
                                     "position": {"x": 5, "y": 5}}).encode(), caller=manual_caller())
    reg.execute(req, conn, lambda c: CanvasDomain(c))
    with pytest.raises(at.TurnError) as ei:
        at.undo_turn(conn, uid, "c1", TURN, lambda c, u, cid: _reader(c, u, cid))
    assert ei.value.reason == "canvas_changed_since_turn"


def test_undo_already_undone(conn):
    uid = _setup(conn)
    _move(conn, uid)
    at.undo_turn(conn, uid, "c1", TURN, lambda c, u, cid: _reader(c, u, cid))
    with pytest.raises(at.TurnError) as ei:
        at.undo_turn(conn, uid, "c1", TURN, lambda c, u, cid: _reader(c, u, cid))
    assert ei.value.reason == "turn_already_undone"