"""B5 生成单存储比对（花钱闸门持久层：pending→approved→submitted + taskIds，复用 agent_op_records）。"""
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.generation import order_store as gos
from opendesign_backend.domains import workspace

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


def _order(pid="prop-1", status="pending"):
    return {"orderId": pid, "proposalId": pid, "canvasId": "c1", "kind": "image",
            "modelKey": "opendesign::seedream", "status": status, "nodeIds": ["n1"],
            "targets": [{"nodeId": "n1", "modelKey": "opendesign::seedream", "prompt": "猫"}]}


def test_upsert_and_lookup(conn):
    uid = _uid(conn)
    gos.upsert_generation_order(conn, uid, _order())
    order = gos.lookup_generation_order(conn, uid, "prop-1")
    assert order["status"] == "pending" and order["canvasId"] == "c1"
    assert order["targets"][0]["prompt"] == "猫"


def test_status_flow(conn):
    uid = _uid(conn)
    gos.upsert_generation_order(conn, uid, _order())
    approved = gos.approve_generation_order(conn, uid, "prop-1", approved_by="owner")
    assert approved["status"] == "approved" and approved["approvedBy"] == "owner"
    submitted = gos.mark_generation_order_submitted(conn, uid, "prop-1", ["task-a", "task-b"], continuation_id="cont-1")
    assert submitted["status"] == "submitted"
    assert submitted["taskIds"] == ["task-a", "task-b"] and submitted["continuationId"] == "cont-1"
    assert gos.lookup_generation_order(conn, uid, "prop-1")["status"] == "submitted"


def test_upsert_idempotent_single_record(conn):
    uid = _uid(conn)
    gos.upsert_generation_order(conn, uid, _order())
    gos.upsert_generation_order(conn, uid, _order(status="approved"))
    assert conn.execute("SELECT COUNT(*) FROM agent_op_records WHERE op = ?", (gos.OP_NAME,)).fetchone()[0] == 1
    assert gos.lookup_generation_order(conn, uid, "prop-1")["status"] == "approved"


def test_list_by_canvas(conn):
    uid = _uid(conn)
    gos.upsert_generation_order(conn, uid, _order("p1"))
    gos.upsert_generation_order(conn, uid, _order("p2"))
    other = _order("p3"); other["canvasId"] = "c2"
    gos.upsert_generation_order(conn, uid, other)
    orders = gos.list_generation_orders(conn, uid, "c1")
    assert {o["proposalId"] for o in orders} == {"p1", "p2"}


def test_lookup_missing(conn):
    assert gos.lookup_generation_order(conn, _uid(conn), "nope") is None


def test_approve_missing_returns_none(conn):
    assert gos.approve_generation_order(conn, _uid(conn), "nope") is None