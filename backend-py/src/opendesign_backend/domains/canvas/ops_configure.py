"""canvas.node.configure / canvas.nodes.configure：媒体节点提示词草稿与生成参数配置，不启动生成。

可写字段表见 _DRAFT_FIELDS（title/content 排除）；_resolve_generation_draft
单点校验（白名单/MaxRunes/count 1..8/枚举数值范围/模型族尺寸/视频分辨率）；批量先全量校验再
一次 CAS 提交（版本只推进一次）。
"""
import json

from .. import providerpreset

from ..canvas import document_commit as canvas_document_commit
from ..operations.errors import (conflict, invalid_arg, not_found, precondition_failed)

_MAX_CONTENT_RUNES = 16000
_MAX_PARAM_RUNES = 256
_NODES_CONFIGURE_MAX = 20

# kind -> {field: (max_runes, is_number)}；prompt 落 metadata.composerContent，其余落 metadata.<name>。
_DRAFT_FIELDS = {
    "image": {"prompt": (_MAX_CONTENT_RUNES, False), "model": (_MAX_PARAM_RUNES, False),
              "size": (_MAX_PARAM_RUNES, False), "quality": (_MAX_PARAM_RUNES, False),
              "transparentBackground": (_MAX_PARAM_RUNES, False), "count": (0, True)},
    "video": {"prompt": (_MAX_CONTENT_RUNES, False), "model": (_MAX_PARAM_RUNES, False),
              "size": (_MAX_PARAM_RUNES, False), "seconds": (_MAX_PARAM_RUNES, False),
              "vquality": (_MAX_PARAM_RUNES, False), "generateAudio": (_MAX_PARAM_RUNES, False),
              "watermark": (_MAX_PARAM_RUNES, False), "videoEditOperation": (_MAX_PARAM_RUNES, False)},
    "audio": {"prompt": (_MAX_CONTENT_RUNES, False), "model": (_MAX_PARAM_RUNES, False),
              "audioVoice": (_MAX_PARAM_RUNES, False), "audioFormat": (_MAX_PARAM_RUNES, False),
              "audioSpeed": (_MAX_PARAM_RUNES, False), "audioPitch": (_MAX_PARAM_RUNES, False),
              "audioVolume": (_MAX_PARAM_RUNES, False), "audioInstructions": (4096, False),
              # 音乐模型（如 ModelScope ACE-Step）要的是歌词与时长，而不是 TTS 的音色语速。
              "audioLyrics": (4096, False), "audioDuration": (_MAX_PARAM_RUNES, False)},
}


def _patch_properties():
    props = {}
    for kind in ("image", "video", "audio"):
        for name, (_max, is_number) in _DRAFT_FIELDS[kind].items():
            prop = {"type": "string", "description": "草稿参数"}
            if is_number:
                prop = {"type": "integer", "description": "图片生成数量"}
            elif name in ("generateAudio", "watermark", "transparentBackground"):
                prop = {"type": "string", "enum": ["true", "false"], "description": "草稿参数"}
            elif name == "model":
                prop = {"type": "string", "description": "从 model.catalog 选择的完整模型键 channelId::modelKey"}
            elif name == "size":
                prop = {"type": "string", "description": "图片尺寸或视频画幅比例。视频从 model.catalog 的 capabilityConfig.video.ratios 选择，例如 16:9。视频分辨率使用 vquality"}
            elif name == "vquality":
                prop = {"type": "string", "description": "视频输出分辨率。从 model.catalog 的 capabilityConfig.video.resolutions 选择，例如 480p、768p、1080p"}
            elif name == "seconds":
                prop = {"type": "string", "description": "视频输出时长，单位秒。从 model.catalog 的 capabilityConfig.video.duration 选择，以字符串传入"}
            elif name == "prompt":
                prop = {"type": "string", "description": "下次生成提示词草稿，不覆盖现有成品"}
            props[name] = prop
    return props


def _decode(params):
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    return args


def _find_node(doc, node_id):
    return next((n for n in doc.get("nodes") or [] if isinstance(n, dict) and n.get("id") == node_id), None)


def _revision(doc):
    rev = doc.get("revision")
    return rev if isinstance(rev, int) and not isinstance(rev, bool) else 0


def _string_params(values):
    return {k: v for k, v in (values or {}).items() if isinstance(v, str)}


def _validate_draft_value(name, value):
    def invalid():
        return invalid_arg("invalid_parameter", name + " 的值无效")
    if name in ("generateAudio", "watermark", "transparentBackground"):
        if value not in ("true", "false"):
            raise invalid()
    elif name in ("seconds", "audioSpeed", "audioPitch", "audioVolume"):
        try:
            number = float(value)
        except ValueError:
            raise invalid()
        if number != number or number in (float("inf"), float("-inf")):
            raise invalid()
        if (name == "seconds" and not (0 < number <= 600)) or \
           (name == "audioSpeed" and not (0.25 <= number <= 4)) or \
           (name == "audioPitch" and not (-12 <= number <= 12)) or \
           (name == "audioVolume" and not (0 <= number <= 2)):
            raise invalid()
    elif name == "audioFormat":
        if value not in ("mp3", "wav", "pcm", "flac", "aac", "opus", "ogg", "m4a"):
            raise invalid()
    elif name == "videoEditOperation":
        if value not in ("text_to_video", "image_to_video", "reference_to_video", "extend", "inpaint",
                         "replace_element", "camera_motion", "style_transfer", "audio_to_video",
                         "compare_versions", "concat", "draft_to_final"):
            raise invalid()
    elif name in ("size", "quality", "vquality", "audioVoice"):
        if not value.strip():
            raise invalid()


