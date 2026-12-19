"""canvas.task.bind：
把已交付任务产物绑定到原画布节点。effect-identity 幂等（attach-node:任务:节点:输出序号）、
任务 succeeded/产物就绪/资源素材归属校验、节点 taskId 门、写生成 metadata + CAS、投影/重放。

主路径覆盖：succeeded 媒体任务 + 节点 taskId 匹配/空节点拒绝。边规则（空渲染/待视频节点豁免、
imageHistory/video preview 清理、reconcile 旁路 assetId）随后续批补齐。
"""
import json

from ..canvas import document_commit as canvas_document_commit
from ..operations.errors import (conflict, invalid_arg, not_found, permission_denied,
                                precondition_failed)
from .reads import canonical_outputs


def _decode(params):
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    return args


def _revision(doc):
    rev = doc.get("revision")
    return rev if isinstance(rev, int) and not isinstance(rev, bool) else 0


def _find_node(doc, node_id):
    return next((n for n in doc.get("nodes") or [] if isinstance(n, dict) and n.get("id") == node_id), None)


def _meta(node):
    m = node.get("metadata")
    return m if isinstance(m, dict) else {}


def _task_row(conn, user_id, task_id):
    from ..projects import _rows
    rows = _rows(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1", (task_id, user_id))
    return rows[0] if rows else None


def _durable_patch(conn, user_id, task, req):
    import hashlib
    from ..projects import _rows
    from ..task import reads as task_reads
    by_task, _errs = task_reads._stored_outputs(conn, [task["id"]])
    outputs = [dict(o) for o in by_task.get(task["id"], [])]
    output = next((o for o in outputs if o.get("outputIndex") == req["outputIndex"]), None)
    if output is None:
        raise precondition_failed("output_not_ready", "任务产物尚未交付，不能绑定到画布", None)
    rid = (output.get("resourceId") or "").strip()
    if rid and not output.get("materializationErrorCode"):
        ready = _rows(conn, "SELECT id FROM resources WHERE id = ? AND user_id = ? AND status = 'ready' LIMIT 1",
                      (rid, user_id))
        if ready and not output.get("materializedAssetId"):
            key = "materialize:" + task["id"] + ":" + str(req["outputIndex"])
            output["materializedAssetId"] = "generation_" + hashlib.sha256(key.encode()).hexdigest()
        elif not ready:
            output["materializedAssetId"] = ""
    if (output.get("materializationErrorCode") or "").strip() and not (output.get("materializedAssetId") or "").strip():
        raise precondition_failed(output["materializationErrorCode"], "任务产物不可用，不能绑定到画布", None)
    asset_id = (output.get("materializedAssetId") or "").strip()
    resource_id = (output.get("resourceId") or "").strip()
    if not asset_id or not resource_id:
        raise precondition_failed("output_not_ready", "任务产物尚未就绪，不能绑定到画布", None)
    rrows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                  (resource_id, user_id))
    if not rrows or rrows[0]["status"] != "ready":
        raise precondition_failed("resource_not_ready", "任务资源未就绪，不能绑定到画布", None)
    resource = rrows[0]
    arows = _rows(conn, "SELECT id, payload_json FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                  (asset_id, user_id))
    if not arows:
        raise precondition_failed("output_not_ready", "任务素材尚未就绪，不能绑定到画布", None)
    from ..canvas.ops_bind import referenced_media_resource_ids
    if resource_id not in referenced_media_resource_ids(arows[0]["payload_json"]):
        raise precondition_failed("resource_mismatch", "任务素材未指向本次产物资源，不能绑定到画布", None)
    media_type = (output.get("mediaType") or "").strip() or (resource["kind"] or "").strip()
    return {"canvasId": req["canvasId"], "nodeId": req["nodeId"], "taskId": req["taskId"],
            "outputIndex": req["outputIndex"], "effectKey": req["effectKey"], "mediaType": media_type,
            "taskType": (task["type"] or "").strip(),
            "assetId": asset_id, "resourceId": resource["id"], "storageKey": "resource:" + resource["id"],
            "content": "/api/resources/" + resource["id"] + "/file", "mimeType": resource["mime_type"],
            "bytes": resource["size"], "width": resource["width"], "height": resource["height"],
            "durationMs": resource["duration_ms"]}


def _already_bound(metadata, patch):
    keys = metadata.get("generationEffectKeys") or []
    if patch["effectKey"] and patch["effectKey"] not in keys:
        return False
    for field in ("assetId", "storageKey", "content"):
        if patch.get(field) and (metadata.get(field) or "") != patch[field]:
            return False
    return (metadata.get("status") or "") == "success" and (metadata.get("taskId") or "").strip() == patch["taskId"]


def _apply_bind_metadata(metadata, patch):
    if patch.get("content"):
        metadata["content"] = patch["content"]
    if patch.get("storageKey"):
        metadata["storageKey"] = patch["storageKey"]
    if patch.get("assetId"):
        metadata["assetId"] = patch["assetId"]
    if patch.get("mimeType"):
        metadata["mimeType"] = patch["mimeType"]
    if (patch.get("bytes") or 0) > 0:
        metadata["bytes"] = patch["bytes"]
    if (patch.get("width") or 0) > 0:
        metadata["naturalWidth"] = patch["width"]
    if (patch.get("height") or 0) > 0:
        metadata["naturalHeight"] = patch["height"]
    if (patch.get("durationMs") or 0) > 0:
        metadata["durationMs"] = patch["durationMs"]
    if patch.get("mediaType") and patch["mediaType"] != "text":
        metadata["nodeRole"] = "result"
        metadata["resultOrigin"] = "generated"
    metadata["status"] = "success"
    metadata["taskId"] = patch["taskId"]
    if patch.get("taskType"):
        metadata["taskType"] = patch["taskType"]
    if patch.get("mediaType") == "image" and not metadata.get("isBatchRoot"):
        from datetime import datetime, timezone
        entry = {"id": f"{patch['taskId']}:{patch['outputIndex']}", "taskId": patch["taskId"],
                 "outputIndex": patch["outputIndex"],
                 "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        for key in ("storageKey", "content", "assetId", "mimeType"):
            if (metadata.get(key) or "").strip():
                entry[key] = metadata[key]
        for key in ("naturalWidth", "naturalHeight", "bytes"):
            if (metadata.get(key) or 0) > 0:
                entry[key] = metadata[key]
        history = [e for e in (metadata.get("imageHistory") or []) if isinstance(e, dict)]
        history = [e for e in history if e.get("id") != entry["id"]]
        history.append(entry)
        metadata["imageHistory"] = history
    metadata["taskStatus"] = "succeeded"
    metadata["taskProgress"] = 100
    metadata.pop("taskStage", None)
    metadata["taskOutcome"] = {"phase": "ready", "regenerate": "allowed", "reason": "result_ready"}
    for key in ("taskOutcomeSource", "generationFailure", "generationPreflightError", "errorDetails",
                "generationErrorCode", "resourceReloadAvailable", "failedPromptFingerprint",
                "failedInputFingerprint"):
        metadata.pop(key, None)
    if patch.get("effectKey"):
        keys = list(metadata.get("generationEffectKeys") or [])
        if patch["effectKey"] not in keys:
            keys.append(patch["effectKey"])
        metadata["generationEffectKeys"] = keys


def _bind_once(conn, user_id, patch):
    from ..canvas.projects import _canvas_row, _canvas_payload
    row = _canvas_row(conn, user_id, patch["canvasId"])
    if row is None:
        raise not_found("canvas_not_found", "画布不存在或无权访问")
    doc = _canvas_payload(row)
    refusal = {"revision": _revision(doc)}
    node = _find_node(doc, patch["nodeId"])
    if node is None:
        raise not_found("node_deleted", "原任务节点已删除，未重新创建节点", refusal)
    metadata = _meta(node)
    got = (metadata.get("taskId") or "").strip()
    if got != patch["taskId"]:
        message = "节点已绑定到其他任务，未覆盖该节点" if got else "节点尚未关联这次任务，生成结果已保留"
        raise conflict("node_task_mismatch", message, refusal)
    if _already_bound(metadata, patch):
        return {"revision": _revision(doc), "node": node, "alsoChanged": []}
    _apply_bind_metadata(metadata, patch)
    node["metadata"] = metadata
    expected = _revision(doc) or 1
    summary = canvas_document_commit.commit_canvas_document(conn, user_id, patch["canvasId"], expected, doc)
    return {"revision": summary["revision"], "node": node, "alsoChanged": []}


def _bind(conn, user_id, req):
    task = _task_row(conn, user_id, req["taskId"])
    if task is None:
        raise not_found("task_not_found", "任务不存在")
    if (task["status"] or "") != "succeeded":
        raise precondition_failed("task_not_succeeded", "只有成功的任务才能绑定到画布", None)
    if (task["project_id"] or "").strip() and task["project_id"].strip() != req["canvasId"]:
        raise conflict("canvas_mismatch", "任务不属于这块画布")
    want_key = f"attach-node:{req['taskId']}:{req['nodeId']}:{req['outputIndex']}"
    if not req.get("effectKey"):
        req["effectKey"] = want_key
    if req["effectKey"] != want_key:
        raise invalid_arg("effect_identity_mismatch", "操作身份必须是 attach-node:任务:节点:输出序号")
    patch = _durable_patch(conn, user_id, task, req)
    result = _bind_once(conn, user_id, patch)
    receipt = {"applied": True, "canvasId": req["canvasId"], "nodeId": req["nodeId"], "taskId": req["taskId"],
               "outputIndex": req["outputIndex"], "effectKey": req["effectKey"], "mediaType": patch["mediaType"],
               "assetId": patch["assetId"], "resourceId": patch["resourceId"], "storageKey": patch["storageKey"],
               "content": patch["content"], "revision": result["revision"],
               "node": result["node"]}
    if result.get("alsoChanged"):
        receipt["alsoChanged"] = result["alsoChanged"]
    return receipt


def _project_outcome(conn, user_id, canvas_id, node_id, stored):
    historical = {k: v for k, v in stored.items() if k not in ("canvas", "historical", "bindingStatus")}
    projected = {"applied": stored.get("applied"), "canvasId": stored.get("canvasId"),
                 "nodeId": stored.get("nodeId"), "taskId": stored.get("taskId"),
                 "outputIndex": stored.get("outputIndex"), "effectKey": stored.get("effectKey"),
                 "mediaType": stored.get("mediaType"), "alreadyBound": stored.get("alreadyBound"),
                 "historical": historical, "bindingStatus": "deleted"}
    if stored.get("alsoChanged"):
        projected["alsoChanged"] = stored["alsoChanged"]
    from ..canvas.projects import _canvas_row, _canvas_payload
    row = _canvas_row(conn, user_id, (canvas_id or "").strip())
    if row is None:
        return projected
    doc = _canvas_payload(row)
    projected["revision"] = _revision(doc)
    projected["canvas"] = doc
    node = _find_node(doc, (node_id or "").strip())
    if node is None:
        return projected
    projected["node"] = node
    historical_task = (stored.get("taskId") or "").strip()
    current_task = (_meta(node).get("taskId") or "").strip()
    if current_task and historical_task and current_task != historical_task:
        projected["bindingStatus"] = "replaced"
        return projected
    projected["bindingStatus"] = "bound"
    metadata = _meta(node)
    for key in ("content", "storageKey", "assetId"):
        if (metadata.get(key) or "").strip():
            projected[key] = metadata[key]
    return projected


def op_canvas_task_bind(ctx, params):
    args = _decode(params)
    req = {"canvasId": (args.get("canvasId") or "").strip(), "taskId": (args.get("taskId") or "").strip(),
           "nodeId": (args.get("nodeId") or "").strip(), "outputIndex": args.get("outputIndex") or 0,
           "effectKey": (args.get("effectKey") or "").strip()}
    if not req["canvasId"] or not req["taskId"] or not req["nodeId"]:
        raise invalid_arg("invalid_params", "canvasId、taskId、nodeId 必填")
    if not isinstance(req["outputIndex"], int) or req["outputIndex"] < 0:
        raise invalid_arg("invalid_params", "outputIndex 无效")
    try:
        receipt = _bind(ctx.domain.conn, ctx.user_id, req)
    except Exception as err:
        reason = getattr(err, "reason", "")
        if reason in ("node_task_mismatch", "node_deleted"):
            from ..canvas.projects import _canvas_row, _canvas_payload
            row = _canvas_row(ctx.domain.conn, ctx.user_id, req["canvasId"])
            if row is not None:
                doc = _canvas_payload(row)
                node = _find_node(doc, req["nodeId"])
                metadata = _meta(node) if node else {}
                binding = {"source": "server", "nodeId": req["nodeId"], "nodePresent": node is not None,
                           "nodeType": (node or {}).get("type") or "", "nodeTaskId": metadata.get("taskId") or "",
                           "nodeClientOperationId": metadata.get("taskClientOperationId") or "",
                           "nodeStatus": metadata.get("status") or "", "nodeHasMedia": bool(metadata.get("storageKey")),
                           "revision": _revision(doc), "outputIndex": req["outputIndex"]}
                err.details = {"canvasBinding": binding}
        raise
    return _project_outcome(ctx.domain.conn, ctx.user_id, req["canvasId"], req["nodeId"], receipt)


def register_canvas_task_bind_op(registry):
    from ..operations.registry import Op

    def _replay(ctx, params, stored):
        args = _decode(params)
        return _project_outcome(ctx.domain.conn, ctx.user_id,
                                (args.get("canvasId") or "").strip(), (args.get("nodeId") or "").strip(),
                                stored if isinstance(stored, dict) else {})

    registry.register(Op(id="canvas.task.bind", summary="把已交付任务产物绑定到原画布节点",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"taskId":{"type":"string"},"nodeId":{"type":"string"},"outputIndex":{"type":"integer","minimum":0}},"required":["canvasId","taskId","nodeId"]}',
                         handler=op_canvas_task_bind, project_replay=_replay))