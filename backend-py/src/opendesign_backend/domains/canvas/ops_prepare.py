"""canvas.script.prepare：
准备分镜脚本与可选首帧/视频草稿节点（不开始生成）。行校验/参考图/双列布局/标题模板 {n}/
行产出绑定+连线/一次 CAS。边规则（video 无 image 时参考限制、action_board 保留）随后续。
"""
import json
import math
import re
import secrets

from ..canvas import document_commit as canvas_document_commit
from .ops_configure import _DRAFT_FIELDS, _resolve_generation_draft
from .storyboard import _build_row, _find_node
from ..operations.errors import conflict, invalid_arg, not_found

_GAP = 60.0
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:xX*]\s*(\d+(?:\.\d+)?)\s*$")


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


def _nodes(doc):
    return [n for n in doc.get("nodes") or [] if isinstance(n, dict)]


def _draft_size(patch):
    ratio = 16.0 / 9
    size = patch.get("size")
    if isinstance(size, str):
        m = _SIZE_RE.match(size.strip())
        if m:
            w, h = float(m.group(1)), float(m.group(2))
            if w > 0 and h > 0 and 0.25 <= w / h <= 4:
                ratio = w / h
        elif "竖" in size or "portrait" in size or "9:16" in size:
            ratio = 9.0 / 16
        elif "square" in size or "1:1" in size:
            ratio = 1
    width, height = 720.0, 720.0 / ratio
    if ratio < 720.0 / 405:
        width, height = 405 * ratio, 405
    scale = max(1, max(420 / width, 236 / height))
    return width * scale, height * scale


def _shot_number(row):
    v = row.get("shotNumber")
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _draft_title(template, row, label):
    if not template:
        return f"镜头 {_shot_number(row)} · {label}"
    return template.replace("{n}", str(_shot_number(row)))


def _new_node_id():
    return "node-" + secrets.token_hex(4) + "-" + secrets.token_hex(5)


def _new_edge_id():
    return "edge-" + secrets.token_hex(4) + "-" + secrets.token_hex(4)


def _row_id(row):
    return row.get("id") or ""


def _find_row(rows, row_id):
    return next((r for r in rows if isinstance(r, dict) and r.get("id") == row_id), None)


def _references(doc, storyboard, row, script_id, explicit):
    refs, seen = [], set()

    def add(v):
        if isinstance(v, str) and v and v != script_id and v not in seen:
            seen.add(v)
            refs.append(v)
    for v in explicit:
        add(v)
    for v in storyboard.get("referenceNodeIds") or []:
        add(v)
    for b in row.get("assetBindings") or []:
        if isinstance(b, dict):
            add(b.get("nodeId"))
    return refs


def _bind_row_output(doc, script_id, row, field, kind, target_id):
    created, deleted = [], []
    if target_id:
        target = _find_node(doc, target_id)
        if target is None:
            raise not_found("node_not_in_canvas", f"{field} 指向的节点不在这个画布: {target_id}")
        if target.get("type") != kind:
            raise invalid_arg("node_kind_mismatch", f"{field} 只能绑定 {kind} 节点")
        row[field] = target_id
    else:
        row.pop(field, None)
    row_id = _row_id(row)
    kept, linked = [], False
    for edge in doc.get("connections") or []:
        if isinstance(edge, dict) and edge.get("relation") == "storyboard-output" \
                and edge.get("fromNodeId") == script_id and edge.get("storyboardRowId") == row_id:
            to = edge.get("toNodeId")
            if target_id and to == target_id and not linked:
                linked = True
            else:
                target = _find_node(doc, to)
                if target is not None and target.get("type") == kind:
                    deleted.append(edge.get("id"))
                    continue
        kept.append(edge)
    if target_id and not linked:
        eid = _new_edge_id()
        kept.append({"id": eid, "fromNodeId": script_id, "toNodeId": target_id,
                     "fromHandleId": "row:" + row_id, "relation": "storyboard-output",
                     "storyboardRowId": row_id})
        created.append(eid)
    doc["connections"] = kept
    return created, deleted


