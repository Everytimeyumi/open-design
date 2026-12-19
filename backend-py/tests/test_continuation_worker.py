"""Continuation worker 租约/reply barrier 离线测试。

仅任务结果投影与模型 NDJSON 被 mock；schema 迁移、CAS、业务轮次和停泊态均使用真实 sqlite。
"""
import asyncio
import json
import pathlib
import sqlite3
import threading
from unittest.mock import Mock

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant import continuations as continuations, turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.assistant import continuation_worker as worker
from opendesign_backend.domains.assistant_engine import assistant_agent_state, assistant_sessions

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
SOURCE_TURN = "aabbccdd11223344"
SESSION = "durable:11111111-1111-1111-1111-111111111111"
WORKER_COLUMNS = {"lease_owner", "lease_until", "attempt_count", "last_error", "reply_id",
                  "parked_tool_calls_json", "resume_results_json"}


def _connect(path=":memory:"):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@pytest.fixture()
def conn():
    c = _connect()
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "continuations.sqlite3"
    c = _connect(str(path))
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    c.close()
    return str(path)


def _row(conn, sql, args=()):
    cur = conn.execute(sql, args)
    columns = [item[0] for item in cur.description]
    value = cur.fetchone()
    return dict(zip(columns, value)) if value is not None else None


def _columns(conn):
    return {item[1] for item in conn.execute("PRAGMA table_info(assistant_continuations)")}


def _setup(conn):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    document = {
        "id": "c1",
        "title": "continuation worker",
        "revision": 0,
        "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "cat"}}],
        "connections": [],
    }
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(document).encode())
    sid = assistant_sessions.create(conn, uid, "c1", SESSION)
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", SOURCE_TURN, {"permission_mode": "canvas"}, reader)
    conn.execute(
        "UPDATE assistant_turns SET state=?, durable_session_id=? WHERE turn_id=?",
        (assistant_turns.STATE_SETTLED, sid, SOURCE_TURN),
    )
    conn.commit()
    return uid, sid


def _arm(conn, uid, sid, proposal_id="gp-one"):
    return continuations.arm_continuation(conn, uid, {
        "canvasId": "c1",
        "sessionId": sid,
        "sourceTurnId": SOURCE_TURN,
        "proposalId": proposal_id,
        "kind": "image",
        "nodeIds": ["n1"],
    })


def _claim(conn, uid, cont_id, owner="worker-a", revision=None, barrier_ids=(), lease_seconds=120):
    return continuations.claim_continuation(
        conn,
        uid,
        cont_id,
        expected_revision=revision,
        lease_owner=owner,
        lease_seconds=lease_seconds,
        barrier_ids=barrier_ids,
    )


def _ready_results(monkeypatch):
    # 保留真实 claim/verify SQL 路径，只绕过付费任务与资源实体化准备。
    monkeypatch.setattr(
        continuations,
        "_continuation_results",
        lambda conn, row: (["task-ready"], ["n1"], None),
    )


def _park(conn, uid, sid, proposal_id="gp-one"):
    call = {
        "id": "external-call-1",
        "name": "canvas.generation.submit",
        "input": json.dumps({"canvasId": "c1", "proposalId": proposal_id, "nodeIds": ["n1"]}),
    }
    assistant_agent_state.save_state(
        conn, sid, uid, {"engine": "offline-scripted"}, reply_id="reply-1", parked_tool_calls=[call]
    )
    return call


def _pending(uid, sid, cont_id):
    return {"id": cont_id, "user_id": uid, "canvas_id": "c1", "session_id": sid}


def test_ensure_worker_schema_adds_v29_columns_once_and_preserves_row(conn):
    assert not WORKER_COLUMNS & _columns(conn)
    conn.execute(
        "INSERT INTO assistant_continuations (id,user_id,canvas_id,session_id,scope_id,scope_revision,"
        "source_turn_id,proposal_id,kind,permission_mode,source_node_ids,manifest_json,request_id,turn_id,"
        "state,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy", "u1", "c1", SESSION, SESSION, 1, SOURCE_TURN, "gp-legacy", "image", "canvas",
         '["n1"]', "{}", "generation_legacy", "1111111111111111", "waiting", 7, "then", "then"),
    )
    conn.commit()

    continuations.ensure_worker_schema(conn)
    first_schema = list(conn.execute("PRAGMA table_info(assistant_continuations)"))
    continuations.ensure_worker_schema(conn)
    second_schema = list(conn.execute("PRAGMA table_info(assistant_continuations)"))

    assert WORKER_COLUMNS <= _columns(conn)
    assert first_schema == second_schema
    legacy = _row(conn, "SELECT * FROM assistant_continuations WHERE id='legacy'")
    assert legacy["state"] == "waiting" and legacy["revision"] == 7
    assert legacy["lease_owner"] is None and legacy["lease_until"] is None and legacy["last_error"] is None
    assert legacy["attempt_count"] == 0


