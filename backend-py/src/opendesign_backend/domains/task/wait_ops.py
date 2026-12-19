"""task.wait op：服务端轮询等待任务终态，超时回 pending 不报错。

判定集中在 taskWaitStateOf：排队/下载中/保存中未完成，物化失败是失败，成功且产物都已入库才算完成。
"""
import time

from ..task import reads as task_reads
from ..canvas.ops_read import _decode
from ..operations import OperationError
from ..operations.errors import invalid_arg
from ..operations.registry import Op

_MAX_TASKS = 8
_MAX_TIMEOUT_MS = 25000
_POLL_INTERVAL = 0.5


def _task_wait_ids(args):
    raw = args.get("taskIds") or []
    if (args.get("taskId") or "").strip():
        raw = [args["taskId"]]
    seen, ids = set(), []
    for id_ in raw:
        id_ = (id_ or "").strip() if isinstance(id_, str) else ""
        if not id_ or id_ in seen:
            continue
        seen.add(id_)
        ids.append(id_)
    return ids


def _phase(task):
    outcome = task.get("outcome")
    return (outcome.get("phase") or "").strip().lower() if isinstance(outcome, dict) else ""


def _saved(task):
    if task.get("status") != "succeeded":
        return False
    phase = _phase(task)
    if phase and phase != "ready":
        return False
    state = (task.get("resultState") or "").strip().lower()
    if state and state not in ("ready", "succeeded"):
        return False
    outputs = task.get("outputs") or []
    if outputs:
        for o in outputs:
            if not (o.get("resourceId") or "").strip() or o.get("materializationErrorCode"):
                return False
        return True
    result_json = (task.get("resultJson") or "").strip()
    if not result_json:
        return False
    parsed, unusable = task_reads.inspect_result_json(result_json, task.get("type") or "")
    if unusable:
        return False
    return len(parsed) == 0


def _materialization_failed(task):
    if task.get("status") != "succeeded":
        return False
    phase = _phase(task)
    if phase == "failed":
        return True
    rs = (task.get("resultState") or "").strip().lower()
    if rs == "failed_permanent":
        return True
    if rs == "failed_retryable":
        return False
    if phase in ("fetching", "retrievable"):
        return False
    outputs = task.get("outputs") or []
    if not outputs:
        return False
    settled, has_error = True, False
    for o in outputs:
        if not (o.get("resourceId") or "").strip() and not o.get("materializationErrorCode"):
            settled = False
        if o.get("materializationErrorCode"):
            has_error = True
    return settled and has_error


def _is_downloading(task):
    if task.get("status") == "failed" and _phase(task) == "retrievable":
        return True
    delivery = task.get("delivery")
    if not delivery:
        return False
    for o in delivery.get("outputs") or []:
        if o.get("state") in ("downloading", "retrying", "waiting"):
            return True
    return False


def _state_of(task):
    phase = _phase(task)
    status = task.get("status")
    if status == "cancelled":
        return "failed", "cancelled"
    if status == "failed":
        if phase == "retrievable":
            return "downloading", "result_retrievable"
        if phase in ("fetching", "running"):
            return "saving", "result_pending"
        return "failed", "task_failed"
    if status == "succeeded":
        if _materialization_failed(task):
            return "failed", "materialization_failed"
        if _saved(task):
            return ("completed", "no_outputs") if not (task.get("outputs") or []) else ("completed", "saved")
        if _is_downloading(task):
            return "downloading", "downloading"
        return "saving", "saving"
    if status == "queued":
        return "queued", "queued"
    return "running", "running"


def _view(task):
    state, reason = _state_of(task)
    view = {"taskId": task["id"], "type": task.get("type") or "", "status": task.get("status") or "",
            "progress": task.get("progress") or 0, "outputs": task.get("outputs") or [],
            "resultState": task.get("resultState") or "", "state": state, "reason": reason,
            "createdAt": task.get("createdAt"), "updatedAt": task.get("updatedAt")}
    if task.get("error"):
        view["error"] = task["error"]
    return view


def _read_observation(ctx, ids, deadline, first_pass):
    from ...kernel.errors import AppError
    obs = {"views": [], "missing": [], "failedTaskIds": [], "observationFailed": False,
           "deadlineReached": False, "cancelled": False}
    for index, id_ in enumerate(ids):
        if not first_pass and index > 0 and time.monotonic() >= deadline:
            obs["deadlineReached"] = True
            return obs
        try:
            task = task_reads.task_detail(ctx.domain.conn, ctx.user_id, id_)
        except AppError as e:
            if e.status == 404:
                obs["missing"].append(id_)
            else:
                obs["observationFailed"] = True
            continue
        view = _view(task)
        obs["views"].append(view)
        if view["state"] == "failed":
            obs["failedTaskIds"].append(id_)
    return obs


