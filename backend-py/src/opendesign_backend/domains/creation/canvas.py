"""创作画布提交。

提交文档须与批准方案差异一致：顶层字段不变/不删节点/不改已有连线/新增节点==AddedNode/更新节点==批准 patch 叠加；
超出批准 metadata 的变更走结果回写校验（真实成功任务 + resource 就绪 + 字段属于任务结果）。非扣费。
"""
import json
from datetime import datetime, timedelta, timezone

from ...kernel.errors import AppError
from .. import library

from ..canvas import projects as canvas_projects
from .runs import (MSG_NOT_FOUND, MSG_STATE_CHANGED, _document_objects, _hash,
                            _parse_document, _rows, _run_row, _string_value, _validate_guard,
                            _validate_json)
from ...runtime.dbutil import _tx

# capability.BuiltinRegistry 默认尺寸/标题/CreateMetadata（AddedNode 用）。
_GEN_META = {"content": "", "prompt": "", "composerContent": "", "status": "idle"}
_NODE_REGISTRY = {
    "text": (340.0, 240.0, "文本", {"content": "", "status": "idle", "fontSize": 14.0}),
    "markdown": (420.0, 320.0, "Markdown", {"content": "", "status": "idle"}),
    "image": (720.0, 405.0, "图片", dict(_GEN_META)),
    "video": (720.0, 405.0, "视频", dict(_GEN_META)),
    "upscale": (420.0, 240.0, "AI超分", {"status": "idle"}),
    "audio": (340.0, 120.0, "音频", dict(_GEN_META)),
    "frame": (760.0, 520.0, "背板", {"frame": {"collapsed": False, "expandedWidth": 760.0, "expandedHeight": 520.0}}),
    "batch-table": (1280.0, 560.0, "批量创作表", {"status": "idle", "batchTable": {
        "operation": "try_on", "concurrency": 10.0,
        "referenceColumns": [{"id": "reference-1", "label": "参考图 1"}, {"id": "reference-2", "label": "参考图 2"},
                             {"id": "reference-3", "label": "参考图 3"}], "rows": []}}),
    "script": (920.0, 360.0, "分镜脚本", {"status": "idle", "workflowKind": "script", "storyboard": {
        "rows": [], "visibleColumns": ["shotNumber", "durationSeconds", "videoMotionPrompt", "dialogue", "assets"],
        "referenceNodeIds": []}}),
}


def _merge(left, right):
    out = dict(left or {})
    out.update(right or {})
    return out


def _added_node(op):
    width, height, title = 340.0, 240.0, "Note"
    reg = _NODE_REGISTRY.get((op.get("nodeType") or "").strip().lower())
    if reg:
        width, height, title = reg[0], reg[1], reg[2]
    metadata = {"content": "", "status": "idle"}
    if reg and op.get("metadata") is None:
        metadata = dict(reg[3])
    if op.get("width") is not None:
        width = float(op["width"])
    if op.get("height") is not None:
        height = float(op["height"])
    if op.get("title"):
        title = op["title"]
    position = op.get("position")
    if position is None:
        position = {"x": float(op.get("x") or 0), "y": float(op.get("y") or 0)}
    return {"id": op.get("id") or "", "type": op.get("nodeType") or "", "title": title,
            "position": position, "width": width, "height": height,
            "metadata": _merge(metadata, op.get("metadata"))}


def _result_contains(value, keys, want):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in keys and child == want:
                return True
            if _result_contains(child, keys, want):
                return True
    elif isinstance(value, list):
        for child in value:
            if _result_contains(child, keys, want):
                return True
    return False


def _asset_references(payload_json, res_id):
    try:
        refs = library.collect_owned_references(payload_json)
    except (ValueError, json.JSONDecodeError):
        return False
    return res_id in refs


