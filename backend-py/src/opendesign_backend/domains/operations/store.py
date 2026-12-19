"""operations 幂等存储。

业务写入与操作记录同事务提交，避免「记录写了但业务没写」的假幂等。turn_guard 由
assistant_turns 域注入（B2）；out-of-tx 操作（task.cancel/undo/skill.script.run）自管事务
+ 回执租约（进程退出超租约后允许同 opId 重新执行，围栏删除防误删接管回执）。
"""
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from ..operations import OperationError, encode_struct, payload_hash
from .errors import conflict, precondition_failed
from ..projects import _tx
from ...runtime.dbutil import _db_now

_OUT_OF_TX = {"task.cancel", "canvas.external.write.undo", "skill.script.run"}


def canonical_json(payload) -> bytes:
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    trimmed = payload.strip()
    if not trimmed:
        return b"{}"
    try:
        value, idx = json.JSONDecoder().raw_decode(trimmed.decode("utf-8"))
    except ValueError:
        return payload
    if trimmed[idx:].strip():
        return payload
    return encode_struct(value).encode("utf-8")


def payload_hash_accepted(stored, req) -> bool:
    if stored == req.payload_hash:
        return True
    alternate = (req.alternate_payload_hash or "").strip()
    return alternate != "" and stored == alternate


def running_receipt_lease(op) -> float:
    return 45 * 60 if op == "skill.script.run" else 2 * 60


@dataclass
class RunRequest:
    user_id: str = ""
    op_id: str = ""
    op: str = ""
    payload_hash: str = ""
    alternate_payload_hash: str = ""
    turn_id: str = ""
    canvas_id: str = ""
    caller_kind: str = ""
    client_id: str = ""
    client_label: str = ""
    turn_guard: Any = None
    after_commit_in_tx: Callable | None = None
    on_error_in_tx: Callable | None = None


def _row(conn, user_id, op_id):
    row = conn.execute("SELECT * FROM agent_op_records WHERE user_id = ? AND op_id = ? LIMIT 1",
                       (user_id, op_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM agent_op_records LIMIT 0").description]
    return dict(zip(columns, row))


def _insert(conn, req, now):
    conn.execute("INSERT INTO agent_op_records (user_id, op_id, op, payload_hash, status, "
                 "result_json, turn_id, caller_kind, client_id, client_label, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (req.user_id, req.op_id, req.op, req.payload_hash, "running", "",
                  (req.turn_id or "").strip(), (req.caller_kind or "").strip(),
                  (req.client_id or "").strip(), (req.client_label or "").strip(), now, now))


def _verify_turn(conn, req):
    if not (req.turn_id or "").strip():
        return
    if req.turn_guard is None:
        raise precondition_failed("turn_guard_unavailable", "助手轮次校验不可用")
    req.turn_guard(conn, req.user_id, req.turn_id, req.canvas_id)


def _elapsed_seconds(created_at) -> float:
    if not created_at:
        return 0.0
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def run_domain(conn, req: RunRequest, fn: Callable):
    """fn(conn)->bytes 在同事务执行业务写入；返回 (result_bytes, replayed)。"""
    if not (req.op_id or "").strip():
        return fn(conn), False
    if req.op in _OUT_OF_TX:
        return _run_out_of_tx(conn, req, fn)
    with _tx(conn):
        now = _db_now()
        try:
            _insert(conn, req, now)
        except sqlite3.IntegrityError:
            existing = _row(conn, req.user_id, req.op_id)
            if existing is None:
                raise OperationError("internal", "op_store_unavailable", "操作记录存储不可用")
            if existing["status"] != "succeeded":
                raise conflict("operation_in_progress", "同一操作正在执行或上次未成功，未回放结果",
                               {"opId": req.op_id, "status": existing["status"]})
            if not payload_hash_accepted(existing["payload_hash"], req) or existing["op"] != req.op:
                raise conflict("operation_id_reused_with_different_payload",
                               "同一操作 ID 已用于不同的请求内容；请换用新的操作 ID",
                               {"opId": req.op_id, "existingOp": existing["op"]})
            return (existing["result_json"] or "").encode("utf-8"), True
        _verify_turn(conn, req)
        try:
            out = fn(conn)
        except Exception as err:
            if req.on_error_in_tx is not None:
                raise req.on_error_in_tx(conn, err)
            raise
        conn.execute("UPDATE agent_op_records SET status = 'succeeded', result_json = ?, turn_id = ? "
                     "WHERE user_id = ? AND op_id = ?",
                     (out.decode("utf-8") if isinstance(out, bytes) else out,
                      (req.turn_id or "").strip(), req.user_id, req.op_id))
        if req.after_commit_in_tx is not None:
            req.after_commit_in_tx(conn)
        return out, False


def _run_out_of_tx(conn, req: RunRequest, fn: Callable):
    now = _db_now()
    with _tx(conn):
        try:
            _insert(conn, req, now)
        except sqlite3.IntegrityError:
            existing = _row(conn, req.user_id, req.op_id)
            if existing is None:
                raise OperationError("internal", "op_store_unavailable", "操作记录存储不可用")
            if not payload_hash_accepted(existing["payload_hash"], req) or existing["op"] != req.op:
                raise conflict("operation_id_reused_with_different_payload",
                               "同一操作 ID 已用于不同的请求内容；请换用新的操作 ID",
                               {"opId": req.op_id, "existingOp": existing["op"]})
            if existing["status"] != "succeeded":
                if existing["status"] == "running" and _elapsed_seconds(existing["created_at"]) >= running_receipt_lease(req.op):
                    deleted = conn.execute("DELETE FROM agent_op_records WHERE user_id = ? AND op_id = ? "
                                           "AND status = 'running' AND created_at = ?",
                                           (req.user_id, req.op_id, existing["created_at"]))
                    if deleted.rowcount != 1:
                        raise conflict("operation_in_progress", "同一操作正在被其他执行接管，请稍后重试",
                                       {"opId": req.op_id})
                    _insert(conn, req, now)
                    _verify_turn(conn, req)
                else:
                    raise conflict("operation_in_progress", "同一操作正在执行或上次未成功，未回放结果",
                                   {"opId": req.op_id, "status": existing["status"]})
            else:
                return (existing["result_json"] or "").encode("utf-8"), True
        else:
            _verify_turn(conn, req)
    out = fn(conn)
    with _tx(conn):
        conn.execute("UPDATE agent_op_records SET status = 'succeeded', result_json = ?, turn_id = ? "
                     "WHERE user_id = ? AND op_id = ? AND created_at = ?",
                     (out.decode("utf-8") if isinstance(out, bytes) else out,
                      (req.turn_id or "").strip(), req.user_id, req.op_id, now))
        if req.after_commit_in_tx is not None:
            req.after_commit_in_tx(conn)
    return out, False