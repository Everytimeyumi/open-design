"""task 读 ops。agent 查询任务状态/产物。

task.get：读任务行→canonical_outputs/result_state 投影→{taskId,type,status,progress,
outputs,resultState,createdAt,updatedAt}。delivery 完整进度随 B7 交付层。
"""
from ...kernel.timestamps import format_ts, parse_ts
from ..task import reads as task_reads
from ..canvas.ops_read import _decode
from ..operations.errors import invalid_arg, not_found
from ..operations.registry import Op


def _task_row(conn, user_id, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                       (task_id, user_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


def op_task_get(ctx, params):
    args = _decode(params)
    task_id = (args.get("taskId") or "").strip()
    if not task_id:
        raise invalid_arg("invalid_params", "taskId 必填")
    task = _task_row(ctx.domain.conn, ctx.user_id, task_id)
    if task is None:
        raise not_found("task_not_found", "任务不存在")
    outputs = task_reads.canonical_outputs(task["result_json"] or "", task["type"])
    result_state = task_reads.result_state(task["status"], outputs, False)
    return {"taskId": task["id"], "type": task["type"], "status": task["status"],
            "progress": task["progress"] or 0, "outputs": outputs, "resultState": result_state,
            "createdAt": format_ts(parse_ts(task["created_at"])),
            "updatedAt": format_ts(parse_ts(task["updated_at"]))}


def register_task_ops(registry):
    import json
    schema = json.dumps({"type": "object", "properties": {"taskId": {"type": "string"}},
                         "required": ["taskId"]}).encode()
    registry.register(Op(id="task.get", summary="查询任务状态与产物", read_only=True,
                         scope="workspace_read", assistant_canvas=True, params=schema,
                         handler=op_task_get))