def _validate_image_history(conn, user_id, before, raw_after, allowed_key, allowed_content):
    if not isinstance(raw_after, list):
        raise AppError(409, "回写历史记录包含未授权资源", reason="conflict")
    allowed_keys = {allowed_key}
    allowed_urls = {allowed_content}
    baseline_pairs = set()

    def record(asset_id, storage_key, content):
        asset_id = (asset_id or "").strip()
        res_id = library.resource_id(storage_key) or library.resource_id(content)
        if asset_id and res_id:
            baseline_pairs.add((asset_id, res_id))

    k = _string_value(before.get("storageKey")).strip()
    if k:
        allowed_keys.add(k)
    u = _string_value(before.get("content")).strip()
    if u:
        allowed_urls.add(u)
    record(_string_value(before.get("assetId")), _string_value(before.get("storageKey")), _string_value(before.get("content")))
    prev_list = before.get("imageHistory")
    if isinstance(prev_list, list):
        for raw_item in prev_list:
            entry = raw_item if isinstance(raw_item, dict) else None
            if entry is None:
                continue
            kk = _string_value(entry.get("storageKey")).strip()
            uu = _string_value(entry.get("content")).strip()
            if kk:
                allowed_keys.add(kk)
            if uu:
                allowed_urls.add(uu)
            record(_string_value(entry.get("assetId")), _string_value(entry.get("storageKey")), _string_value(entry.get("content")))
    to_verify = {}
    for raw_item in raw_after:
        entry = raw_item if isinstance(raw_item, dict) else None
        if entry is None:
            raise AppError(409, "回写历史记录包含未授权资源", reason="conflict")
        kk = _string_value(entry.get("storageKey")).strip()
        uu = _string_value(entry.get("content")).strip()
        if kk == "" and uu == "":
            raise AppError(409, "回写历史记录包含未授权资源", reason="conflict")
        if kk and kk not in allowed_keys:
            raise AppError(409, "回写历史记录包含未授权资源", reason="conflict")
        if uu and uu not in allowed_urls:
            raise AppError(409, "回写历史记录包含未授权资源", reason="conflict")
        entry_asset = _string_value(entry.get("assetId")).strip()
        if entry_asset == "":
            continue
        res_id = library.resource_id(kk) or library.resource_id(uu)
        if res_id == "":
            raise AppError(409, "回写历史记录素材不属于对应资源", reason="conflict")
        if (entry_asset, res_id) in baseline_pairs:
            continue
        to_verify.setdefault(entry_asset, set()).add(res_id)
    if to_verify:
        ph = ",".join("?" * len(to_verify))
        rows = _rows(conn, f"SELECT id, payload_json FROM assets WHERE user_id = ? AND id IN ({ph})",
                     [user_id, *to_verify])
        owned = {r["id"]: r for r in rows}
        for asset_id, res_set in to_verify.items():
            item = owned.get(asset_id)
            if item is None:
                raise AppError(409, "回写历史记录素材不属于对应资源", reason="conflict")
            for res_id in res_set:
                if not _asset_references(item["payload_json"], res_id):
                    raise AppError(409, "回写历史记录素材不属于对应资源", reason="conflict")


def _validate_result_metadata(conn, user_id, run_id, node_id, before, after):
    task_id = _string_value(after.get("taskId")) or _string_value(after.get("generationTaskId"))
    if task_id == "":
        raise AppError(409, "结果回写缺少真实任务", reason="conflict")
    items = _rows(conn, "SELECT * FROM creation_submissions WHERE user_id = ? AND run_id = ? ORDER BY created_at",
                  (user_id, run_id))
    found = False
    for item in items:
        if not item["task_id"] or item["task_id"] != task_id:
            continue
        request = json.loads(item["request_json"]) if item["request_json"] else {}
        if _string_value((request.get("input") or {}).get("nodeId")) == node_id:
            found = True
            break
    if not found:
        raise AppError(409, "任务不属于当前创作节点", reason="conflict")
    task_rows = _rows(conn, "SELECT status, result_json FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                      (task_id, user_id))
    if not task_rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    task = task_rows[0]
    if task["status"] != "succeeded":
        raise AppError(409, "生成任务尚未成功", reason="conflict")
    try:
        result = json.loads(task["result_json"]) if task["result_json"] else None
    except ValueError:
        raise AppError(500, "系统处理失败，请稍后重试", reason="internal")
    storage_key = _string_value(after.get("storageKey"))
    if not storage_key.startswith("resource:") or not _result_contains(result, ["storageKey"], storage_key):
        raise AppError(409, "回写素材不是任务生成资源", reason="conflict")
    res_rows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                     (storage_key[len("resource:"):], user_id))
    if not res_rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    resource = res_rows[0]
    if resource["status"] != "ready":
        raise AppError(409, "任务资源尚未就绪", reason="conflict")
    for key in before:
        if key not in after:
            raise AppError(409, "结果回写不能移除已有字段", reason="conflict")
    for key, value in after.items():
        if value == before.get(key):
            continue
        if key in ("taskId", "generationTaskId"):
            if value != task_id:
                raise AppError(409, "任务引用不匹配", reason="conflict")
        elif key == "status":
            if value != "success":
                raise AppError(409, "结果状态不匹配", reason="conflict")
        elif key == "assetId":
            owned = _rows(conn, "SELECT id, payload_json FROM assets WHERE user_id = ? AND id = ? LIMIT 1",
                          (user_id, _string_value(value)))
            if len(owned) != 1 or not _asset_references(owned[0]["payload_json"], resource["id"]):
                raise AppError(409, "素材记录不属于任务结果资源", reason="conflict")
        elif key == "imageHistory":
            _validate_image_history(conn, user_id, before, value, storage_key,
                                    "/api/resources/" + resource["id"] + "/file")
        elif key in ("content", "storageKey", "naturalWidth", "naturalHeight", "durationMs", "bytes", "mimeType"):
            resource_value = {
                "content": "/api/resources/" + resource["id"] + "/file", "storageKey": storage_key,
                "naturalWidth": float(resource["width"] or 0), "naturalHeight": float(resource["height"] or 0),
                "durationMs": float(resource["duration_ms"] or 0), "bytes": float(resource["size"] or 0),
                "mimeType": resource["mime_type"] or "",
            }
            if value == resource_value[key]:
                continue
            keys = {"content": ["url", "imageUrl", "videoUrl", "content"], "storageKey": ["storageKey"],
                    "naturalWidth": ["width", "naturalWidth"], "naturalHeight": ["height", "naturalHeight"],
                    "durationMs": ["durationMs"], "bytes": ["bytes", "size"], "mimeType": ["mimeType"]}
            if not _result_contains(result, keys[key], value):
                raise AppError(409, "回写资源字段不属于真实任务结果", reason="conflict")
        else:
            raise AppError(409, "结果回写试图修改手工字段", reason="conflict")


