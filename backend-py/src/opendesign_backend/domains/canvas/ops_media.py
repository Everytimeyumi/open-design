"""canvas.timeline.render：
免费本地渲染已保存的时间线。校验画布 revision → 收集授权素材源 → editing.Compile → 创建本地
timeline_render 任务（clientOperationId assistant-render:<opId>），不扣费。
"""
import json

from .. import timeline_tasks
from .ops_bind import referenced_media_resource_ids
from ..operations.errors import (conflict, invalid_arg, permission_denied, precondition_failed)
from ..timeline_render_plan import KIND_SUBTITLE, _media_resource_id, compile_plan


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


def _collect_ids(value, ids):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "resourceId" and isinstance(item, str) and item.strip():
                ids.add(item.strip())
            if key in ("storageKey", "content") and isinstance(item, str):
                from .ops_bind import _resource_id
                rid = _resource_id(item)
                if rid:
                    ids.add(rid)
            _collect_ids(item, ids)
    elif isinstance(value, list):
        for item in value:
            _collect_ids(item, ids)


def _timeline_sources(conn, user_id, doc, project):
    from .projects import _rows
    nodes = {}
    allowed = set()
    asset_for_resource = {}
    for node in doc.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if node.get("id"):
            nodes[node["id"]] = node
        _collect_ids(node, allowed)
        metadata = node.get("metadata")
        if isinstance(metadata, dict) and (metadata.get("assetId") or "").strip():
            ids = set()
            _collect_ids(node, ids)
            for rid in ids:
                asset_for_resource[rid] = metadata["assetId"]
    previous = doc.get("timeline")
    if isinstance(previous, dict):
        for clip in previous.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            rid, direct = _media_resource_id(clip)
            if direct:
                allowed.add(rid)
                dm = clip.get("directMedia") or {}
                if (dm.get("assetId") or "").strip():
                    asset_for_resource[rid] = dm["assetId"]
    sources = []
    seen = set()
    for clip in project.get("clips") or []:
        if not isinstance(clip, dict) or clip.get("kind") == KIND_SUBTITLE:
            continue
        resource_id, direct = _media_resource_id(clip)
        if isinstance(clip.get("directMedia"), dict) and not direct:
            raise permission_denied("timeline_source_not_authorized", "时间线只接受已关联的资源引用")
        node_id = (clip.get("nodeId") or "").strip()
        if node_id:
            node = nodes.get(node_id)
            if node is None:
                raise permission_denied("node_not_in_canvas", "时间线节点不属于当前画布")
            ids = set()
            _collect_ids(node, ids)
            if direct:
                if resource_id not in ids:
                    raise permission_denied("timeline_source_not_authorized", "节点与时间线资源不一致")
            else:
                if len(ids) != 1:
                    raise invalid_arg("timeline_resource_required", "时间线节点须明确关联一个资源")
                resource_id = next(iter(ids))
        elif not direct:
            raise invalid_arg("timeline_resource_required", "时间线片段需要节点或资源引用")
        if resource_id not in allowed:
            raise permission_denied("timeline_source_not_authorized", "不能在时间线中加入未关联的资源")
        rows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                     (resource_id, user_id))
        if not rows or rows[0]["status"] != "ready":
            raise precondition_failed("timeline_source_not_ready", "时间线素材尚未就绪", None)
        resource = rows[0]
        asset_id = asset_for_resource.get(resource_id, "")
        if not asset_id:
            raise precondition_failed("timeline_asset_not_linked", "素材尚未关联素材库，请先同步", None)
        asset_rows = _rows(conn, "SELECT id, payload_json FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                           (asset_id, user_id))
        if not asset_rows:
            raise permission_denied("timeline_asset_not_owned", "素材不属于当前工作区")
        if resource_id not in referenced_media_resource_ids(asset_rows[0]["payload_json"]):
            raise permission_denied("timeline_asset_not_linked", "素材与资源引用不一致")
        mime = (resource["mime_type"] or "").lower()
        kind = "video" if mime.startswith("video/") else "audio" if mime.startswith("audio/") \
            else "image" if mime.startswith("image/") else ""
        clip_kind = clip.get("kind")
        if not kind or (clip_kind != kind and not (clip_kind == "audio" and kind == "video")):
            raise invalid_arg("timeline_source_kind", "时间线片段与素材类型不匹配")
        clip["directMedia"] = {"id": resource_id, "assetId": asset_id, "kind": kind,
                               "storageKey": "resource:" + resource_id}
        for sid in (node_id, resource_id, "resource:" + resource_id):
            if sid and sid not in seen:
                sources.append({"id": sid, "kind": kind, "durationMs": resource["duration_ms"] or 0})
                seen.add(sid)
    return sources


def op_canvas_timeline_render(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    expected = args.get("expectedRevision")
    options = args.get("options") or {}
    if not canvas_id or not isinstance(expected, int) or isinstance(expected, bool) or expected < 0 \
            or not (ctx.operation_id or "").strip():
        raise invalid_arg("invalid_params", "canvasId、expectedRevision 和稳定操作标识必填")
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    if _revision(doc) != expected:
        raise conflict("revision_conflict", "画布已经变化，请重新读取",
                       {"currentRevision": _revision(doc), "expectedRevision": expected,
                        "modifiedNodeIds": [], "modifiedNodes": []})
    timeline = doc.get("timeline")
    if not isinstance(timeline, dict):
        raise invalid_arg("invalid_timeline", "画布中没有有效时间线")
    sources = _timeline_sources(ctx.domain.conn, ctx.user_id, doc, timeline)
    try:
        compile_plan(timeline, sources, options)
    except Exception as err:
        raise invalid_arg("invalid_timeline", str(err))
    task = timeline_tasks.create_render_task(
        ctx.domain.conn, ctx.user_id,
        {"projectId": canvas_id, "timeline": timeline, "options": options,
         "clientOperationId": "assistant-render:" + ctx.operation_id})
    return {"canvasId": canvas_id, "taskId": task["id"], "status": task["status"],
            "local": True, "charged": False, "sourceRevision": expected}


def register_canvas_render_op(registry):
    from ..operations.registry import Op
    registry.register(Op(id="canvas.timeline.render", summary="免费本地渲染已保存的时间线",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"expectedRevision":{"type":"integer","minimum":0},"options":{"type":"object","properties":{"width":{"type":"integer"},"height":{"type":"integer"},"fps":{"type":"integer"},"sampleRate":{"type":"integer"},"burnSubtitles":{"type":"boolean"}}}},"required":["canvasId","expectedRevision"]}',
                         handler=op_canvas_timeline_render))


