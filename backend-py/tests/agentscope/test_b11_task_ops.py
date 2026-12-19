"""B11 task.get 读 op 比对（任务状态/产物投影/不存在/taskId 必填）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.task import admission as task_admission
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


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def _get(conn, uid, task_id):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="task.get", params=json.dumps({"taskId": task_id}).encode(),
                  caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_task_get_queued(conn):
    uid = _uid(conn)
    summary = task_admission.admit(conn, uid, {"type": "canvas_image", "prompt": "猫",
                                               "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": "op-get-001"}}})
    res = _get(conn, uid, summary["id"])
    assert res.result["taskId"] == summary["id"] and res.result["status"] == "queued"
    assert res.result["progress"] == 5 and res.result["type"] == "canvas_image"
    assert "createdAt" in res.result and "resultState" in res.result


def test_task_get_succeeded_outputs(conn):
    uid = _uid(conn)
    summary = task_admission.admit(conn, uid, {"type": "canvas_image", "prompt": "猫",
                                               "input": {"config": {"baseUrl": "https://example.com/v1", "model": "m"}, "metadata": {"clientOperationId": "op-get-002"}}})
    conn.execute("UPDATE tasks SET status = 'succeeded', result_json = ? WHERE id = ?",
                 (json.dumps({"mode": "image", "images": [{"dataUrl": "https://x/cat.png"}]}), summary["id"]))
    res = _get(conn, uid, summary["id"])
    assert res.result["status"] == "succeeded" and isinstance(res.result["outputs"], list)
    assert isinstance(res.result["resultState"], str)


def test_task_get_not_found(conn):
    with pytest.raises(OperationError) as ei:
        _get(conn, _uid(conn), "ghost")
    assert ei.value.reason == "task_not_found"


def test_task_get_requires_task_id(conn):
    reg = build_ops_registry()
    req = Request(user_id=_uid(conn), op="task.get", params=b"{}", caller=manual_caller())
    with pytest.raises(OperationError) as ei:
        reg.execute(req, conn, lambda c: CanvasDomain(c))
    assert ei.value.reason == "invalid_params"