def _validate_canvas_diff(conn, user_id, run, before, after, ops):
    baseline_nodes = {}
    if run["approved_canvas_json"]:
        baseline = _parse_document(run["approved_canvas_json"])
        baseline_nodes = _document_objects(baseline.get("nodes"))
    for key, value in before.items():
        if key in ("nodes", "connections", "updatedAt"):
            continue
        if value != after.get(key):
            raise AppError(409, "画布提交修改了方案外内容", reason="conflict")
    for key in after:
        if key not in before and key != "updatedAt":
            raise AppError(409, "画布提交包含方案外字段", reason="conflict")
    old_nodes = _document_objects(before.get("nodes"))
    new_nodes = _document_objects(after.get("nodes"))
    old_edges = _document_objects(before.get("connections"))
    new_edges = _document_objects(after.get("connections"))
    add, updates, edges, approved = {}, {}, {}, set()
    for op in ops:
        kind = op.get("type")
        oid = op.get("id") or ""
        if kind == "add_node":
            add[oid] = op
            approved.add(oid)
        elif kind == "update_node":
            updates.setdefault(oid, []).append(op)
            approved.add(oid)
        elif kind == "connect_nodes":
            edges[oid] = op
    for oid, old in old_nodes.items():
        nxt = new_nodes.get(oid)
        if nxt is None:
            raise AppError(409, "不允许删除已有节点", reason="conflict")
        if old == nxt:
            continue
        expected = dict(old)
        metadata = dict(old.get("metadata") or {})
        for op in updates.get(oid, []):
            baseline = baseline_nodes.get(oid)
            patch = op.get("patch") or {}
            if baseline is not None:
                for key, want in patch.items():
                    if key == "metadata":
                        continue
                    if old.get(key) != baseline.get(key) and old.get(key) != want:
                        raise AppError(409, "节点已被手工编辑，请重新确认修改范围", reason="conflict")
                baseline_meta = baseline.get("metadata") or {}
                patch_meta = patch.get("metadata") or {}
                for key, want in _merge(patch_meta, op.get("metadata")).items():
                    if metadata.get(key) != baseline_meta.get(key) and metadata.get(key) != want:
                        raise AppError(409, "节点内容已被手工编辑，请重新确认", reason="conflict")
            for key, value in patch.items():
                if key == "metadata":
                    metadata = _merge(metadata, value if isinstance(value, dict) else {})
                else:
                    expected[key] = value
            metadata = _merge(metadata, op.get("metadata"))
        expected["metadata"] = metadata
        if expected == nxt:
            continue
        if oid not in approved:
            raise AppError(409, "不能修改方案外节点", reason="conflict")
        actual_meta = nxt.get("metadata") or {}
        without_meta = dict(nxt)
        without_meta["metadata"] = metadata
        if expected != without_meta:
            raise AppError(409, "节点字段超出批准范围", reason="conflict")
        _validate_result_metadata(conn, user_id, run["id"], oid, metadata, actual_meta)
    for oid, node in new_nodes.items():
        if oid in old_nodes:
            continue
        op = add.get(oid)
        if op is None:
            raise AppError(409, "节点未获方案批准", reason="conflict")
        if _added_node(op) != node:
            raise AppError(409, "新增节点参数与批准方案不同", reason="conflict")
    for oid, edge in old_edges.items():
        if edge != new_edges.get(oid):
            raise AppError(409, "不允许修改或删除已有连线", reason="conflict")
    for oid, edge in new_edges.items():
        if oid in old_edges:
            continue
        op = edges.get(oid)
        if op is None:
            raise AppError(409, "连线未获批准", reason="conflict")
        expected = {"id": oid, "fromNodeId": op.get("fromNodeId") or "", "toNodeId": op.get("toNodeId") or ""}
        if op.get("fromHandleId"):
            expected["fromHandleId"] = op["fromHandleId"]
        if op.get("toHandleId"):
            expected["toHandleId"] = op["toHandleId"]
        if (expected != edge or new_nodes.get(op.get("fromNodeId") or "") is None
                or new_nodes.get(op.get("toNodeId") or "") is None):
            raise AppError(409, "连线参数与批准范围不同", reason="conflict")