def op_canvas_script_prepare(ctx, params, snapshot_getter):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    expected = args.get("expectedRevision")
    row_ids = args.get("rowIds") or []
    ref_ids = args.get("referenceNodeIds") or []
    script = args.get("script")
    if not canvas_id or not isinstance(expected, int) or isinstance(expected, bool) or expected <= 0 \
            or (script is None and not node_id):
        raise invalid_arg("invalid_params", "需要画布、分镜节点和当前版本")
    if script is not None and (node_id or row_ids or not (script.get("title") or "").strip()
                               or not (1 <= len(script.get("rows") or []) <= 8)):
        raise invalid_arg("invalid_params", "新分镜需要名称和1至8行正文，不能同时指定已有分镜")
    image_raw, video_raw = args.get("image"), args.get("video")
    image_title, video_title = "", ""
    image_patch, video_patch = {}, {}
    for kind, raw, target in (("image", image_raw, "image"), ("video", video_raw, "video")):
        if raw is None:
            continue
        if not isinstance(raw, dict) or not (raw.get("model") or "").strip():
            raise invalid_arg("invalid_parameter", "请选择明确的生成模型")
        for forbidden in ("prompt", "seconds", "count"):
            if forbidden in raw:
                raise invalid_arg("invalid_parameter", {"prompt": "分镜提示词请填写在对应分镜行",
                                                        "seconds": "视频时长请修改对应分镜行",
                                                        "count": "每个分镜创建一张首帧"}[forbidden])
        if kind == "video" and "generateAudio" not in raw:
            raise invalid_arg("invalid_parameter", "请根据作品需要明确选择是否生成声音")
        raw = dict(raw)
        if "title" in raw:
            title = raw.pop("title")
            if not isinstance(title, str):
                raise invalid_arg("invalid_parameter", "草稿标题必须是字符串")
            title = title.strip()
            if title and "{n}" not in title:
                raise invalid_arg("invalid_parameter", "草稿标题模板必须包含 {n} 以代表镜号，例如「镜 {n} 首帧」")
            if len(title) > 40:
                raise invalid_arg("invalid_parameter", "草稿标题模板最多 40 个字")
            if kind == "image":
                image_title = title
            else:
                video_title = title
        patch = _resolve_generation_draft(snapshot_getter, kind, raw, {})
        if kind == "image":
            image_patch = patch
        else:
            video_patch = patch
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    if _revision(doc) != expected:
        raise conflict("revision_conflict", "画布已变化，请重新读取", {"currentRevision": _revision(doc)})
    created, created_edges, shots = [], [], []
    if script is None:
        node = _find_node(doc, node_id)
        if node is None or node.get("type") != "script":
            raise not_found("node_not_found", "节点不在当前画布")
        metadata = node.get("metadata") or {}
        storyboard = metadata.get("storyboard") or {}
        rows = list(storyboard.get("rows") or [])
    else:
        if len(row_ids) > 0 or len(script.get("rows") or []) > 8:
            raise invalid_arg("invalid_params", "新分镜与已有分镜请选择一种")
        node_id = _new_node_id()
        metadata = {"storyboard": {"rows": []}}
        doc.setdefault("nodes", []).append({"id": node_id, "type": "script",
                                            "title": script["title"].strip(), "metadata": metadata,
                                            "position": {"x": 0, "y": 0}})
        created.append({"id": node_id, "title": script["title"].strip(), "type": "script"})
        storyboard = metadata["storyboard"]
        rows = []
        for i, draft in enumerate(script["rows"]):
            row = _build_row(i + 1, draft)
            if not (row.get("plotDescription") or "").strip() and (row.get("imageGenerationPrompt") or "").strip():
                row["plotDescription"] = row["imageGenerationPrompt"].strip()
            rows.append(row)
            row_ids = row_ids + [_row_id(row)]
    if not (1 <= len(row_ids) <= 8) or len(ref_ids) > 4 or (script is None and not image_patch and not video_patch):
        raise invalid_arg("invalid_params", "请选择 1..8 个分镜及图片或视频参数，参考图片最多 4 张")
    if not image_patch and ref_ids:
        raise invalid_arg("invalid_params", "角色或风格参考用于首帧图片；视频沿用各分镜自己的首帧")
    seen_ref = set()
    for rid in ref_ids:
        if rid in seen_ref:
            raise invalid_arg("invalid_params", "参考图片重复: " + rid)
        seen_ref.add(rid)
        ref = _find_node(doc, rid)
        if ref is None or ref.get("type") != "image":
            raise invalid_arg("invalid_params", "参考图片不在当前画布: " + rid)
    seen, row_refs = set(), {}
    for rid in row_ids:
        row = _find_row(rows, rid)
        if row is None or rid in seen:
            raise invalid_arg("invalid_params", "分镜不存在或重复: " + rid)
        seen.add(rid)
        row_refs[rid] = _references(doc, storyboard, row, node_id, ref_ids)
        if video_patch:
            seconds = row.get("durationSeconds")
            if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not (1 <= seconds <= 60):
                raise invalid_arg("invalid_params", "请先填写有效的分镜时长")
        for kind, patch, prompt_field in (("image", image_patch, "imageGenerationPrompt"),
                                          ("video", video_patch, "videoMotionPrompt")):
            if not patch:
                continue
            if (row.get(kind + "NodeId") or "").strip():
                raise invalid_arg("invalid_params", f"分镜已有{kind}节点，请修改原节点而不是重复创建")
            if kind == "image" and not (row.get(prompt_field) or "").strip() and (row.get("plotDescription") or "").strip():
                row[prompt_field] = row["plotDescription"].strip()
            if not (row.get(prompt_field) or "").strip():
                raise invalid_arg("invalid_params", f"分镜缺少{prompt_field}")
    x = 120.0
    for node in _nodes(doc):
        pos = node.get("position") or {}
        left = pos.get("x") or 0
        width = node.get("width") or 0
        if width <= 0:
            width = 420
        right = left + width + _GAP
        if right > x:
            x = right
    iw, ih = _draft_size(image_patch)
    vw, vh = _draft_size(video_patch)
    stride = max(ih, vh) + 80
    for rid in row_ids:
        row = _find_row(rows, rid)
        shot = {"rowId": rid}
        shot_image = (row.get("imageNodeId") or "").strip()
        for kind, patch, prompt_field, label in (("image", image_patch, "imageGenerationPrompt", "首帧"),
                                                 ("video", video_patch, "videoMotionPrompt", "视频")):
            if not patch:
                continue
            prompt = row.get(prompt_field) or ""
            metadata = {"content": "", "prompt": prompt, "composerContent": prompt, "status": "idle",
                        "workflowKind": "shot", "shotIndex": row.get("shotNumber")}
            created_id = _new_node_id()
            template = image_title if kind == "image" else video_title
            title = _draft_title(template, row, label)
            left, width, height = x, iw, ih
            if kind == "video":
                left, width, height = x + iw + 80, vw, vh
            node = {"id": created_id, "type": kind, "title": title, "metadata": metadata,
                    "position": {"x": left, "y": 160 + len(shots) * stride}, "width": width, "height": height}
            for name, value in patch.items():
                if name in ("title", "content", "prompt"):
                    raise invalid_arg("invalid_params", "生成参数不能覆盖分镜提示词或名称")
                if name not in _DRAFT_FIELDS[kind]:
                    raise invalid_arg("invalid_params", "不支持的生成参数: " + name)
                metadata[name] = value
            if kind == "video":
                metadata["seconds"] = str(row.get("durationSeconds"))
                metadata["videoEditOperation"] = "image_to_video" if shot_image else "text_to_video"
                if shot_image:
                    metadata["videoStartFrameNodeId"] = shot_image
            else:
                metadata["count"] = 1
            doc.setdefault("nodes", []).append(node)
            created.append({"id": created_id, "title": title, "type": kind})
            edges, _deleted = _bind_row_output(doc, node_id, row, kind + "NodeId", kind, created_id)
            created_edges += edges
            if kind == "image":
                shot_image = created_id
                shot["imageNodeId"] = created_id
                for ref in row_refs[rid]:
                    eid = _new_edge_id()
                    doc.setdefault("connections", []).append(
                        {"id": eid, "fromNodeId": ref, "toNodeId": created_id,
                         "relation": "storyboard-asset-reference", "storyboardRowId": rid})
                    created_edges.append(eid)
            else:
                shot["videoNodeId"] = created_id
                if shot_image:
                    eid = _new_edge_id()
                    doc.setdefault("connections", []).append(
                        {"id": eid, "fromNodeId": shot_image, "toNodeId": created_id,
                         "relation": "storyboard-asset-reference", "storyboardRowId": rid})
                    created_edges.append(eid)
        shots.append(shot)
    storyboard["rows"] = rows
    canvas_document_commit.commit_canvas_document(ctx.domain.conn, ctx.user_id, canvas_id, expected, doc)
    after = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    return {"canvasId": canvas_id, "nodeId": node_id, "created": created,
            "createdEdgeIds": created_edges, "shots": shots, "revision": _revision(after)}