def _settled(obs, requested):
    if len(obs["views"]) != requested:
        return False
    return all(v["state"] in ("completed", "failed") for v in obs["views"])


def _all_completed(obs, requested):
    return len(obs["views"]) == requested and all(v["state"] == "completed" for v in obs["views"])


def _await_task_ids(ctx, ids, timeout):
    deadline = time.monotonic() + timeout
    first_pass = True
    while True:
        obs = _read_observation(ctx, ids, deadline, first_pass)
        first_pass = False
        if obs["cancelled"]:
            obs["pending"] = True
            return obs
        if obs["missing"]:
            return obs
        if _settled(obs, len(ids)):
            obs["completed"] = _all_completed(obs, len(ids))
            obs["failed"] = len(obs["failedTaskIds"]) > 0
            return obs
        if obs["deadlineReached"] or time.monotonic() >= deadline:
            obs["pending"] = True
            obs["timedOut"] = True
            return obs
        wait = min(_POLL_INTERVAL, deadline - time.monotonic())
        if wait <= 0:
            obs["pending"] = True
            obs["timedOut"] = True
            return obs
        time.sleep(wait)


def _node_bound(ctx, canvas_id, node_id, task_ids):
    from ..projects import NotFound
    try:
        doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except NotFound:
        return False, True
    wanted = set(task_ids)
    for node in doc.get("nodes") or []:
        if not isinstance(node, dict) or node.get("id") != node_id:
            continue
        metadata = node.get("metadata") or {}
        if metadata.get("taskId") not in wanted:
            return False, False
        if metadata.get("status") != "success":
            return False, False
        if not str(metadata.get("storageKey") or "").startswith("resource:"):
            return False, False
        if metadata.get("resourceReloadAvailable") is True:
            return False, False
        outcome = metadata.get("taskOutcome")
        if isinstance(outcome, dict):
            phase = (outcome.get("phase") or "").strip()
            if phase and phase != "ready":
                return False, False
        return True, False
    return False, False


def op_task_wait(ctx, params):
    args = _decode(params)
    ids = _task_wait_ids(args)
    if not ids:
        raise invalid_arg("invalid_params", "taskId 或 taskIds 必填")
    if len(ids) > _MAX_TASKS:
        raise invalid_arg("invalid_batch", "一次最多等待 8 个任务")
    timeout = _MAX_TIMEOUT_MS / 1000.0
    if args.get("timeoutMs") is not None:
        ms = args["timeoutMs"]
        if ms < 0:
            raise invalid_arg("invalid_timeout", "timeoutMs 不能小于 0")
        timeout = min(ms, _MAX_TIMEOUT_MS) / 1000.0
    obs = _await_task_ids(ctx, ids, timeout)
    if obs["missing"]:
        raise OperationError("not_found", "task_not_found", "任务不存在", {"taskIds": obs["missing"]})
    result = {"tasks": obs["views"], "taskIds": ids, "pending": obs.get("pending", False),
              "timedOut": obs.get("timedOut", False), "cancelled": obs.get("cancelled", False),
              "completed": obs.get("completed", False), "failed": obs.get("failed", False)}
    if obs["failedTaskIds"]:
        result["failedTaskIds"] = obs["failedTaskIds"]
    if obs["observationFailed"]:
        result["observationFailed"] = True
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    if canvas_id and node_id:
        bound, failed = _node_bound(ctx, canvas_id, node_id, ids)
        result["canvasId"] = canvas_id
        result["nodeId"] = node_id
        result["bound"] = bound
        if failed:
            result["bindingObservationFailed"] = True
    return result


def register_task_wait_op(registry):
    import json
    schema = json.dumps({"type": "object", "properties": {
        "taskId": {"type": "string"},
        "taskIds": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "timeoutMs": {"type": "integer", "minimum": 0, "maximum": 25000}}},
        sort_keys=True, separators=(",", ":")).encode()
    registry.register(Op(id="task.wait", summary="等待生成任务完成；超时返回 pending 和原 taskId，不返回错误",
                         read_only=True, scope="workspace_read", external_only=True,
                         params=schema, handler=op_task_wait))