def _validate_video_resolution(snapshot_getter, model_key, value):
    from ..model_catalog_ops import agent_model_catalog
    from ..task.capability import _is_automatic_video_resolution, _video_resolution_name_request
    value = (value or "").strip()
    if not value:
        return
    try:
        catalog = agent_model_catalog(snapshot_getter())
    except Exception:
        return
    model = next((m for m in (catalog or {}).get("models") or []
                  if (m.get("modelKey") or "") == model_key), None)
    if model is None:
        return
    video = ((model.get("capabilityConfig") or {}).get("video")) or {}
    resolutions = video.get("resolutions") or []
    if not resolutions:
        return
    if _is_automatic_video_resolution(value):
        return
    if _video_resolution_name_request(video, value):
        return
    raise invalid_arg("invalid_parameter", "当前模型不支持 " + value + " 分辨率，可选 " + "、".join(resolutions))


def _validate_model_generation_parameters(snapshot_getter, kind, model_key, params):
    if kind == "video":
        _validate_video_resolution(snapshot_getter, model_key, params.get("vquality", ""))
        return
    if kind != "image":
        return
    model_name = (model_key or "").strip()
    if "::" in model_name:
        model_name = model_name.rsplit("::", 1)[1].strip()
    family = providerpreset.seedream_family(model_name)
    if not family:
        return
    try:
        providerpreset.resolve_seedream_size(family, params.get("size", ""), params.get("seedreamMode") == "layers")
    except Exception as err:
        raise invalid_arg("invalid_parameter", str(err))


def _resolve_generation_draft(snapshot_getter, kind, raw, base):
    from ..generation.model import resolve_assistant_generation_model
    fields = _DRAFT_FIELDS[kind]
    patch = {}
    for name, value in raw.items():
        if name not in fields or name in ("title", "content"):
            raise invalid_arg("unsupported_field", "该类型不支持参数 " + name)
        max_runes, is_number = fields[name]
        if is_number:
            if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 8):
                raise invalid_arg("invalid_parameter", "count 必须是 1..8 的整数")
            patch[name] = value
            continue
        if not isinstance(value, str) or len(value) > max_runes:
            raise invalid_arg("invalid_parameter", name + " 必须是长度有限的字符串")
        _validate_draft_value(name, value)
        patch[name] = value
    if "model" in patch:
        choice = resolve_assistant_generation_model(snapshot_getter(), kind, patch["model"])
        if choice.get("kindMismatch"):
            raise invalid_arg("generation_model_kind_mismatch", "所选模型不支持该媒体类型")
        if not choice.get("modelKey") or not choice.get("display"):
            raise precondition_failed("generation_model_unavailable", "所选模型当前不可用", None)
        patch["model"] = choice["modelKey"]
        merged = dict(base)
        merged.update(_string_params(patch))
        _validate_model_generation_parameters(snapshot_getter, kind, choice["modelKey"], merged)
    return patch


def _prepare(snapshot_getter, doc, node_id, kind, raw):
    if not node_id or not raw:
        raise invalid_arg("invalid_params", "需要节点、类型和参数")
    if kind not in _DRAFT_FIELDS:
        raise invalid_arg("unsupported_node_kind", "仅媒体生成节点支持参数配置")
    node = _find_node(doc, node_id)
    if node is None:
        raise not_found("node_not_found", "节点不在当前画布")
    if node.get("type") != kind:
        raise invalid_arg("node_kind_mismatch", "参数类型与目标节点不一致")
    base = _string_params(node.get("metadata"))
    patch = _resolve_generation_draft(snapshot_getter, kind, raw, base)
    if "model" not in patch:
        merged = dict(base)
        merged.update(_string_params(patch))
        current_model = ((node.get("metadata") or {}).get("model") or "").strip()
        _validate_model_generation_parameters(snapshot_getter, kind, current_model, merged)
    return patch