def _save_canvas_with_history(conn, project, previous):
    before = canvas_projects._canvas_row(conn, project["user_id"], project["id"])
    if before is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    if before["payload_json"] != previous or before["revision"] != project["revision"]:
        raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
    now_dt = datetime.now(timezone.utc)
    project["updated_at"] = canvas_projects._db_ts(now_dt)
    cutoff = now_dt - canvas_projects.HISTORY_INTERVAL
    snapshot, resource_ids = None, []
    if canvas_projects._should_capture(conn, project["id"], before["revision"], cutoff, False):
        snapshot, resource_ids = canvas_projects._build_snapshot(before, project, "automatic")
        if resource_ids:
            resource_ids = canvas_projects._ready_resource_ids(conn, resource_ids)
    history_limit = canvas_projects.HISTORY_LIMIT
    prev_len = len((before["payload_json"] or "").encode("utf-8"))
    if prev_len > (8 << 20):
        history_limit = max(1, min(canvas_projects.HISTORY_LIMIT, (128 << 20) // prev_len))
    try:
        canvas_projects._save_with_snapshot(conn, project, snapshot, resource_ids, [], cutoff, history_limit, False)
    except AppError as e:
        if e.message == canvas_projects.CONFLICT_MSG:
            raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
        raise


def commit_canvas(conn, user_id, run_id, cmd):
    raw = cmd.get("_raw_document")
    if raw is None:
        raise AppError(400, "画布数据格式错误", reason="invalid_argument")
    library.validate_synced_payload(raw.encode("utf-8"), "画布")
    _validate_json(json.loads(raw))
    doc = _parse_document(raw)
    now_dt = datetime.now().astimezone()
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        run = _run_row(conn, user_id, run_id)
        library._validate_owned_resources(conn, user_id, raw)
        _validate_guard(run, cmd, now_dt)
        if run["status"] in ("paused", "cancelled"):
            raise AppError(409, "请先恢复创作任务", reason="conflict")
        if run["approved_at"] is None:
            raise AppError(409, "当前方案尚未批准", reason="conflict")
        proj = _rows(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                     (run["canvas_id"], user_id))
        if not proj:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        project = proj[0]
        before = _parse_document(project["payload_json"] or "")
        if _hash(before) != (cmd.get("expectedSnapshotHash") or ""):
            raise AppError(409, "画布已变化，请重新读取后核对", reason="conflict")
        ops = json.loads(run["approved_operations_json"] or "[]")
        _validate_canvas_diff(conn, user_id, run, before, doc, ops)
        previous = project["payload_json"]
        project["payload_json"] = raw
        delta = len(raw.encode("utf-8")) - len((previous or "").encode("utf-8"))
        library._structured_batch_quota(conn, user_id, "canvas", 0, delta)
        _save_canvas_with_history(conn, project, previous)
        return {"snapshotHash": _hash(doc)}