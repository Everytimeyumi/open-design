"""分镜脚本行 ops。

agent 可写白名单仅 5 字段（durationSeconds/plotDescription/dialogue/imageGenerationPrompt/
videoMotionPrompt）；shotSize/lightingAndAtmosphere/camera/motion 等结构化列 UI 拥有，
agent 写入被忽略（镜头语言进 imageGenerationPrompt 文本）。rowId/镜号服务端分配。
remove 删除后重排镜号并清理对应连线；update（节点绑定同步）随 B4 后续。
"""
import math
import secrets
import time

from ...kernel.errors import AppError
from .ops_read import _decode, _map_domain_error
from ..operations.errors import invalid_arg, not_found
from ..operations.registry import Op
from ..projects import NotFound

_MAX_ROWS_PER_CALL = 32
_MIN_SHOT_SECONDS = 1
_MAX_SHOT_SECONDS = 60
_DRAFT_STRING_FIELDS = ("plotDescription", "dialogue", "narrativeIntent", "viewerPOV",
                        "performanceBlocking", "shotSize", "emotion", "lightingAndAtmosphere",
                        "audioEffects", "camera", "motion", "timeBeats", "imageGenerationPrompt",
                        "videoMotionPrompt", "continuityOut", "negativePrompt")
_DRAFT_LIST_FIELDS = ("mustHave", "optionalDetails")

_WRITABLE = ("durationSeconds", "plotDescription", "dialogue", "imageGenerationPrompt", "videoMotionPrompt")
_DEFAULT_SECONDS = 6.0


def _new_row_id():
    return "shot-" + secrets.token_hex(8)


def _build_row(shot_number, draft):
    row = {"id": _new_row_id(), "shotNumber": float(shot_number),
           "durationSeconds": _DEFAULT_SECONDS, "plotDescription": "", "dialogue": "",
           "characters": [], "narrativeIntent": "", "viewerPOV": "", "performanceBlocking": "",
           "shotSize": "", "emotion": "", "lightingAndAtmosphere": "", "audioEffects": "",
           "camera": "", "motion": "", "timeBeats": "", "imageGenerationPrompt": "",
           "videoMotionPrompt": "", "mustHave": [], "optionalDetails": [], "continuityOut": "",
           "negativePrompt": "", "assetBindings": [], "status": "idle"}
    for field in _WRITABLE:
        if field in draft and draft[field] is not None:
            row[field] = draft[field]
    return row


def _find_node(doc, node_id):
    for node in doc.get("nodes") or []:
        if isinstance(node, dict) and node.get("id") == node_id:
            return node
    return None


def append_storyboard_rows(domain, user_id, canvas_id, node_id, drafts, expected_revision):
    if not isinstance(drafts, list) or not drafts:
        raise invalid_arg("invalid_rows", "分镜行不能为空")
    try:
        doc = domain.user_canvas_project(user_id, canvas_id)
    except Exception as err:
        raise _map_domain_error(err)
    node = _find_node(doc, node_id)
    if node is None:
        raise not_found("node_not_in_canvas", "节点不属于这个画布")
    metadata = node.setdefault("metadata", {})
    storyboard = metadata.setdefault("storyboard", {})
    rows = storyboard.get("rows")
    rows = rows if isinstance(rows, list) else []
    created = []
    for draft in drafts:
        if not isinstance(draft, dict):
            raise invalid_arg("invalid_rows", "分镜行格式错误")
        shot_number = len(rows) + 1
        row = _build_row(shot_number, draft)
        rows.append(row)
        created.append({"id": row["id"], "shotNumber": shot_number})
    storyboard["rows"] = rows
    try:
        summary = domain.commit_user_canvas_document(user_id, canvas_id, expected_revision, doc)
    except Exception as err:
        raise _map_domain_error(err)
    return summary, created, len(rows)