def test_claim_same_revision_has_one_winner_and_one_turn(db_path, monkeypatch):
    setup = _connect(db_path)
    uid, sid = _setup(setup)
    cont_id = _arm(setup, uid, sid)["id"]
    revision = _row(setup, "SELECT revision FROM assistant_continuations WHERE id=?", (cont_id,))["revision"]
    setup.close()
    _ready_results(monkeypatch)

    start = threading.Barrier(2)
    outcomes = []
    errors = []
    lock = threading.Lock()

    def claim(owner):
        c = _connect(db_path)
        try:
            start.wait(timeout=5)
            view, claimed = _claim(c, uid, cont_id, owner=owner, revision=revision)
            with lock:
                outcomes.append((owner, view, claimed))
        except Exception as err:  # 线程内异常需回传主线程断言。
            with lock:
                errors.append(err)
        finally:
            c.close()

    threads = [threading.Thread(target=claim, args=(owner,)) for owner in ("worker-a", "worker-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    assert sum(claimed for _owner, _view, claimed in outcomes) == 1
    check = _connect(db_path)
    try:
        row = _row(check, "SELECT * FROM assistant_continuations WHERE id=?", (cont_id,))
        assert row["state"] == "claimed" and row["attempt_count"] == 1
        assert row["revision"] == revision + 1
        assert row["lease_owner"] in {"worker-a", "worker-b"} and row["lease_until"]
        assert check.execute("SELECT COUNT(*) FROM assistant_turns WHERE turn_id=?", (cont_id,)).fetchone()[0] == 1
    finally:
        check.close()


def test_barrier_ids_claim_only_one_external_call(conn, monkeypatch):
    uid, sid = _setup(conn)
    views = [_arm(conn, uid, sid, "gp-%d" % index) for index in range(1, 4)]
    calls = [
        {"id": "call-%d" % index, "name": "canvas.generation.submit",
         "input": json.dumps({"proposalId": "gp-%d" % index})}
        for index in range(1, 4)
    ]
    barrier_ids = continuations.continuation_ids_for_calls(conn, uid, calls, "c1", sid)
    assert barrier_ids == [view["id"] for view in views]
    _ready_results(monkeypatch)

    selected = views[0]["id"]
    _claim(conn, uid, selected, revision=views[0]["revision"], barrier_ids=barrier_ids)

    rows = [_row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],)) for view in views]
    assert [row["state"] for row in rows] == ["claimed", "satisfied", "satisfied"]
    assert rows[0]["attempt_count"] == 1
    assert all(row["attempt_count"] == 0 and row["lease_owner"] is None for row in rows[1:])
    assert conn.execute("SELECT COUNT(*) FROM assistant_turns WHERE turn_id IN (?,?,?)",
                        tuple(view["id"] for view in views)).fetchone()[0] == 1


def test_recover_orphans_fails_claimed_and_running_but_keeps_waiting(conn, monkeypatch):
    uid, sid = _setup(conn)
    views = [_arm(conn, uid, sid, "gp-%d" % index) for index in range(1, 4)]
    _ready_results(monkeypatch)
    _claim(conn, uid, views[0]["id"], owner="worker-a", revision=views[0]["revision"])
    assistant_turns.finalize(conn, views[0]["id"])
    _claim(conn, uid, views[1]["id"], owner="worker-b", revision=views[1]["revision"])
    continuations.verify_continuation(conn, uid, views[1]["id"], views[1]["id"], sid, lease_owner="worker-b")

    assert continuations.recover_orphaned_continuations(conn) == 2

    rows = [_row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],)) for view in views]
    assert [row["state"] for row in rows] == ["failed", "failed", "waiting"]
    assert all(row["last_error"] == "worker_restart" for row in rows[:2])
    assert all(row["lease_owner"] is None and row["lease_until"] is None for row in rows[:2])
    assert rows[2]["attempt_count"] == 0 and rows[2]["last_error"] is None
    for view in views[:2]:
        assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],))["state"] == "settled"
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (views[2]["id"],)) is None
    assert continuations.recover_orphaned_continuations(conn) == 0


