"""杂项读/控制 ops：agent.guide、canvas.generation.orders、canvas.external.write.list、task.cancel。

task.wait（轮询状态机）在 task/wait_ops.py 实现，不在本模块。
"""
import hashlib
import json

from ..canvas.ops_read import _decode
from ..operations.errors import conflict, invalid_arg, not_found
from ..operations.registry import Op
from ..generation import order_store as generation_order_store

from ..task import lifecycle as task_lifecycle
from ..task.ops import _task_row


def _repo_root():
    from ..plugins.catalog import _repo_root as root
    return root()


def op_agent_guide(ctx, params):
    _decode(params)
    path = _repo_root() / "backend" / "internal" / "agentguide" / "skilldata" / "SKILL.md"
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    return {"name": "opendesign-canvas", "version": digest[:12], "contentHash": digest,
            "text": content.decode("utf-8")}


def op_generation_orders(ctx, params):
    args = _decode(params)
    status = (args.get("status") or "").strip()
    if status not in ("", "pending", "approved", "submitted"):
        raise invalid_arg("invalid_status", "status 只能是 pending、approved 或 submitted")
    page = args.get("page") or 0
    page = page if page > 0 else 1
    size = args.get("pageSize") or 0
    size = size if size > 0 else 20
    size = min(size, 100)
    return generation_order_store.list_generation_orders_page(
        ctx.domain.conn, ctx.user_id, (args.get("canvasId") or "").strip(), status, page, size)


def _is_external_write(w):
    if (w.get("turnId") or "").strip() or w.get("callerKind") == "assistant":
        return False
    if w.get("op") in ("canvas.task.bind", "conversation.message.attach"):
        return False
    if w.get("callerKind") == "external":
        return True
    cid = (w.get("clientId") or "").strip()
    label = (w.get("clientLabel") or "").strip()
    return w.get("callerKind") == "manual" and (cid == "owner-token" or label == "owner-token")


_OMITEMPTY_WRITE = ("clientId", "turnId", "createdNodeIds", "updatedNodeIds", "deletedNodeIds",
                    "createdEdgeIds", "deletedEdgeIds", "timelineUpdated", "documentUpdated",
                    "modifiedNodes", "undoneRevision", "beforeDocument", "afterDocument")


def _public_write_view(w):
    # 对外写记录视图：changedNodeIds 恒存在（空值→[]），
    # 其余可省略字段为空时删除键（modifiedNodes 先转 [] 再被省略）。
    out = {k: v for k, v in w.items() if k not in ("beforeDocument", "afterDocument")}
    out["changedNodeIds"] = out.get("changedNodeIds") or []
    for key in _OMITEMPTY_WRITE:
        if key in out and not out[key]:
            del out[key]
    return out


def list_external_canvas_writes(conn, user_id, canvas_id):
    canvas_id = (canvas_id or "").strip()
    if canvas_id:
        rows = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id = ? "
                            "AND op = 'canvas.external.write' AND status IN ('write:active','write:undone') "
                            "AND payload_hash = ? ORDER BY created_at DESC LIMIT 50",
                            (user_id, canvas_id)).fetchall()
    else:
        rows = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id = ? "
                            "AND op = 'canvas.external.write' AND status IN ('write:active','write:undone') "
                            "ORDER BY created_at DESC LIMIT 50", (user_id,)).fetchall()
    writes = []
    for row in rows:
        try:
            item = json.loads(row[0])
        except ValueError:
            continue
        if not isinstance(item, dict) or not _is_external_write(item):
            continue
        writes.append(_public_write_view(item))
    return writes


def op_external_write_list(ctx, params):
    args = _decode(params)
    writes = list_external_canvas_writes(ctx.domain.conn, ctx.user_id, args.get("canvasId") or "")
    return {"writes": writes, "returned": len(writes), "limit": 50}


def _task_cancel_note(previous, current):
    if previous == "cancelled":
        return "任务此前已经取消，没有再次提交取消请求。"
    if current == "cancelled":
        return "已请求取消。上游已经受理的任务可能已经计费，这里不承诺退款。"
    if current == "succeeded":
        return "任务已经完成，已停止继续取回产物。上游可能已经计费，这里不承诺退款。"
    return "已请求取消。上游已经受理的任务可能已经计费，这里不承诺退款。"


def op_task_cancel(ctx, params):
    from ...kernel.errors import AppError
    args = _decode(params)
    task_id = (args.get("taskId") or "").strip()
    if not task_id:
        raise invalid_arg("invalid_params", "taskId 必填")
    conn = ctx.domain.conn
    before = _task_row(conn, ctx.user_id, task_id)
    if before is None:
        raise not_found("task_not_found", "任务不存在")
    if before["status"] not in ("queued", "running", "cancelled", "succeeded"):
        raise conflict("task_not_cancellable", "任务当前状态为 " + before["status"] + "，无法取消",
                       {"taskId": task_id, "status": before["status"]})
    try:
        cancelled = task_lifecycle.cancel_task(conn, ctx.user_id, task_id)
    except AppError as e:
        if e.status == 400:
            raise conflict("task_not_cancellable", e.message,
                           {"taskId": task_id, "status": before["status"]})
        raise
    return {"taskId": cancelled["id"], "status": cancelled["status"],
            "previousStatus": before["status"],
            "note": _task_cancel_note(before["status"], cancelled["status"])}


def register_misc_ops(registry):
    registry.register(Op(id="agent.guide", summary="读取 OpenDesign 外部 Agent 使用说明（与一键接入安装的技能同一份）",
                         read_only=True, scope="workspace_read", external_only=True,
                         params=b'{"type":"object","properties":{},"additionalProperties":false}',
                         handler=op_agent_guide))
    registry.register(Op(id="canvas.generation.orders",
                         summary="列出生成单，可按画布和状态过滤并分页；只读，不创建任务也不扣费",
                         read_only=True, scope="workspace_read", external_only=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"status":{"type":"string","enum":["pending","approved","submitted"]},"page":{"type":"integer"},"pageSize":{"type":"integer"}}}',
                         handler=op_generation_orders))
    registry.register(Op(id="canvas.external.write.list",
                         summary="列出外部客户端对画布做过的改动（最近 50 条，含已撤销）；只读，不修改画布",
                         read_only=True, scope="workspace_read", external_only=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"}}}',
                         handler=op_external_write_list))
    registry.register(Op(id="task.cancel",
                         summary="取消排队中或进行中的任务；生成已完成但产物还在取回的会停止继续取回，已经取回的不能取消。上游已经受理的任务可能已经计费，这里不承诺退款",
                         scope="workspace_read", external_only=True, replay_safe=True,
                         params=b'{"type":"object","properties":{"taskId":{"type":"string"}},"required":["taskId"]}',
                         handler=op_task_cancel))