def register_canvas_script_prepare_op(registry, snapshot_getter):
    from ..operations.registry import Op
    from .ops_configure import _patch_properties
    props = _patch_properties()
    params = json.dumps({"type": "object", "additionalProperties": False, "properties": {
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "expectedRevision": {"type": "integer", "minimum": 1},
        "rowIds": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "string"}},
        "script": {"type": "object", "additionalProperties": False, "required": ["title", "rows"],
                   "properties": {"title": {"type": "string", "minLength": 1},
                                  "rows": {"type": "array", "minItems": 1, "maxItems": 8,
                                           "items": {"type": "object", "properties": props}}}},
        "referenceNodeIds": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
        "image": {"type": "object", "properties": {"model": {"type": "string"}, "size": {"type": "string"},
                                                   "title": {"type": "string", "maxLength": 40}},
                  "required": ["model"]},
        "video": {"type": "object", "properties": {"model": {"type": "string"}, "size": {"type": "string"},
                                                   "generateAudio": {"type": "string", "enum": ["true", "false"]},
                                                   "title": {"type": "string", "maxLength": 40}},
                  "required": ["model", "generateAudio"]}},
        "required": ["canvasId", "expectedRevision"]}).encode()
    registry.register(Op(id="canvas.script.prepare", summary="准备分镜脚本与可选首帧/视频草稿（不开始生成）",
                         scope="canvas", assistant_canvas=True, replay_safe=True, params=params,
                         handler=lambda ctx, params: op_canvas_script_prepare(ctx, params, snapshot_getter)))