def test_mark_done_requires_lease_owner(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _ready_results(monkeypatch)
    _claim(conn, uid, view["id"], owner="worker-a", revision=view["revision"])
    before = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))

    assert continuations.mark_continuation_done(conn, view["id"], "worker-b") == 0
    assert _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],)) == before
    assert continuations.mark_continuation_done(conn, view["id"], "worker-a") == 1

    after = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert after["state"] == "done" and after["revision"] == before["revision"] + 1
    assert after["lease_owner"] is None and after["lease_until"] is None and after["last_error"] is None


def test_mark_failed_requires_lease_owner_and_settles_turn(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _ready_results(monkeypatch)
    _claim(conn, uid, view["id"], owner="worker-a", revision=view["revision"])
    before = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))

    assert continuations.mark_continuation_failed(conn, view["id"], "stale", "worker-b") == 0
    assert _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],)) == before
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],))["state"] == "open"
    assert continuations.mark_continuation_failed(conn, view["id"], "resume failed", "worker-a") == 1

    after = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert after["state"] == "failed" and after["last_error"] == "resume failed"
    assert after["lease_owner"] is None and after["lease_until"] is None
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],))["state"] == "settled"


def test_release_requires_lease_owner(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _ready_results(monkeypatch)
    _claim(conn, uid, view["id"], owner="worker-a", revision=view["revision"])
    before = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))

    assert continuations.release_continuation(conn, view["id"], "worker-b") == 0
    assert _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],)) == before
    assert continuations.release_continuation(conn, view["id"], "worker-a") == 1

    after = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert after["state"] == "waiting" and after["revision"] == before["revision"] + 1
    assert after["attempt_count"] == 1 and after["lease_owner"] is None and after["lease_until"] is None
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],)) is None


def test_renew_requires_current_lease_owner(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _ready_results(monkeypatch)
    _claim(conn, uid, view["id"], owner="worker-a", revision=view["revision"])
    before = _row(conn, "SELECT lease_until,updated_at FROM assistant_continuations WHERE id=?", (view["id"],))

    assert continuations.renew_continuation(conn, view["id"], "worker-b", 600) is False
    assert _row(conn, "SELECT lease_until,updated_at FROM assistant_continuations WHERE id=?", (view["id"],)) == before
    assert continuations.renew_continuation(conn, view["id"], "worker-a", 600) is True
    renewed = _row(conn, "SELECT lease_owner,lease_until FROM assistant_continuations WHERE id=?", (view["id"],))
    assert renewed["lease_owner"] == "worker-a" and renewed["lease_until"] > before["lease_until"]

    conn.execute("UPDATE assistant_continuations SET lease_owner='worker-b' WHERE id=?", (view["id"],))
    conn.commit()
    assert continuations.renew_continuation(conn, view["id"], "worker-a", 600) is False


@pytest.mark.asyncio
async def test_process_one_waiting_results_does_not_claim_or_resume(conn, monkeypatch, tmp_path):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _park(conn, uid, sid)
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: ([], "waiting"))
    claim = Mock(side_effect=AssertionError("waiting results must not claim"))
    resume = Mock(side_effect=AssertionError("waiting results must not resume"))
    monkeypatch.setattr(continuations, "claim_continuation", claim)
    monkeypatch.setattr(worker.assistant_chat, "run_resume", resume)

    assert await worker.process_one(conn, str(tmp_path), _pending(uid, sid, view["id"]), "worker-a") is False

    claim.assert_not_called()
    resume.assert_not_called()
    row = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert row["state"] == "waiting" and row["attempt_count"] == 0 and row["lease_owner"] is None
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],)) is None


