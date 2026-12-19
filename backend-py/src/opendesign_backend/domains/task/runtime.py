"""task 运行时租约。

claim_next_task：领取 queued 或租约过期 running 任务（next_poll_at<=now，created_at
asc）→围栏 UPDATE status=running/progress15/attempts+1/lease_owner/lease_expires_at。
renew_task_lease：续租（lease_owner 匹配+未过期，rowcount==1 否则租约失效）。
release_task_lease：丢租约停写。并发循环/恢复随 B8 worker 层。
"""
from datetime import datetime, timedelta

from ..operations.errors import OperationError
from ..projects import _tx


def _fmt(dt):
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"


def _task_row(conn, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id = ? LIMIT 1", (task_id,)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


_CLAIM_WHERE = ("(status = 'queued' OR (status = 'running' AND (lease_expires_at IS NULL "
                "OR lease_expires_at <= ?))) AND (next_poll_at IS NULL OR next_poll_at <= ?)")


def claim_next_task(conn, owner, lease_seconds=45):
    now_dt = datetime.now().astimezone()
    now = _fmt(now_dt)
    lease_expires = _fmt(now_dt + timedelta(seconds=lease_seconds))
    with _tx(conn):
        row = conn.execute(f"SELECT id FROM tasks WHERE {_CLAIM_WHERE} "
                           "ORDER BY created_at ASC LIMIT 1", (now, now)).fetchone()
        if row is None:
            return None
        task_id = row[0]
        updated = conn.execute(
            f"UPDATE tasks SET status = 'running', stage = '后端接管任务', progress = 15, "
            f"attempts = attempts + 1, started_at = COALESCE(started_at, ?), lease_owner = ?, "
            f"lease_expires_at = ?, next_poll_at = NULL, updated_at = ? WHERE id = ? AND {_CLAIM_WHERE}",
            (now, owner, lease_expires, now, task_id, now, now))
        if updated.rowcount == 0:
            return None
        return _task_row(conn, task_id)


def renew_task_lease(conn, task_id, owner, lease_seconds=45):
    now_dt = datetime.now().astimezone()
    now = _fmt(now_dt)
    lease_expires = _fmt(now_dt + timedelta(seconds=lease_seconds))
    with _tx(conn):
        updated = conn.execute(
            "UPDATE tasks SET lease_expires_at = ?, updated_at = ? WHERE id = ? AND status = 'running' "
            "AND lease_owner = ? AND lease_expires_at > ?", (lease_expires, now, task_id, owner, now))
        if updated.rowcount != 1:
            raise OperationError("conflict", "lease_lost", "任务租约已失效")


def release_task_lease(conn, task_id, owner):
    with _tx(conn):
        conn.execute("UPDATE tasks SET lease_owner = '', lease_expires_at = NULL, updated_at = ? "
                     "WHERE id = ? AND status = 'running' AND lease_owner = ?",
                     (_fmt(datetime.now().astimezone()), task_id, owner))