def _collect_storage_keys(value, keys):
    if isinstance(value, dict):
        if (value.get("drawingId") or "").strip():
            raise precondition_failed("project_export_source_unavailable",
                                      "画板文件仅保存在浏览器中，请从画布导出完整工程", None)
        key = (value.get("storageKey") or "").strip()
        if key:
            if not key.startswith("resource:") or not key[len("resource:"):].strip():
                raise precondition_failed("project_export_source_unavailable",
                                          "工程含尚未保存的本地素材，请先完成素材保存", None)
            keys.add(key)
        for child in value.values():
            _collect_storage_keys(child, keys)
    elif isinstance(value, list):
        for child in value:
            _collect_storage_keys(child, keys)


def _write_project_archive(conn, user_id, data_dir, doc):
    """写出工程归档 zip：素材落盘 projects/0/files/%04d<ext>，并生成 projects.json manifest。"""
    import io
    import mimetypes
    import zipfile
    from datetime import datetime, timezone
    from .. import resources
    from .projects import _rows
    if not (doc.get("id") or "").strip():
        raise precondition_failed("project_export_source_unavailable", "画布缺少身份", None)
    keys = set()
    _collect_storage_keys(doc, keys)
    buffer = io.BytesIO()
    files = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as writer:
        for index, key in enumerate(sorted(keys)):
            rid = key[len("resource:"):]
            rows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                         (rid, user_id))
            if not rows or rows[0]["status"] != "ready":
                raise precondition_failed("project_export_source_unavailable", "工程素材尚未就绪", None)
            resource = rows[0]
            if resource["provider"] != "local":
                raise precondition_failed("project_export_source_unavailable", "资源不在本地存储中", None)
            path = resources._blob_path(data_dir, resource["object_key"])
            with open(path, "rb") as fh:
                body = fh.read()
            if not body:
                raise precondition_failed("project_export_source_unavailable", "工程素材尚未就绪", None)
            ext = (mimetypes.guess_extension(resource["mime_type"] or "") or ".bin")
            name = f"projects/0/files/{index:04d}{ext}"
            writer.writestr(name, body)
            files.append({"storageKey": key, "path": name, "mimeType": resource["mime_type"],
                          "bytes": len(body)})
        doc = dict(doc)
        doc.pop("remoteContentHash", None)
        doc.pop("folderId", None)
        manifest = {"app": "infinite-canvas", "version": 4,
                    "exportedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "projects": [{"project": doc, "files": files}]}
        writer.writestr("projects.json", json.dumps(manifest, ensure_ascii=False) + "\n")
    return buffer.getvalue()


def op_canvas_project_export(ctx, params, data_dir):
    from ..uploads import UploadService
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    expected = args.get("expectedRevision")
    if not canvas_id or not isinstance(expected, int) or isinstance(expected, bool) or expected < 0 \
            or not (ctx.operation_id or "").strip():
        raise invalid_arg("invalid_params", "canvasId、expectedRevision 和稳定操作标识必填")
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    if _revision(doc) != expected:
        raise conflict("revision_conflict", "画布已变化，请重新读取",
                       {"currentRevision": _revision(doc), "expectedRevision": expected,
                        "modifiedNodeIds": [], "modifiedNodes": []})
    archive = _write_project_archive(ctx.domain.conn, ctx.user_id, data_dir, doc)
    import io
    service = UploadService(ctx.domain.conn, data_dir)
    resource = service.upload_multipart(ctx.user_id, io.BytesIO(archive), "OpenDesign-project.zip",
                                        len(archive), "application/zip", "file", 0, 0, 0,
                                        "project-export:" + ctx.operation_id)
    name = "".join("_" if (ch in '/\\:*?"<>|' or ord(ch) < 32) else ch
                   for ch in (doc.get("title") or "").strip())
    if not name:
        name = "OpenDesign工程"
    return {"canvasId": canvas_id, "sourceRevision": expected, "resourceId": resource["id"],
            "storageKey": "resource:" + resource["id"], "fileName": name + ".zip",
            "mimeType": resource["mime_type"], "bytes": resource["size"],
            "local": True, "charged": False, "editable": True}


def register_canvas_export_op(registry, data_dir):
    from ..operations.registry import Op
    registry.register(Op(id="canvas.project.export", summary="免费导出可编辑工程 ZIP",
                         scope="canvas", assistant_canvas=True, replay_safe=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"expectedRevision":{"type":"integer","minimum":0}},"required":["canvasId","expectedRevision"]}',
                         handler=lambda ctx, params: op_canvas_project_export(ctx, params, data_dir)))