@pytest.mark.asyncio
async def test_waiting_after_claim_releases_lease_and_removes_empty_turn(conn, monkeypatch, tmp_path):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    _park(conn, uid, sid)
    _ready_results(monkeypatch)
    results = [{"id": "external-call-1", "name": "canvas.generation.submit",
                "state": "success", "output": "{}"}]
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: (results, None))
    monkeypatch.setattr(continuations, "verify_continuation",
                        Mock(side_effect=continuations._continuation_error("waiting")))
    resume = Mock(side_effect=AssertionError("waiting continuation must not resume"))
    monkeypatch.setattr(worker.assistant_chat, "run_resume", resume)

    assert await worker.process_one(conn, str(tmp_path), _pending(uid, sid, view["id"]), "worker-a") is False

    resume.assert_not_called()
    row = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert row["state"] == "waiting" and row["attempt_count"] == 1
    assert row["lease_owner"] is None and row["lease_until"] is None and row["last_error"] is None
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (view["id"],)) is None
    _view, claimed = _claim(conn, uid, view["id"], revision=row["revision"])
    assert claimed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stream_tail", "expected_state", "expected_error"),
    [
        ([{"type": "turn_end", "status": "done", "reply": "ok"}], "done", None),
        ([{"type": "turn_end", "status": "error", "error": "upstream failed"}], "failed", "upstream failed"),
        ([{"type": "turn_end", "status": "cancelled", "cancelled": True}], "cancelled", "cancelled"),
        ([], "failed", "turn_end_missing"),
    ],
    ids=["done", "error", "cancelled", "missing-turn-end"],
)
async def test_process_one_ready_consumes_ndjson_and_records_terminal_state(
        conn, monkeypatch, tmp_path, stream_tail, expected_state, expected_error):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    parked = _park(conn, uid, sid)
    _ready_results(monkeypatch)
    results = [{"id": "external-call-1", "name": "canvas.generation.submit",
                "state": "success", "output": json.dumps({"status": "succeeded"})}]
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: (results, None))
    observed_states = []
    snapshots = []
    calls = []
    finished = []

    async def fake_resume(*args, **kwargs):
        calls.append((args, kwargs))
        observed_states.append(_row(conn, "SELECT state FROM assistant_continuations WHERE id=?", (view["id"],))["state"])
        snapshots.append(continuations.load_claim_snapshot(conn, uid, view["id"], "worker-a"))
        payloads = [{"type": "session", "sessionId": sid}, {"type": "text_delta", "text": "working"}]
        payloads.extend(stream_tail)
        payloads.append({"type": "usage", "inputTokens": 1})
        for payload in payloads:
            yield json.dumps(payload, separators=(",", ":"))
        finished.append(True)

    monkeypatch.setattr(worker.assistant_chat, "run_resume", fake_resume)

    assert await worker.process_one(conn, str(tmp_path), _pending(uid, sid, view["id"]), "worker-a") is True

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] is conn and args[1] == str(tmp_path)
    assert args[2:6] == (uid, "c1", view["id"], sid)
    assert args[6] == results
    assert kwargs == {"request_id": view["requestId"], "expected_resume": {
        "replyId": "reply-1", "parkedToolCalls": [parked], "results": results}}
    assert observed_states == ["running"]
    assert finished == [True]  # turn_end 后的 NDJSON 也必须消费完。
    assert snapshots == [{"replyId": "reply-1", "parkedToolCalls": [parked], "results": results}]
    row = _row(conn, "SELECT * FROM assistant_continuations WHERE id=?", (view["id"],))
    assert row["state"] == expected_state and row["last_error"] == expected_error
    assert row["attempt_count"] == 1 and row["lease_owner"] is None and row["lease_until"] is None
    assert conn.execute("SELECT COUNT(*) FROM assistant_turns WHERE turn_id=?", (view["id"],)).fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["normal", "drive-error", "projection-error"],
                         ids=["normal", "drive-error", "projection-error"])
