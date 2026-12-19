"""B2 assistant turns 行为合同比对（编码 assistantturns Begin/VerifyOpenTurnInTx/ScopeForHost 语义）。"""
import json
import sqlite3

import pytest

from opendesign_backend.domains.assistant import turns as at
from opendesign_backend.domains.operations.identity import Request, assistant_caller, manual_caller
from opendesign_backend.domains.operations.registry import Op, Registry

DDL = ("CREATE TABLE assistant_turns (continuation_invalidated numeric NOT NULL DEFAULT false, "
       "generation_authorization_json text, durable_native_sources text, durable_session_id text, "
       "turn_id text, user_id text NOT NULL, canvas_id text NOT NULL, permission_mode text, "
       "canvas_snapshots_json text, revision_before integer, created_at datetime, updated_at datetime, "
       "state text NOT NULL, selected_node_ids text, referenced_asset_ids text, referenced_canvas_ids text, "
       "associated_asset_ids text, associated_task_ids text, skill_pins_json text, undone numeric, "
       "change_json text, document text, PRIMARY KEY (turn_id))")
OPDDL = ("CREATE TABLE agent_op_records (user_id text, op_id text, op text, payload_hash text, status text, "
         "result_json text, turn_id text, caller_kind text, client_id text, client_label text, "
         "created_at datetime, updated_at datetime, PRIMARY KEY (user_id, op_id))")

TURN = "abc123def456"


def _reader(conn, user_id, canvas_id):
    return json.dumps({"revision": 3, "nodes": []}).encode()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.execute(DDL)
    c.execute(OPDDL)
    yield c
    c.close()


def _begin(conn, mode="canvas", turn=TURN, canvas="c1"):
    return at.begin(conn, "u1", canvas, turn, {"permission_mode": mode}, _reader)


def test_begin_inserts_and_returns_revision(conn):
    assert _begin(conn) == 3
    row = at._row(conn, TURN)
    assert row["state"] == "open" and row["revision_before"] == 3 and row["canvas_id"] == "c1"


def test_begin_idempotent_same_scope(conn):
    assert _begin(conn) == 3
    assert _begin(conn) == 3
    assert conn.execute("SELECT COUNT(*) FROM assistant_turns").fetchone()[0] == 1


def test_begin_collision(conn):
    _begin(conn)
    with pytest.raises(at.TurnError) as ei:
        _begin(conn, mode="read-only")
    assert ei.value.reason == "turn_id_conflict"


def test_invalid_turn_id(conn):
    with pytest.raises(at.TurnError) as ei:
        at.begin(conn, "u1", "c1", "NOT-HEX!", {"permission_mode": "canvas"}, _reader)
    assert ei.value.reason == "turn_not_found"


def test_guard_open_passes(conn):
    _begin(conn)
    at.verify_open_turn_in_tx(conn, "u1", TURN, "c1", _reader)


def test_guard_empty_turn_allowed(conn):
    at.verify_open_turn_in_tx(conn, "u1", "", "c1", _reader)


def test_guard_read_only_denied(conn):
    _begin(conn, mode="read-only")
    with pytest.raises(at.TurnError) as ei:
        at.verify_open_turn_in_tx(conn, "u1", TURN, "c1", _reader)
    assert ei.value.reason == "scope_denied"


def test_guard_missing_turn(conn):
    with pytest.raises(at.TurnError) as ei:
        at.verify_open_turn_in_tx(conn, "u1", TURN, "c1", _reader)
    assert ei.value.reason == "turn_not_open"


def test_guard_undone_denied(conn):
    _begin(conn)
    conn.execute("UPDATE assistant_turns SET undone = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(at.TurnError) as ei:
        at.verify_open_turn_in_tx(conn, "u1", TURN, "c1", _reader)
    assert ei.value.reason == "turn_not_open"


def test_guard_foreign_user_denied(conn):
    _begin(conn)
    with pytest.raises(at.TurnError) as ei:
        at.verify_open_turn_in_tx(conn, "other", TURN, "c1", _reader)
    assert ei.value.reason == "turn_not_open"


def test_guard_canvas_mismatch_denied(conn):
    _begin(conn, mode="canvas")
    with pytest.raises(at.TurnError) as ei:
        at.verify_open_turn_in_tx(conn, "u1", TURN, "other-canvas", _reader)
    assert ei.value.reason == "turn_not_open"


def test_guard_full_access_cross_canvas(conn):
    _begin(conn, mode="full-access")
    at.verify_open_turn_in_tx(conn, "u1", TURN, "other-canvas", _reader)
    rec = at.record_from_row(at._row(conn, TURN))
    assert "other-canvas" in rec.canvas_snapshots


def test_scope_for_host(conn):
    _begin(conn)
    scope = at.scope_for_host(conn, "u1", TURN)
    assert scope["permissionMode"] == "canvas" and scope["canvasId"] == "c1"
    assert at.scope_for_host(conn, "other", TURN) is None


def test_registry_turn_guard_integration(conn):
    _begin(conn, mode="read-only")
    reg = Registry()
    reg.register(Op(id="test.write", scope="canvas", handler=lambda ctx, p: {"revision": 1}))
    guard = lambda c, u, t, canvas: at.verify_open_turn_in_tx(c, u, t, canvas, _reader)
    req = Request(user_id="u1", op="test.write", op_id="op1",
                  params=b'{"canvasId":"c1"}', caller=manual_caller(), turn_id=TURN)
    with pytest.raises(Exception) as ei:
        reg.execute(req, conn, lambda c: object(), turn_guard=guard)
    assert ei.value.reason == "scope_denied"