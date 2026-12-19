"""tasks 列表只读投影：列表项与摘要（去 request/payload/cancelRequested，空值省略键）。"""
import json

from ...kernel.timestamps import format_ts, parse_ts
from ..failure.classify import persisted_failure_blocks_retry
from .reads import (_hydrate_provider_request_ids, _outcome_facts, _output_json, _rows,
                    _stored_outputs, client_context_from_input, media_preview_with_poster,
                    project_with_facts)


def _ts(value):
    return format_ts(parse_ts(value)) if value else None


def _present_summary(r, facts=None, stored=None, load_err=None):
    task_type = r["type"]
    result_json = r["result_json"] or ""
    # blocksRetry 用持久化原始 error/stage/errorCode。
    blocked = persisted_failure_blocks_retry(r["error"] or "", r["stage"] or "", r["error_code"] or "")
    preview_url, preview_kind, poster_url = media_preview_with_poster(result_json, task_type)
    diagnostics = None
    if r["failure_diagnostics"]:
        try:
            parsed = json.loads(r["failure_diagnostics"])
            diagnostics = parsed if isinstance(parsed, dict) else None
        except ValueError:
            diagnostics = None
    task_dict = dict(r, _diagnostics=diagnostics)
    outputs, state, outcome, stage = project_with_facts(
        task_dict, stored or [], load_err, blocked, facts or {})
    client_context = client_context_from_input(r["input_json"] or "")
    status = r["status"]
    s = {"id": r["id"], "type": task_type, "status": status, "stage": stage or "",
         "progress": r["progress"] or 0, "prompt": r["prompt"] or "", "attempts": r["attempts"] or 0,
         "startedAt": _ts(r["started_at"]), "completedAt": _ts(r["completed_at"]),
         "createdAt": format_ts(parse_ts(r["created_at"])), "updatedAt": format_ts(parse_ts(r["updated_at"]))}
    if r["project_id"]:
        s["projectId"] = r["project_id"]
    for col, key in (("operation", "operation"), ("provider", "provider"), ("model", "model"),
                     ("provider_request_id", "providerRequestId"),
                     ("provider_cancel_status", "providerCancelStatus"),
                     ("provider_cancel_error", "providerCancelError"),
                     ("error", "error"), ("error_code", "errorCode")):
        if r[col]:
            s[key] = r[col]
    if r["provider_cancel_attempts"]:
        s["providerCancelAttempts"] = r["provider_cancel_attempts"]
    if r["provider_cancel_requested_at"]:
        s["providerCancelRequestedAt"] = _ts(r["provider_cancel_requested_at"])
    if r["provider_cancelled_at"]:
        s["providerCancelledAt"] = _ts(r["provider_cancelled_at"])
    if diagnostics is not None:
        s["failureDiagnostics"] = diagnostics
    if preview_url:
        s["previewUrl"] = preview_url
    if preview_kind:
        s["previewKind"] = preview_kind
    if poster_url:
        s["previewPosterUrl"] = poster_url
    if client_context:
        s["clientContext"] = client_context
    if outcome:
        s["outcome"] = outcome
    if state:
        s["resultState"] = state
    if outputs:
        s["outputs"] = [_output_json(output) for output in outputs]
    return s


def task_summaries(conn, user_id, limit, project_id, active_only):
    want = limit if 0 < limit <= 100 else 50
    sql = "SELECT * FROM tasks WHERE user_id = ?"
    params = [user_id]
    if project_id:
        sql += " AND project_id = ?"
        params.append(project_id)
    if active_only:
        sql += " AND status IN ('queued', 'running')"
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(want)
    rows = _rows(conn, sql, tuple(params))
    _hydrate_provider_request_ids(conn, rows)
    facts = _outcome_facts(conn, rows)
    by_task, errs = _stored_outputs(conn, [r["id"] for r in rows])
    return [_present_summary(r, facts.get(r["id"], {}), by_task.get(r["id"], []), errs.get(r["id"]))
            for r in rows]