def op_storyboard_rows_append(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    rev = args.get("expectedRevision")
    if not canvas_id or not node_id:
        raise invalid_arg("invalid_params", "canvasId 与 nodeId 必填")
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        raise invalid_arg("invalid_params", "expectedRevision 无效")
    summary, created, row_count = append_storyboard_rows(
        ctx.domain, ctx.user_id, canvas_id, node_id, args.get("rows") or [], rev)
    return {"canvasId": canvas_id, "nodeId": node_id, "created": created,
            "rowCount": row_count, "revision": summary["revision"]}


def _node_type(node):
    if node is None:
        return "text"
    kind = node.get("type")
    if isinstance(kind, str) and kind.strip():
        return kind
    return "text"


def _remove_storyboard_connections(doc, node_id, remove):
    kept = []
    for raw in doc.get("connections") or []:
        if isinstance(raw, dict):
            row_id = raw.get("storyboardRowId") or ""
            from_handle = raw.get("fromHandleId") or ""
            to_handle = raw.get("toHandleId") or ""
            from_ = raw.get("fromNodeId") == node_id
            to = raw.get("toNodeId") == node_id
            if ((from_ or to) and remove.get(row_id)) \
                    or (from_ and from_handle.startswith("row:") and remove.get(from_handle[4:])) \
                    or (to and to_handle.startswith("row:") and remove.get(to_handle[4:])):
                continue
        kept.append(raw)
    doc["connections"] = kept


def remove_storyboard_rows(domain, user_id, canvas_id, node_id, row_ids, expected_revision):
    if not isinstance(row_ids, list) or not (1 <= len(row_ids) <= _MAX_ROWS_PER_CALL):
        raise AppError(400, "rowIds 必须是 1..%d 项的数组" % _MAX_ROWS_PER_CALL)
    for id_ in row_ids:
        if not isinstance(id_, str) or not id_.strip():
            raise AppError(400, "rowIds 不能包含空 ID")
    doc = domain.user_canvas_project(user_id, canvas_id)
    node = _find_node(doc, node_id)
    if node is None:
        raise AppError(404, "目标节点不存在: " + node_id)
    if _node_type(node) != "script":
        raise AppError(400, "分镜行操作只接受 script 节点，目标节点类型是 " + _node_type(node))
    metadata = node.setdefault("metadata", {})
    storyboard = metadata.setdefault("storyboard", {})
    rows = storyboard.get("rows")
    rows = rows if isinstance(rows, list) else []
    remove = {}
    for id_ in row_ids:
        if id_ in remove:
            raise AppError(400, "同一批次内行重复: " + id_)
        remove[id_] = True
        if not any(isinstance(r, dict) and r.get("id") == id_ for r in rows):
            raise AppError(404, "分镜行不存在: " + id_)
    kept = [r for r in rows if isinstance(r, dict) and r.get("id") not in remove]
    for index, row in enumerate(kept):
        row["shotNumber"] = float(index + 1)
    _remove_storyboard_connections(doc, node_id, remove)
    storyboard["rows"] = kept
    summary = domain.commit_user_canvas_document(user_id, canvas_id, expected_revision, doc)
    return summary, len(kept)


def _read_canvas_doc(ctx, canvas_id):
    try:
        return ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except Exception as err:
        if isinstance(err, NotFound):
            raise not_found("not_found", "资源不存在")
        raise _map_domain_error(err)


def op_storyboard_row_remove(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    rev = args.get("expectedRevision")
    row_ids = args.get("rowIds") or []
    if not canvas_id or not node_id:
        raise invalid_arg("invalid_params", "canvasId 与 nodeId 必填")
    previous = _read_canvas_doc(ctx, canvas_id)
    try:
        _, remaining = remove_storyboard_rows(
            ctx.domain, ctx.user_id, canvas_id, node_id, row_ids, rev)
    except Exception as err:
        raise _map_domain_error(err)
    after = _read_canvas_doc(ctx, canvas_id)
    current = {e.get("id") for e in after.get("connections") or [] if isinstance(e, dict)}
    deleted = [e.get("id") for e in previous.get("connections") or []
               if isinstance(e, dict) and e.get("id") not in current]
    return {"canvasId": canvas_id, "nodeId": node_id, "removed": len(row_ids),
            "rowCount": remaining, "deletedEdgeIds": deleted, "revision": after.get("revision") or 0}


def _new_edge_id():
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    n = time.time_ns()
    b36 = ""
    while n:
        b36 = digits[n % 36] + b36
        n //= 36
    return "edge-" + (b36 or "0") + "-" + secrets.token_hex(4)


def _validate_draft(patch):
    seconds = patch.get("durationSeconds")
    if seconds is not None:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
                or math.isnan(seconds) or math.isinf(seconds) \
                or seconds < _MIN_SHOT_SECONDS or seconds > _MAX_SHOT_SECONDS:
            raise AppError(400, "镜头时长必须为 1 至 60 秒")


def _draft_is_zero(patch):
    if patch.get("durationSeconds") is not None:
        return False
    return all(patch.get(f) is None for f in _DRAFT_STRING_FIELDS + _DRAFT_LIST_FIELDS)


def _require_patches(patches):
    if not isinstance(patches, list) or not (1 <= len(patches) <= _MAX_ROWS_PER_CALL):
        raise AppError(400, "patches 必须是 1..%d 项的数组" % _MAX_ROWS_PER_CALL)
    for patch in patches:
        _validate_draft(patch)
        row_id = patch.get("rowId")
        if not isinstance(row_id, str) or not row_id.strip():
            raise AppError(400, "每个 patch 都需要 rowId")
        if _draft_is_zero(patch) and patch.get("imageNodeId") is None and patch.get("videoNodeId") is None:
            raise AppError(400, "patch 至少要有一个字段: " + row_id)


def _apply_row_draft(row, patch):
    before_image = row.get("imageGenerationPrompt")
    before_video = row.get("videoMotionPrompt")
    seconds = patch.get("durationSeconds")
    if seconds is not None:
        row["durationSeconds"] = seconds
    for field in _DRAFT_STRING_FIELDS:
        value = patch.get(field)
        if value is not None:
            row[field] = value
    for field in _DRAFT_LIST_FIELDS:
        value = patch.get(field)
        if value is not None:
            row[field] = list(value)
    if before_image != row.get("imageGenerationPrompt"):
        row.pop("imagePromptTemplateVariables", None)
    if before_video != row.get("videoMotionPrompt"):
        row.pop("videoPromptTemplateVariables", None)


def _is_row_output(edge, script_id, row_id):
    if edge.get("fromNodeId") != script_id:
        return False
    handle = edge.get("fromHandleId") or ""
    tagged = edge.get("storyboardRowId") or ""
    return handle == "row:" + row_id or (edge.get("relation") == "storyboard-output" and tagged == row_id)


def _bind_row_output(doc, script_id, row, field, kind, target_id):
    if target_id != "":
        target = _find_node(doc, target_id)
        if target is None:
            raise AppError(404, field + " 指向的节点不在这个画布: " + target_id, reason="node_not_in_canvas")
        if _node_type(target) != kind:
            raise AppError(400, field + " 只能绑定 " + kind + " 节点，" + target_id + " 是 " + _node_type(target),
                           reason="node_kind_mismatch")
        row[field] = target_id
    else:
        row.pop(field, None)
    row_id = row.get("id") or ""
    kept, created, deleted = [], [], []
    linked = False
    for raw in doc.get("connections") or []:
        if isinstance(raw, dict) and _is_row_output(raw, script_id, row_id):
            to = raw.get("toNodeId") or ""
            if target_id != "" and to == target_id and not linked:
                linked = True
            else:
                target = _find_node(doc, to)
                if _node_type(target) == kind:
                    metadata = target.get("metadata") or {}
                    if metadata.get("workflowKind") == "action_board":
                        kept.append(raw)
                        continue
                    deleted.append(raw.get("id") or "")
                    continue
        kept.append(raw)
    if target_id != "" and not linked:
        edge_id = _new_edge_id()
        kept.append({"id": edge_id, "fromNodeId": script_id, "toNodeId": target_id,
                     "fromHandleId": "row:" + row_id, "relation": "storyboard-output", "storyboardRowId": row_id})
        created.append(edge_id)
    doc["connections"] = kept
    return created, deleted


def _node_has_committed_output(meta):
    for key in ("content", "storageKey", "assetId", "resourceId", "taskId"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def _split_ref_prefix(draft):
    trimmed = draft.strip()
    if not trimmed.startswith("参考资产："):
        return "", draft
    idx = trimmed.find("\n")
    if idx >= 0:
        return trimmed[:idx].strip(), trimmed[idx + 1:].strip()
    return trimmed, ""


def _join_ref_prefix(prefix, prompt):
    trimmed = prompt.strip()
    if trimmed == "":
        return prefix
    return prefix + "\n" + trimmed


def _sync_bound_node_draft(target, old_prompt, old_plot, next_prompt):
    meta = target.setdefault("metadata", {})
    current_draft = meta.get("composerContent")
    has_composer = isinstance(current_draft, str)
    if not has_composer or current_draft == "":
        prompt = meta.get("prompt")
        current_draft = prompt if isinstance(prompt, str) else ""
    ref_prefix, body_draft = _split_ref_prefix(current_draft)
    trimmed_body = body_draft.strip()
    if trimmed_body != "" and trimmed_body != old_prompt.strip() \
            and trimmed_body != old_plot.strip() and trimmed_body != next_prompt.strip():
        return False, []
    changed = []
    previous_composer = meta.get("composerContent")
    had_composer = "composerContent" in meta
    if ref_prefix != "":
        meta["composerContent"] = _join_ref_prefix(ref_prefix, next_prompt)
    else:
        meta["composerContent"] = next_prompt
    if not had_composer or previous_composer != meta["composerContent"]:
        changed.append("composerContent")
    if not _node_has_committed_output(meta):
        previous_prompt = meta.get("prompt")
        had_prompt = "prompt" in meta
        meta["prompt"] = next_prompt
        if not had_prompt or previous_prompt != next_prompt:
            changed.append("prompt")
    meta.pop("promptTemplateOperation", None)
    meta.pop("promptTemplateVariables", None)
    return True, changed


def _append_unique(ids, id_):
    if id_ not in ids:
        ids.append(id_)
    return ids


def _writechange_add(nodes, node_id, title, fields):
    if node_id == "":
        return nodes
    changed = []
    for field in fields:
        if field != "" and field not in changed:
            changed.append(field)
    if not changed:
        return nodes
    for node in nodes:
        if node["nodeId"] != node_id:
            continue
        if not node.get("title") and title != "":
            node["title"] = title
        for field in changed:
            if field not in node["fields"]:
                node["fields"].append(field)
        return nodes
    new = {"nodeId": node_id, "fields": changed}
    if title != "":
        new["title"] = title
    nodes.append(new)
    return nodes


def _shot_number(row):
    value = row.get("shotNumber")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return 0


def update_storyboard_rows(domain, user_id, canvas_id, node_id, patches, expected_revision):
    _require_patches(patches)
    doc = domain.user_canvas_project(user_id, canvas_id)
    node = _find_node(doc, node_id)
    if node is None:
        raise AppError(404, "目标节点不存在: " + node_id)
    if _node_type(node) != "script":
        raise AppError(400, "分镜行操作只接受 script 节点，目标节点类型是 " + _node_type(node))
    metadata = node.setdefault("metadata", {})
    storyboard = metadata.setdefault("storyboard", {})
    rows = storyboard.get("rows")
    rows = rows if isinstance(rows, list) else []
    result = {"updated": [], "createdEdgeIds": [], "deletedEdgeIds": [],
              "syncedNodeIds": [], "skippedNodeIds": [], "alsoChanged": []}
    seen = set()
    for patch in patches:
        row_id = patch.get("rowId")
        row = next((r for r in rows if isinstance(r, dict) and r.get("id") == row_id), None)
        if row is None:
            raise AppError(404, "分镜行不存在: " + row_id)
        if row_id in seen:
            raise AppError(400, "同一批次内行重复: " + row_id)
        seen.add(row_id)
        old_image = row.get("imageGenerationPrompt") if isinstance(row.get("imageGenerationPrompt"), str) else ""
        old_video = row.get("videoMotionPrompt") if isinstance(row.get("videoMotionPrompt"), str) else ""
        old_plot = row.get("plotDescription") if isinstance(row.get("plotDescription"), str) else ""
        _apply_row_draft(row, patch)
        for field, kind in (("imageNodeId", "image"), ("videoNodeId", "video")):
            target_id = patch.get(field)
            if target_id is None:
                continue
            created, deleted = _bind_row_output(doc, node_id, row, field, kind, target_id)
            result["createdEdgeIds"].extend(created)
            result["deletedEdgeIds"].extend(deleted)
        for field, kind, old_prompt, prompt_key in (
                ("imageNodeId", "image", old_image, "imageGenerationPrompt"),
                ("videoNodeId", "video", old_video, "videoMotionPrompt")):
            next_prompt = patch.get(prompt_key)
            if next_prompt is None:
                continue
            bound_id = row.get(field) if isinstance(row.get(field), str) else ""
            if bound_id == "":
                continue
            target = _find_node(doc, bound_id)
            if target is None or _node_type(target) != kind:
                continue
            synced, fields = _sync_bound_node_draft(target, old_prompt, old_plot, next_prompt)
            if synced:
                _append_unique(result["syncedNodeIds"], bound_id)
                title = target.get("title") if isinstance(target.get("title"), str) else ""
                _writechange_add(result["alsoChanged"], bound_id, title, fields)
            else:
                _append_unique(result["skippedNodeIds"], bound_id)
        result["updated"].append({"id": row_id, "shotNumber": _shot_number(row)})
    storyboard["rows"] = rows
    summary = domain.commit_user_canvas_document(user_id, canvas_id, expected_revision, doc)
    return summary, result


def _doc_storyboard_rows(doc, node_id):
    node = _find_node(doc, node_id)
    if node is None:
        return []
    metadata = node.get("metadata")
    if not isinstance(metadata, dict):
        return []
    storyboard = metadata.get("storyboard")
    if not isinstance(storyboard, dict):
        return []
    rows = storyboard.get("rows")
    return rows if isinstance(rows, list) else []


def op_storyboard_row_update(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    rev = args.get("expectedRevision")
    patches = args.get("patches") or []
    if not canvas_id or not node_id:
        raise invalid_arg("invalid_params", "canvasId 与 nodeId 必填")
    try:
        _, update = update_storyboard_rows(ctx.domain, ctx.user_id, canvas_id, node_id, patches, rev)
    except Exception as err:
        if isinstance(err, NotFound):
            raise not_found("not_found", "资源不存在")
        raise _map_domain_error(err)
    after = _read_canvas_doc(ctx, canvas_id)
    result = {"canvasId": canvas_id, "nodeId": node_id, "updated": update["updated"],
              "rowCount": len(_doc_storyboard_rows(after, node_id)),
              "createdEdgeIds": update["createdEdgeIds"], "deletedEdgeIds": update["deletedEdgeIds"],
              "syncedNodeIds": update["syncedNodeIds"], "skippedNodeIds": update["skippedNodeIds"]}
    if update["alsoChanged"]:
        result["alsoChanged"] = update["alsoChanged"]
    result["revision"] = after.get("revision") or 0
    return result


def register_storyboard_ops(registry):
    field_schemas = {
        "durationSeconds": {"type": "number"}, "plotDescription": {"type": "string"},
        "dialogue": {"type": "string"}, "imageGenerationPrompt": {"type": "string"},
        "videoMotionPrompt": {"type": "string"}}
    import json
    schema = json.dumps({"type": "object", "properties": {
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "expectedRevision": {"type": "integer"},
        "rows": {"type": "array", "items": {"type": "object", "description": "行ID与镜号由服务端分配",
                                            "properties": field_schemas}}},
        "required": ["canvasId", "nodeId", "expectedRevision", "rows"]}).encode()
    registry.register(Op(id="canvas.script.rows.append", summary="向分镜脚本追加分镜行",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=schema, handler=op_storyboard_rows_append))
    remove_schema = json.dumps({"type": "object", "properties": {
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "expectedRevision": {"type": "integer"},
        "rowIds": {"type": "array", "items": {"type": "string"}}},
        "required": ["canvasId", "nodeId", "expectedRevision", "rowIds"]},
        sort_keys=True, separators=(",", ":")).encode()
    registry.register(Op(id="canvas.script.row.remove", summary="按行 ID 删除分镜行并重排镜号",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=remove_schema, handler=op_storyboard_row_remove))
    patch_props = {"rowId": {"type": "string"},
                   "imageNodeId": {"type": "string", "description": "绑定图片节点；空串解绑"},
                   "videoNodeId": {"type": "string", "description": "绑定视频节点；空串解绑"},
                   "durationSeconds": {"type": "number"}}
    for field in _DRAFT_STRING_FIELDS:
        patch_props[field] = {"type": "string"}
    for field in _DRAFT_LIST_FIELDS:
        patch_props[field] = {"type": "array", "items": {"type": "string"}}
    update_schema = json.dumps({"type": "object", "properties": {
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "expectedRevision": {"type": "integer"},
        "patches": {"type": "array", "items": {"type": "object", "properties": patch_props,
                                               "required": ["rowId"]}}},
        "required": ["canvasId", "nodeId", "expectedRevision", "patches"]},
        sort_keys=True, separators=(",", ":")).encode()
    registry.register(Op(id="canvas.script.row.update",
                         summary="按行 ID 局部更新分镜行（自动同步已绑定且未单独手改的首帧/视频节点草稿）",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=update_schema, handler=op_storyboard_row_update))