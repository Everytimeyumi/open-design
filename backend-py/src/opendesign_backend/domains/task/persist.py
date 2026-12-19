"""task 准入持久化：活跃限额、存储配额与 scope 有效性
三个闸门都在同一事务内完成。

事务前存储配额 → BEGIN IMMEDIATE：client-op 重放 → 逻辑模型活跃（显式绑定为空则跳过）→
scope 复查 → 参考素材 ready/owned → 活跃任务复计 → INSERT（唯一竞争→重放）。
重放返回原任务行（交 admit_existing rehash）；闸门失败抛最终 AppError（持久化错误按原因映射为对外文案）。
"""
import sqlite3

from ...kernel.errors import AppError
from .. import library
from ...runtime.dbutil import _tx

TASK_SCOPE_ARCHIVED = "项目已归档，无法创建生成任务"
TASK_SCOPE_UNAVAILABLE = "当前画布或项目不可用，无法创建生成任务"
RESOURCE_NOT_READY = "参考素材还没准备好，请确认文件已上传完成后再试"
TASK_INPUT_INVALID = "任务输入无法解析，请重新提交"
LOCAL_STORAGE_FAILED = "本地任务保存失败，尚未提交生成。请重启 OpenDesign 后重试；若仍失败，请更新应用并联系支持"

# self-use 限额。
ACTIVE_TASK_LIMIT = 999
_TASK_COUNT_LIMIT = 999_999_999
_TASK_DATA_GB = 999

_INSERT_COLUMNS = ("id", "user_id", "project_id", "client_operation_id", "client_operation_hash",
                   "type", "status", "stage", "progress", "prompt", "operation", "provider", "model",
                   "input_json", "trace_id", "request_id", "attempts", "created_at", "updated_at")


class ClientOperationReplay(Exception):
    def __init__(self, task):
        self.task = task


def active_task_count(conn, user_id):
    return conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ? AND status IN ('queued','running')",
                        (user_id,)).fetchone()[0]


def active_limit_message(limit):
    return f"同时排队或运行的任务最多 {limit} 个，请等待已有任务完成"


def _task_by_client_op(conn, user_id, op_id):
    row = conn.execute("SELECT * FROM tasks WHERE user_id = ? AND client_operation_id = ? LIMIT 1",
                       (user_id, op_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


def _require_owned_active_project(conn, user_id, project_id):
    row = conn.execute("SELECT status FROM projects WHERE user_id = ? AND id = ? LIMIT 1",
                       (user_id, project_id)).fetchone()
    if row is None:
        raise AppError(400, TASK_SCOPE_UNAVAILABLE)
    if row[0] == "archived":
        raise AppError(400, TASK_SCOPE_ARCHIVED)


def require_task_scope_active(conn, user_id, scope_id):
    scope_id = (scope_id or "").strip()
    if not scope_id:
        return
    if not (user_id or "").strip():
        raise AppError(400, TASK_SCOPE_UNAVAILABLE)
    canvas = conn.execute("SELECT project_id FROM canvas_projects WHERE user_id = ? AND id = ? LIMIT 1",
                          (user_id, scope_id)).fetchone()
    if canvas is not None:
        linked = (canvas[0] or "").strip()
        if not linked:
            return
        _require_owned_active_project(conn, user_id, linked)
        return
    _require_owned_active_project(conn, user_id, scope_id)


def _task_input_resource_ids(input_json):
    raw = (input_json or "").strip()
    if not raw:
        return []
    try:
        ids = library.collect_owned_references(raw)
    except Exception:
        rid = library.resource_id(raw)
        if rid:
            return [rid]
        raise AppError(400, TASK_INPUT_INVALID)
    return sorted(ids)


def _require_ready_owned_resources(conn, user_id, ids):
    unique = sorted(set(ids))
    if not unique:
        return
    marks = ",".join("?" for _ in unique)
    rows = conn.execute(
        f"SELECT id FROM resources WHERE user_id = ? AND id IN ({marks}) AND status = 'ready'",
        [user_id, *unique]).fetchall()
    if len(rows) != len(unique):
        raise AppError(400, RESOURCE_NOT_READY)


def _check_storage_quota(conn, user_id, task):
    count = conn.execute("SELECT COUNT(*) FROM tasks WHERE user_id = ?", (user_id,)).fetchone()[0]
    if count >= _TASK_COUNT_LIMIT:
        raise AppError(403, f"账号任务历史已达到 {_TASK_COUNT_LIMIT} 条上限，请联系管理员归档",
                       code=40301, reason="quota_exceeded")
    task_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(prompt) + LENGTH(input_json) + LENGTH(error)), 0) FROM tasks WHERE user_id = ?",
        (user_id,)).fetchone()[0]
    incoming = (len((task.get("prompt") or "").encode("utf-8"))
                + len((task.get("input_json") or "").encode("utf-8"))
                + len((task.get("error") or "").encode("utf-8")))
    if task_bytes + incoming > _TASK_DATA_GB * 1024 ** 3:
        raise AppError(403, f"账号任务历史数据已达到 {_TASK_DATA_GB}GB 上限，请联系管理员归档",
                       code=40301, reason="quota_exceeded")


def _insert(conn, task):
    columns = ",".join(_INSERT_COLUMNS)
    marks = ",".join("?" for _ in _INSERT_COLUMNS)
    conn.execute(f"INSERT INTO tasks ({columns}) VALUES ({marks})",
                 [task.get(col) for col in _INSERT_COLUMNS])


def create_admitted(conn, user_id, task, limit):
    """成功返回 None；client-op 重放返回原任务行；闸门失败抛 AppError。"""
    _check_storage_quota(conn, user_id, task)
    try:
        with _tx(conn):
            op_id = (task.get("client_operation_id") or "").strip()
            if op_id:
                existing = _task_by_client_op(conn, user_id, op_id)
                if existing is not None:
                    raise ClientOperationReplay(existing)
            # requireActiveLogicalModelForTask：显式渠道绑定为空（无 logical_model_revision_id）→ 跳过。
            require_task_scope_active(conn, user_id, task.get("project_id") or "")
            ids = _task_input_resource_ids(task.get("input_json") or "")
            _require_ready_owned_resources(conn, user_id, ids)
            if active_task_count(conn, user_id) >= limit:
                raise AppError(400, active_limit_message(limit))
            try:
                _insert(conn, task)
            except sqlite3.IntegrityError:
                if op_id:
                    existing = _task_by_client_op(conn, user_id, op_id)
                    if existing is not None:
                        raise ClientOperationReplay(existing)
                raise AppError(500, LOCAL_STORAGE_FAILED, reason="local_storage_failed")
    except ClientOperationReplay as replay:
        return replay.task
    return None