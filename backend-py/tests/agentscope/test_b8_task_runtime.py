"""B8 task 运行时租约比对（ClaimNextTask/RenewTaskLease/release：领取/续租/过期重领/丢租约）。"""
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.task import admission as task_admission, runtime as task_runtime
from opendesign_backend.domains import workspace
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


def _admit(conn, uid, op="op-lease-001"):
    return task_admission.admit(conn, uid, {"type": "canvas_image", "prompt": "猫",
                                            "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": op}}})


def test_claim_queued_task(conn):
    uid = _uid(conn)
    summary = _admit(conn, uid)
    task = task_runtime.claim_next_task(conn, "worker-1")
    assert task["id"] == summary["id"] and task["status"] == "running"
    assert task["lease_owner"] == "worker-1" and task["progress"] == 15 and task["attempts"] == 1
    assert task["lease_expires_at"]


def test_claim_no_task(conn):
    assert task_runtime.claim_next_task(conn, "worker-1") is None


def test_claim_running_lease_not_expired_skipped(conn):
    uid = _uid(conn)
    _admit(conn, uid)
    task_runtime.claim_next_task(conn, "worker-1")
    assert task_runtime.claim_next_task(conn, "worker-2") is None


def test_renew_lease(conn):
    uid = _uid(conn)
    summary = _admit(conn, uid)
    task_runtime.claim_next_task(conn, "worker-1")
    task_runtime.renew_task_lease(conn, summary["id"], "worker-1")


def test_renew_wrong_owner_fails(conn):
    uid = _uid(conn)
    summary = _admit(conn, uid)
    task_runtime.claim_next_task(conn, "worker-1")
    with pytest.raises(OperationError) as ei:
        task_runtime.renew_task_lease(conn, summary["id"], "worker-2")
    assert ei.value.reason == "lease_lost"


def test_expired_lease_reclaim(conn):
    uid = _uid(conn)
    summary = _admit(conn, uid)
    task_runtime.claim_next_task(conn, "worker-1")
    conn.execute("UPDATE tasks SET lease_expires_at = '2000-01-01 00:00:00.000000+00:00' WHERE id = ?",
                 (summary["id"],))
    task = task_runtime.claim_next_task(conn, "worker-2")
    assert task["id"] == summary["id"] and task["lease_owner"] == "worker-2" and task["attempts"] == 2


def test_release_lease(conn):
    uid = _uid(conn)
    summary = _admit(conn, uid)
    task_runtime.claim_next_task(conn, "worker-1")
    task_runtime.release_task_lease(conn, summary["id"], "worker-1")
    row = conn.execute("SELECT lease_owner, lease_expires_at FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "" and row[1] is None