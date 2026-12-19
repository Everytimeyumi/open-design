"""canvas.node.bind_asset：素材库素材绑定到同类型节点。

授权素材读 → ReferencedMediaResourceIDs 唯一/归属校验 → OwnedReadyResource → kind/mime 门 →
revision CAS → 节点无 taskId 门 → 写 metadata → commit。无上游、无扣费。
"""
import json

from ..canvas import document_commit as canvas_document_commit
from ..operations.errors import (conflict, invalid_arg, not_found, permission_denied,
                                precondition_failed)


def _resource_id(value):
    """提取资源 ID：storageKey 形如 'resource:<id>'，content 形如 '/api/resources/<id>/file'。"""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("resource:"):
        return value[len("resource:"):].strip()
    prefix = "/api/resources/"
    if value.startswith(prefix) and value.endswith("/file"):
        return value[len(prefix):-len("/file")].strip()
    return ""


def _collect_media_resource_ids(value, ids):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "resourceId" and isinstance(item, str) and item.strip():
                ids.add(item.strip())
            if key in ("storageKey", "content"):
                rid = _resource_id(item)
                if rid:
                    ids.add(rid)
            _collect_media_resource_ids(item, ids)
    elif isinstance(value, list):
        for item in value:
            _collect_media_resource_ids(item, ids)


def referenced_media_resource_ids(raw):
    """递归收集 JSON 数据中的 resourceId/storageKey/content 引用，排序去重。"""
    try:
        value = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except ValueError:
        raise invalid_arg("invalid_asset", "素材资源记录无效")
    ids = set()
    _collect_media_resource_ids(value, ids)
    return sorted(ids)


def _decode(params):
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    return args


def op_canvas_node_bind_asset(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    asset_id = (args.get("assetId") or "").strip()
    resource_id = (args.get("resourceId") or "").strip()
    expected = args.get("expectedRevision")
    if not canvas_id or not node_id or not asset_id or not isinstance(expected, int) \
            or isinstance(expected, bool) or expected < 0:
        raise invalid_arg("invalid_params", "画布、节点、素材和当前版本必填")
    conn = ctx.domain.conn
    from .projects import _rows
    asset_rows = _rows(conn, "SELECT id, kind, payload_json FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                       (asset_id, ctx.user_id))
    if not asset_rows:
        # 归属校验：异主 403 asset_foreign，其余缺失 412 output_not_ready。
        foreign = _rows(conn, "SELECT user_id FROM assets WHERE id = ? LIMIT 1", (asset_id,))
        if foreign and foreign[0]["user_id"] != ctx.user_id:
            raise permission_denied("asset_foreign", "任务素材不属于当前用户")
        raise precondition_failed("output_not_ready", "任务素材尚未就绪", None)
    row = asset_rows[0]
    asset_kind = row["kind"]
    try:
        ids = referenced_media_resource_ids(row["payload_json"])
    except Exception:
        raise invalid_arg("invalid_asset", "素材资源记录无效")
    if not resource_id:
        if len(ids) != 1:
            raise invalid_arg("ambiguous_asset_resource", "素材没有唯一资源，请选择该素材中的 resourceId")
        resource_id = ids[0]
    if resource_id not in ids:
        raise invalid_arg("asset_resource_mismatch", "资源不属于指定素材")
    resource_rows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                          (resource_id, ctx.user_id))
    if not resource_rows or resource_rows[0]["status"] != "ready":
        raise not_found("resource_not_found", "素材资源不存在")
    resource = resource_rows[0]
    if asset_kind not in ("image", "video", "audio"):
        raise invalid_arg("unsupported_asset_kind", "只能绑定图片、视频或音频素材")
    mime = (resource["mime_type"] or "").lower()
    if not mime.startswith(asset_kind + "/"):
        raise invalid_arg("asset_resource_kind_mismatch", "素材类型与资源类型不一致")
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    revision = doc.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        revision = 0
    if revision != expected:
        raise conflict("revision_conflict", "画布已变化，请重新读取",
                       {"currentRevision": revision, "expectedRevision": expected,
                        "modifiedNodeIds": [], "modifiedNodes": []})
    node = next((n for n in doc.get("nodes") or [] if isinstance(n, dict) and n.get("id") == node_id), None)
    if node is None:
        raise not_found("node_not_found", "节点不属于指定画布")
    if node.get("type") != asset_kind:
        raise invalid_arg("node_kind_mismatch", "素材与参考节点类型不一致")
    metadata = node.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        node["metadata"] = metadata
    if (metadata.get("taskId") or "").strip():
        raise precondition_failed("node_has_task", "请使用独立参考节点，不覆盖已有任务节点", None)
    metadata["assetId"] = row["id"]
    metadata["storageKey"] = "resource:" + resource["id"]
    metadata["content"] = "/api/resources/" + resource["id"] + "/file"
    metadata["nodeRole"] = "result"
    metadata["resultOrigin"] = "library"
    metadata["status"] = "success"
    metadata["mimeType"] = resource["mime_type"]
    metadata["bytes"] = resource["size"]
    for key in ("width", "height", "naturalWidth", "naturalHeight", "durationMs"):
        metadata.pop(key, None)
    if (resource["width"] or 0) > 0:
        metadata["width"] = resource["width"]
        metadata["naturalWidth"] = resource["width"]
    if (resource["height"] or 0) > 0:
        metadata["height"] = resource["height"]
        metadata["naturalHeight"] = resource["height"]
    if (resource["duration_ms"] or 0) > 0:
        metadata["durationMs"] = resource["duration_ms"]
    metadata.pop("previewContent", None)
    metadata.pop("fileUpload", None)
    summary = canvas_document_commit.commit_canvas_document(conn, ctx.user_id, canvas_id, expected, doc)
    return {"canvasId": canvas_id, "nodeId": node_id, "assetId": row["id"], "resourceId": resource["id"],
            "node": node, "revision": summary["revision"], "referenceBound": True}


def register_canvas_bind_asset_op(registry):
    from ..operations.registry import Op
    registry.register(Op(id="canvas.node.bind_asset", summary="把素材库素材绑定到同类型节点",
                         scope="canvas", assistant_canvas=True,
                         params=b'{"type":"object","additionalProperties":false,"properties":{"canvasId":{"type":"string"},"nodeId":{"type":"string"},"assetId":{"type":"string"},"resourceId":{"type":"string"},"expectedRevision":{"type":"integer","minimum":0}},"required":["canvasId","nodeId","assetId","expectedRevision"]}',
                         handler=op_canvas_node_bind_asset))