def _apply_patch(doc, node_id, patch):
    from datetime import datetime, timezone
    node = _find_node(doc, node_id)
    metadata = node.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        node["metadata"] = metadata
    for key, value in patch.items():
        if key == "prompt":
            metadata["composerContent"] = value
        else:
            metadata[key] = value
    # 保存时给被改节点盖上 updatedAt。
    node["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _batch_error(index, node_id, err):
    label = f"第 {index} 个节点"
    if (node_id or "").strip():
        label += "（" + node_id + "）"
    details = dict(getattr(err, "details", None) or {})
    details["index"] = index
    details["nodeId"] = node_id
    err.message = label + ": " + err.message
    err.details = details
    return err


def op_canvas_node_configure(ctx, params, snapshot_getter):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    kind = args.get("kind")
    expected = args.get("expectedRevision")
    patch_raw = args.get("patch")
    if not canvas_id or not node_id or not isinstance(expected, int) or isinstance(expected, bool) \
            or expected <= 0 or not isinstance(patch_raw, dict) or not patch_raw:
        raise invalid_arg("invalid_params", "需要画布、节点、类型、当前版本和参数")
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    if _revision(doc) != expected:
        raise conflict("revision_conflict", "画布已变化，请重新读取", {"currentRevision": _revision(doc)})
    patch = _prepare(snapshot_getter, doc, node_id, kind, patch_raw)
    _apply_patch(doc, node_id, patch)
    canvas_document_commit.commit_canvas_document(ctx.domain.conn, ctx.user_id, canvas_id, expected, doc)
    after = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    return {"canvasId": canvas_id, "nodeId": node_id, "node": _find_node(after, node_id),
            "draftConfigured": True, "revision": _revision(after)}


def op_canvas_nodes_configure(ctx, params, snapshot_getter):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    expected = args.get("expectedRevision")
    nodes = args.get("nodes")
    if not canvas_id or not isinstance(expected, int) or isinstance(expected, bool) or expected <= 0:
        raise invalid_arg("invalid_params", "需要画布和当前版本")
    if not isinstance(nodes, list) or not (1 <= len(nodes) <= _NODES_CONFIGURE_MAX):
        raise invalid_arg("invalid_batch", f"nodes 必须是 1..{_NODES_CONFIGURE_MAX} 项的数组")
    seen = {}
    for index, node in enumerate(nodes):
        node_id = (node.get("nodeId") or "").strip() if isinstance(node, dict) else ""
        if not node_id:
            raise _batch_error(index + 1, "", invalid_arg("invalid_params", "nodeId 必填"))
        if node_id in seen:
            raise _batch_error(index + 1, node_id,
                               invalid_arg("duplicate_node_id", f"与第 {seen[node_id] + 1} 个节点重复"))
        seen[node_id] = index
        if not isinstance(node.get("patch"), dict) or not node["patch"]:
            raise _batch_error(index + 1, node_id, invalid_arg("invalid_params", "patch 至少要有一个字段"))
    doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    if _revision(doc) != expected:
        raise conflict("revision_conflict", "画布已变化，请重新读取", {"currentRevision": _revision(doc)})
    patches = []
    for index, node in enumerate(nodes):
        try:
            patches.append(_prepare(snapshot_getter, doc, node["nodeId"], node.get("kind"), node["patch"]))
        except Exception as err:
            raise _batch_error(index + 1, node["nodeId"], err)
    for index, node in enumerate(nodes):
        _apply_patch(doc, node["nodeId"], patches[index])
    canvas_document_commit.commit_canvas_document(ctx.domain.conn, ctx.user_id, canvas_id, expected, doc)
    after = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    revision = _revision(after)
    return {"canvasId": canvas_id, "revision": revision,
            "nodes": [{"canvasId": canvas_id, "nodeId": n["nodeId"], "node": _find_node(after, n["nodeId"]),
                       "draftConfigured": True, "revision": revision} for n in nodes]}


def register_canvas_configure_ops(registry, snapshot_getter):
    from ..operations.registry import Op
    props = _patch_properties()
    single = json.dumps({"type": "object", "additionalProperties": False, "properties": {
        "canvasId": {"type": "string"}, "nodeId": {"type": "string"},
        "kind": {"type": "string", "enum": ["image", "video", "audio"]},
        "expectedRevision": {"type": "integer", "minimum": 1},
        "patch": {"type": "object", "minProperties": 1, "additionalProperties": False, "properties": props}},
        "required": ["canvasId", "nodeId", "kind", "expectedRevision", "patch"]}).encode()
    registry.register(Op(id="canvas.node.configure", summary="设置媒体节点的提示词草稿与生成参数；不启动生成",
                         scope="canvas", assistant_canvas=True, replay_safe=True, params=single,
                         handler=lambda ctx, params: op_canvas_node_configure(ctx, params, snapshot_getter)))
    batch = json.dumps({"type": "object", "additionalProperties": False, "properties": {
        "canvasId": {"type": "string"}, "expectedRevision": {"type": "integer", "minimum": 1},
        "nodes": {"type": "array", "minItems": 1, "maxItems": _NODES_CONFIGURE_MAX, "items": {
            "type": "object", "additionalProperties": False, "properties": {
                "nodeId": {"type": "string"}, "kind": {"type": "string", "enum": ["image", "video", "audio"]},
                "patch": {"type": "object", "minProperties": 1, "additionalProperties": False, "properties": props}},
            "required": ["nodeId", "kind", "patch"]}}},
        "required": ["canvasId", "expectedRevision", "nodes"]}).encode()
    registry.register(Op(id="canvas.nodes.configure",
                         summary="一次设置多个媒体节点的提示词草稿与生成参数；全部校验通过后只增加一次画布版本",
                         scope="canvas", external_only=True, replay_safe=True, params=batch,
                         handler=lambda ctx, params: op_canvas_nodes_configure(ctx, params, snapshot_getter)))