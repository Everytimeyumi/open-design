"""operations 幂等存储核心（agent_op_records 同事务去重 + 回执回放）。

PayloadHash 的字节必须稳定：sha256(op + \\x00 + payload)，payload 按
字段声明顺序输出（字典键排序、HTML 转义、数值统一格式化）。
"""
import hashlib
import sqlite3

from ...kernel.json_wire import encode_number, encode_string
from ..projects import _tx
from ...runtime.dbutil import _db_now


class OperationError(Exception):
    def __init__(self, code, reason, message, details=None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.message = message
        self.details = details or {}

    def http_status(self):
        return {"invalid_argument": 400, "not_found": 404, "conflict": 409,
                "precondition_failed": 412, "read_only": 403, "unsupported": 403,
                "permission_denied": 403}.get(self.code, 500)


class Struct:
    """字段按声明顺序输出（区别于字典按键排序）。"""

    def __init__(self, pairs):
        self.pairs = pairs


def encode_struct(value):
    if isinstance(value, Struct):
        return "{" + ",".join(encode_string(k) + ":" + encode_struct(v) for k, v in value.pairs) + "}"
    if isinstance(value, dict):
        return "{" + ",".join(encode_string(k) + ":" + encode_struct(value[k])
                              for k in sorted(value.keys())) + "}"
    if isinstance(value, list):
        return "[" + ",".join(encode_struct(item) for item in value) + "]"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return encode_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return encode_number(value)
    raise ValueError("json: unsupported value")


def payload_hash(op, payload_bytes):
    if isinstance(payload_bytes, str):
        payload_bytes = payload_bytes.encode("utf-8")
    return hashlib.sha256(op.encode("utf-8") + b"\x00" + payload_bytes).hexdigest()


def run(conn, user_id, op_id, op, hash_value, fn):
    """fn(conn) 在同事务内执行业务写入并返回回执 bytes；返回 (result, replayed)。"""
    if not (op_id or "").strip():
        return fn(conn), False
    outcome = {}
    with _tx(conn):
        now = _db_now()
        try:
            conn.execute("INSERT INTO agent_op_records (user_id, op_id, op, payload_hash, status, "
                         "result_json, turn_id, caller_kind, client_id, client_label, created_at, "
                         "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (user_id, op_id, op, hash_value, "running", "", "", "", "", "", now, now))
        except sqlite3.IntegrityError:
            row = conn.execute("SELECT * FROM agent_op_records WHERE user_id = ? AND op_id = ? LIMIT 1",
                               (user_id, op_id)).fetchone()
            columns = [d[0] for d in conn.execute(
                "SELECT * FROM agent_op_records LIMIT 0").description]
            existing = dict(zip(columns, row))
            if existing["status"] != "succeeded":
                raise OperationError("conflict", "operation_in_progress",
                                     "同一操作正在执行或上次未成功，未回放结果",
                                     {"opId": op_id, "status": existing["status"]})
            if existing["payload_hash"] != hash_value or existing["op"] != op:
                raise OperationError("conflict", "operation_id_reused_with_different_payload",
                                     "同一操作 ID 已用于不同的请求内容；请换用新的操作 ID",
                                     {"opId": op_id, "existingOp": existing["op"]})
            outcome["result"] = existing["result_json"]
            outcome["replayed"] = True
            return outcome["result"], True
        result = fn(conn)
        conn.execute("UPDATE agent_op_records SET status = 'succeeded', result_json = ?, turn_id = '' "
                     "WHERE user_id = ? AND op_id = ?", (result, user_id, op_id))
        outcome["result"] = result
        outcome["replayed"] = False
    return outcome["result"], False