async def test_run_resume_saves_advanced_state_once(conn, monkeypatch, tmp_path, failure_mode):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    parked = _park(conn, uid, sid)
    results = [{"id": "external-call-1", "name": "canvas.generation.submit",
                "state": "success", "output": json.dumps({"status": "succeeded"})}]
    monkeypatch.setattr(continuations, "_continuation_results",
                        lambda _conn, _row: (["task-ready"], ["n1"], None))
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: (results, None))
    continuations.claim_continuation(
        conn, uid, view["id"], expected_revision=view["revision"], lease_owner="worker-a",
        barrier_ids=[view["id"]], reply_id="reply-1", parked_calls=[parked],
        resume_results=results,
    )
    snapshot = continuations.load_claim_snapshot(conn, uid, view["id"])

    engine = Mock(reply_id="reply-2")
    engine.dump_state.return_value = {"engine": "advanced"}
    new_parked = [{"id": "external-call-2", "name": "canvas.generation.submit",
                   "input": json.dumps({"proposalId": "prop-next", "canvasId": "c1", "nodeIds": ["n2"]})}]
    engine.parked_tool_calls.return_value = new_parked if failure_mode == "projection-error" else []

    async def start_drive(*_args, **_kwargs):
        return None, None

    async def pump(*_args, **_kwargs):
        if failure_mode == "drive-error":
            raise RuntimeError("drive failed")
        if failure_mode == "projection-error":
            yield chat.EngineEvent("require_external", {"reply_id": "reply-2", "tool_calls": new_parked})
        if False:
            yield None

    chat = worker.assistant_chat
    if failure_mode == "projection-error":
        monkeypatch.setattr(chat._Projector, "project", Mock(side_effect=RuntimeError("projection failed")))
    monkeypatch.setattr(chat, "build_ops_registry", lambda _data_dir: object())
    monkeypatch.setattr(chat, "resolve_assistant_provider", lambda _data_dir: ({"model": "mock"}, ""))
    monkeypatch.setattr(chat, "build_model", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(chat, "scope_for_turn", lambda *_args: {})
    monkeypatch.setattr(chat, "build_ops_tools", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(chat, "AgentScopeEngine", Mock(return_value=engine))
    monkeypatch.setattr(chat, "_start_drive", start_drive)
    monkeypatch.setattr(chat, "_pump", pump)
    monkeypatch.setattr(chat.turn_budget, "open_budgets",
                        lambda *_args: (Mock(max_tool_steps=10), Mock()))
    save_state = Mock(wraps=assistant_agent_state.save_state)
    monkeypatch.setattr(chat.assistant_agent_state, "save_state", save_state)

    events = [json.loads(line) async for line in chat.run_resume(
        conn, str(tmp_path), uid, "c1", view["id"], sid, results,
        request_id=view["requestId"], expected_resume=snapshot,
    )]

    save_state.assert_called_once()
    expected_parked = new_parked if failure_mode == "projection-error" else None
    assert save_state.call_args.kwargs == {"reply_id": "reply-2", "parked_tool_calls": expected_parked}
    state, reply_id, parked_calls = assistant_agent_state.load_resume(conn, sid)
    assert state == {"engine": "advanced"} and reply_id == "reply-2"
    assert parked_calls == (new_parked if expected_parked else [])
    end = events[-1]
    assert end["status"] == ("done" if failure_mode == "normal" else "unanswered")
    assert end["continuationId"] == view["id"]


def test_claim_waits_for_other_open_turn_in_same_session(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", "bbccdd1122334455", {"permission_mode": "canvas"}, reader, sid)
    _ready_results(monkeypatch)

    with pytest.raises(Exception) as error:
        _claim(conn, uid, view["id"], revision=view["revision"])
    assert getattr(error.value, "reason", "") == "continuation_session_busy"
    assert _row(conn, "SELECT state FROM assistant_continuations WHERE id=?", (view["id"],))["state"] == "waiting"

    assistant_turns.finalize(conn, "bbccdd1122334455")
    _view, claimed = _claim(conn, uid, view["id"], revision=view["revision"])
    assert claimed


def test_begin_rejects_second_open_turn_in_same_session(conn):
    uid, sid = _setup(conn)
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", "bbccdd1122334455", {"permission_mode": "canvas"}, reader, sid)

    with pytest.raises(assistant_turns.TurnError) as error:
        assistant_turns.begin(conn, uid, "c1", "ccddee1122334455", {"permission_mode": "canvas"}, reader, sid)
    assert error.value.reason == "session_busy"


@pytest.mark.asyncio
async def test_worker_cursor_scans_past_first_page_and_checks_expired_leases(conn, monkeypatch, tmp_path):
    uid, sid = _setup(conn)
    views = [_arm(conn, uid, sid, "gp-%02d" % index) for index in range(17)]
    ordered = sorted(views, key=lambda view: view["id"])
    visited = []
    expired_checks = []

    async def process_one(_conn, _data_dir, pending, _owner, lease_seconds=120):
        visited.append(pending["id"])
        return False

    def fail_expired(_conn):
        expired_checks.append(True)
        return 0

    monkeypatch.setattr(worker, "process_one", process_one)
    monkeypatch.setattr(continuations, "fail_expired_continuations", fail_expired)

    await worker.run_worker_loop(conn, str(tmp_path), owner="worker-a", max_iterations=2)

    assert visited == [ordered[0]["id"], ordered[-1]["id"]]
    assert expired_checks == [True, True]


def test_list_continuations_returns_recent_terminal_state_with_safe_error(conn):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    continuations.mark_continuation_failed(conn, view["id"], "private provider payload")

    rows = continuations.list_continuations(conn, uid, "c1", sid)

    assert len(rows) == 1
    assert rows[0]["state"] == "failed"
    assert rows[0]["error"] == "自动继续失败，请查看历史后手动继续。"
    assert "private provider" not in json.dumps(rows[0], ensure_ascii=False)


def test_claim_rejects_continuation_from_stale_parked_reply(conn, monkeypatch):
    uid, sid = _setup(conn)
    selected = _arm(conn, uid, sid, "gp-a")
    current = _arm(conn, uid, sid, "gp-b")
    parked = _park(conn, uid, sid, "gp-b")
    results = [{"id": parked["id"], "name": parked["name"], "state": "success", "output": "{}"}]
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: (results, None))

    with pytest.raises(Exception) as error:
        continuations.claim_continuation(
            conn, uid, selected["id"], expected_revision=selected["revision"], lease_owner="worker-a",
            barrier_ids=[current["id"]], reply_id="reply-1", parked_calls=[parked], resume_results=results)

    assert getattr(error.value, "reason", "") == "continuation_continuation_state_mismatch"
    assert _row(conn, "SELECT state FROM assistant_continuations WHERE id=?", (selected["id"],))["state"] == "waiting"
    assert _row(conn, "SELECT state FROM assistant_continuations WHERE id=?", (current["id"],))["state"] == "waiting"
    assert _row(conn, "SELECT state FROM assistant_turns WHERE turn_id=?", (selected["id"],)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", [False, True])
async def test_interrupt_rejects_snapshot_from_newer_reply(conn, monkeypatch, tmp_path, claimed):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid, "gp-a")
    parked = _park(conn, uid, sid, "gp-a")
    results = [{"id": parked["id"], "name": parked["name"], "state": "success", "output": "{}"}]
    monkeypatch.setattr(continuations, "build_resume_results", lambda *args: (results, None))
    _ready_results(monkeypatch)
    if claimed:
        continuations.claim_continuation(
            conn, uid, view["id"], expected_revision=view["revision"], lease_owner="worker-a",
            barrier_ids=[view["id"]], reply_id="reply-1", parked_calls=[parked], resume_results=results)
    newer = _park(conn, uid, sid, "gp-b")
    engine = Mock(side_effect=AssertionError("stale cancellation must not build an engine"))
    monkeypatch.setattr(worker.assistant_chat, "AgentScopeEngine", engine)

    interrupted = await worker.interrupt_parked(
        conn, str(tmp_path), uid, "c1", sid, view["requestId"])

    assert interrupted is False
    engine.assert_not_called()
    _state, reply_id, parked_now = assistant_agent_state.load_resume(conn, sid)
    assert reply_id == "reply-1" and parked_now == [newer]


@pytest.mark.asyncio
async def test_heartbeat_renew_exception_cancels_exact_drive_task(conn, monkeypatch):
    uid, sid = _setup(conn)
    view = _arm(conn, uid, sid)
    task = Mock()
    task.done.return_value = False
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(worker.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(continuations, "renew_continuation", Mock(side_effect=RuntimeError("db unavailable")))
    monkeypatch.setattr(worker.engine_registry, "task_for", Mock(return_value=task))

    await worker._heartbeat(conn, view["id"], "worker-a", 120, view["id"])

    task.cancel.assert_called_once_with()
