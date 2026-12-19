"""画布工作流编译引擎：工作流编译、节点绑定解析与合法性校验。

私有配方 Recipe/Binding 直接用属性名当 JSON 键（不做别名映射），因此 cipher 明文字节的
比对依赖键名稳定；RecipeRequest 则走显式别名映射。
cipher = 用 localcrypto(.settings-key) 加密 RecipesByNode 的序列化结果。
"""
import json
import math
import re

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from .. import localcrypto
from ..operations import Struct, encode_struct

_OPENDESIGN_CHANNEL = "opendesign"
_CREDENTIAL_REF = "opendesign"
_DESCRIBE_PROMPT = "请根据参考图片反推一段适合用于 AI 生图的提示词。只输出提示词正文，不要解释。覆盖主体、构图、风格、光线、色彩、材质、镜头和氛围。"
_MENTION_RE = re.compile(r"@\[node:([^\]\s]+)\]")
# 官方算力通道已下线：托管渠道不再是任何步骤的执行路径。
RETIRED_MANAGED_MSG = "官方算力通道已下线，请改用你自己的模型渠道"


def _bad(msg):
    return AppError(400, msg, reason="invalid_argument")


def _s(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        from ..modelconfig import _fmt_sprint
        return _fmt_sprint(v).strip()
    return str(v).strip()


def is_managed_channel(channel_id, credential_ref, _base=""):
    """这个渠道是不是已下线的官方算力通道。"""
    return (credential_ref or "").strip() == _CREDENTIAL_REF or (channel_id or "").strip() == _OPENDESIGN_CHANNEL


def is_official_workflow_channel(channel_id):
    return channel_id == "@opendesign"


def parse_model_option(option):
    """把 "渠道::模型" 拆成 (渠道, 模型)。"""
    text = (option or "").strip()
    idx = text.find("::")
    if idx < 0:
        return "", ""
    return text[:idx].strip(), text[idx + 2:].strip()


def parse_local_channel_models(snapshot):
    if not isinstance(snapshot, dict):
        return []
    out = []
    for channel in snapshot.get("channels") or []:
        if not isinstance(channel, dict) or not (channel.get("id") or "").strip():
            continue
        enabled = channel.get("enabled") is None or bool(channel.get("enabled"))
        scope = (channel.get("scope") or "").strip()
        profiles = {}
        for profile in channel.get("modelProfiles") or []:
            if not isinstance(profile, dict):
                continue
            item = {"ChannelID": channel["id"], "ChannelScope": scope, "BaseURL": channel.get("baseUrl") or "",
                    "Enabled": enabled, "Model": profile.get("model") or "",
                    "DisplayName": (profile.get("displayName") or "").strip(),
                    "Capability": profile.get("capability") or "", "Protocol": profile.get("protocol") or "",
                    "CapabilityConfig": profile.get("capabilityConfig")}
            profiles[item["Model"]] = item
        for name in channel.get("models") or []:
            item = dict(profiles.get(name) or {})
            item.update({"ChannelID": channel["id"], "ChannelScope": scope,
                         "BaseURL": channel.get("baseUrl") or "", "Enabled": enabled, "Model": name})
            if not item.get("DisplayName"):
                item["DisplayName"] = name
            out.append(item)
    return out


def reference_id(v):
    m = v if isinstance(v, dict) else {}
    for key in ("resourceId", "storageKey", "url", "dataUrl", "id"):
        raw = m.get(key)
        raw = raw if isinstance(raw, str) else ""
        if raw.startswith("resource:"):
            return raw[len("resource:"):]
        from ..library import resource_id as _rid
        rid = _rid(raw)
        if rid:
            return rid
        if key == "resourceId" and raw:
            return raw
    return ""


def reference_ids(value):
    ids = set()

    def visit(v):
        if isinstance(v, dict):
            rid = reference_id(v)
            if rid:
                ids.add(rid)
            for child in v.values():
                visit(child)
        elif isinstance(v, list):
            for child in v:
                visit(child)
    visit(value)
    return ids


def media_field(kind):
    return {"image": "referenceImages", "video": "referenceVideos", "audio": "referenceAudios"}.get(kind, "")


def prompt_binding(field):
    return field in ("prompt", "promptMention")


def node_mention_token(nid):
    return "@[node:" + nid + "]"


def _operation_by_id(oid):
    from .workflows import operations
    for op in operations():
        if op["id"] == oid:
            return op
    return {}


def _op_number(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return 0.0


def validate_media_config(n):
    cfg = n.get("config") or {}
    oid = n.get("operationId") or ""
    if oid in ("image.crop", "video.crop"):
        x, y, w, h = (_op_number(cfg.get(k)) for k in ("x", "y", "width", "height"))
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1.000001 or y + h > 1.000001:
            return _bad("裁切区域必须在 0 到 1 的画面比例内")
    elif oid == "image.resize":
        value = _op_number(cfg.get("longEdge"))
        if value < 16 or value > 4096 or math.trunc(value) != value:
            return _bad("图片长边需为 16 到 4096 的整数")
        if "algorithm" in cfg and cfg["algorithm"] not in ("high", "bilinear", "nearest"):
            return _bad("不支持的图片插值算法")
    elif oid == "video.frame":
        value = _op_number(cfg.get("seconds"))
        if value < 0 or value > 43200:
            return _bad("截帧时间无效")
    return None


def upscale_request(n):
    """AI 超分节点的请求：模型来自用户自己的渠道（渠道::模型），不再有官方算力与官方模型名。"""
    cfg = n.get("config") or {}
    channel, model = parse_model_option(_s(cfg.get("modelOption")))
    if channel == "" or model == "":
        return _bad("请选择超分模型")
    scale = _op_number(cfg.get("scale"))
    if math.isnan(scale) or math.isinf(scale) or scale < 1 or scale > 4 or math.trunc(scale) != scale:
        return _bad("请选择 1–4 倍整数倍率")
    fmt = _s(cfg.get("outputFormat"))
    if fmt != "" and fmt not in ("png", "jpeg", "mp4"):
        return _bad("超分输出格式无效")
    return {"ResourceID": "workflow-input", "ChannelID": channel, "Model": model,
            "Scale": scale, "OutputFormat": fmt}


def validate_operation(n):
    op = _operation_by_id(n.get("operationId") or "")
    if not op.get("id") or n.get("operationVersion") != op.get("version") or n.get("mediaType") != op.get("outputType"):
        return _bad(f"节点 {n.get('id')} 的操作版本或输出类型无效")
    cfg = n.get("config") or {}
    if (op["id"].startswith("generate.") and not n.get("sourceTaskId")
            and (cfg.get("modelOption") is None or not _s(cfg.get("modelOption")))):
        return _bad(f"节点 {n.get('id')} 请选择生成模型")
    for key, value in cfg.items():
        found = False
        for f in op.get("fields") or []:
            if f["key"] == key:
                found = True
                if f["type"] == "number":
                    if not isinstance(value, (int, float)) or isinstance(value, bool) or math.isnan(value) or math.isinf(value):
                        return _bad(f"节点 {n.get('id')} 参数 {key} 必须为数字")
                elif not isinstance(value, str):
                    return _bad(f"节点 {n.get('id')} 参数 {key} 必须为文本")
        if not found:
            return _bad(f"节点 {n.get('id')} 不支持参数 {key}")
    if op["id"] == "video.trim":
        start, end = _op_number(cfg.get("startSeconds")), _op_number(cfg.get("endSeconds"))
        if start < 0 or end <= start:
            return _bad(f"节点 {n.get('id')} 裁剪结束时间必须大于开始时间")
    if op["id"].endswith(".ai-upscale"):
        return upscale_request(n) if isinstance(upscale_request(n), AppError) else None
    if op["id"] == "image.describe" and not _s(cfg.get("modelOption")):
        return _bad("请选择支持识图的文本模型")
    return validate_media_config(n)


def validate_port(from_n, to_n, e, edges):
    if e.get("fromPort") != "output" or (e.get("order") or 0) < 0:
        return _bad(f"节点 {from_n.get('id')} 的输出端口或顺序无效")
    for p in _operation_by_id(to_n.get("operationId") or "").get("inputs") or []:
        if e.get("toPort") == p["id"]:
            if from_n.get("mediaType") != p["mediaType"]:
                return _bad(f"节点 {to_n.get('id')} 端口 {p['id']} 素材类型不匹配")
            for other in edges:
                if (other.get("toNodeId") == e.get("toNodeId") and other.get("toPort") == e.get("toPort") and other != e
                        and (not p["multiple"] or other.get("order") == e.get("order"))):
                    return _bad(f"节点 {to_n.get('id')} 端口 {p['id']} 的槽位重复")
            return None
    return _bad(f"节点 {to_n.get('id')} 的输入端口 {e.get('toPort')} 无效")


def validate(d):
    if d.get("version") != 1 or not (1 <= len(d.get("nodes") or []) <= 100) or len(d.get("edges") or []) > 500:
        return None, _bad("工作流需要 1–100 个节点，且必须使用版本 1")
    nodes, incoming, outgoing = {}, {}, {}
    execution = 0
    for n in d.get("nodes") or []:
        if n.get("role") != "operation" and len(n.get("config") or {}) > 0:
            return None, _bad(f"节点 {n.get('id')} 不支持操作参数")
        if not (n.get("title") or "").strip():
            return None, _bad(f"节点 {n.get('id')} 名称不能为空")
        if n.get("role") == "constant" and n.get("mediaType") == "text" and not (n.get("text") or "").strip():
            return None, _bad(f"固定文本节点 {n.get('id')} 内容不能为空")
        nid = n.get("id") or ""
        if not nid.strip() or len(nid) > 128:
            return None, _bad("节点 ID 无效")
        if nid in nodes:
            return None, _bad(f"节点 ID 重复：{nid}")
        if n.get("mediaType") not in ("image", "video", "audio", "text"):
            return None, _bad(f"节点 {n.get('title')} 的素材类型不支持")
        role = n.get("role")
        if role in ("input", "constant"):
            pass
        elif role == "generation":
            execution += 1
            if not n.get("sourceTaskId"):
                return None, _bad(f"节点 {n.get('title')} 缺少已成功执行的原任务，请先手动生成一次")
        elif role == "depth":
            execution += 1
            if n.get("mediaType") != "video":
                return None, _bad("深度步骤必须输出视频")
        elif role == "operation":
            execution += 1
            err = validate_operation(n)
            if err:
                return None, err
        else:
            return None, _bad(f"节点 {n.get('title')} 的角色不支持")
        nodes[nid] = n
    if execution == 0:
        return None, _bad("工作流至少需要一个生成或深度处理步骤")
    seen = set()
    for e in d.get("edges") or []:
        fr, to = nodes.get(e.get("fromNodeId")), nodes.get(e.get("toNodeId"))
        key = (e.get("fromNodeId"), e.get("toNodeId"), e.get("fromPort"), e.get("toPort"), e.get("order"))
        if fr is None or to is None or e.get("fromNodeId") == e.get("toNodeId") or key in seen:
            return None, _bad("工作流连线重复或引用了缺失节点")
        if to.get("role") not in ("generation", "depth", "operation"):
            return None, _bad(f"{fr.get('title')} 的连线目标必须是执行步骤")
        seen.add(key)
        if to.get("role") == "operation":
            err = validate_port(fr, to, e, d.get("edges") or [])
            if err:
                return None, err
        incoming[e["toNodeId"]] = incoming.get(e["toNodeId"], 0) + 1
        outgoing.setdefault(e["fromNodeId"], []).append(e["toNodeId"])
    outputs = set()
    for oid in d.get("outputNodeIds") or []:
        if oid not in nodes or oid in outputs:
            return None, _bad("工作流输出节点无效")
        outputs.add(oid)
    if not outputs:
        return None, _bad("请选择至少一个输出节点")
    for n in d.get("nodes") or []:
        if n.get("videoDurationSourceNodeId"):
            src = nodes.get(n["videoDurationSourceNodeId"])
            connected = any(e.get("fromNodeId") == (src or {}).get("id") and e.get("toNodeId") == n.get("id")
                            and e.get("toPort") in ("referenceVideos", "") for e in d.get("edges") or [])
            if (n.get("mediaType") != "video" or (n.get("role") != "generation" and n.get("operationId") != "generate.video")
                    or src is None or src.get("mediaType") != "video" or not connected):
                return None, _bad(f"节点 {n.get('title')} 的时长必须跟随已连接的参考视频")
        if n.get("role") == "input" and not outgoing.get(n["id"]):
            return None, _bad(f"可替换输入 {n.get('title')} 未连接执行步骤")
        if n.get("role") == "depth" and incoming.get(n["id"], 0) != 1:
            return None, _bad(f"深度步骤 {n.get('title')} 必须连接一个视频输入")
        if n.get("role") == "operation":
            if n.get("operationId") == "video.merge" and incoming.get(n["id"], 0) < 2:
                return None, _bad(f"节点 {n.get('id')} 的 videos 端口至少需要两个片段")
            for port in _operation_by_id(n.get("operationId") or "").get("inputs") or []:
                if port["required"]:
                    count = sum(1 for e in d.get("edges") or [] if e.get("toNodeId") == n["id"] and e.get("toPort") == port["id"])
                    if count == 0:
                        return None, _bad(f"节点 {n.get('id')} 缺少端口 {port['id']}")
    queue = [n["id"] for n in d.get("nodes") or [] if incoming.get(n["id"], 0) == 0]
    order, inc = [], dict(incoming)
    while queue:
        nid = queue.pop(0)
        order.append(nodes[nid])
        for nxt in outgoing.get(nid, []):
            inc[nxt] -= 1
            if inc[nxt] == 0:
                queue.append(nxt)
    if len(order) != len(nodes):
        return None, _bad("工作流包含循环，请移除循环连线")
    return order, None


def normalize(d):
    d = json.loads(canonical_json(d))
    nodes = {}
    for i, n in enumerate(d.get("nodes") or []):
        if n.get("role") == "generation":
            n["role"] = "operation"
            n["operationId"] = "generate." + n["mediaType"]
            n["operationVersion"] = 1
        if n.get("role") == "depth":
            n["role"] = "operation"
            n["operationId"] = "video.depth"
            n["operationVersion"] = 1
        d["nodes"][i] = n
        nodes[n["id"]] = n
    counters = {}
    for i, e in enumerate(d.get("edges") or []):
        if not e.get("fromPort"):
            e["fromPort"] = "output"
        if not e.get("toPort"):
            to_n = nodes.get(e.get("toNodeId")) or {}
            from_n = nodes.get(e.get("fromNodeId")) or {}
            if to_n.get("operationId") == "video.depth":
                e["toPort"] = "video"
            elif from_n.get("mediaType") == "text":
                e["toPort"] = "prompt"
            else:
                mt = from_n.get("mediaType") or ""
                e["toPort"] = "reference" + mt[:1].upper() + mt[1:] + "s"
            key = e["toNodeId"] + ":" + e["toPort"]
            e["order"] = counters.get(key, 0)
            counters[key] = e["order"] + 1
        d["edges"][i] = e
    return d


def editor_definition(d, recipes):
    d = normalize(d)
    for i, n in enumerate(d.get("nodes") or []):
        if not (n.get("operationId") or "").startswith("generate."):
            continue
        recipe = recipes.get(n["id"]) or {}
        req_input = (recipe.get("Request") or {}).get("input") or {}
        cfg = req_input.get("config") if isinstance(req_input.get("config"), dict) else {}
        n["config"] = {}
        for key in ("prompt", "size", "quality", "vquality", "videoSeconds", "seed"):
            if key == "prompt":
                value, ok = req_input.get("prompt"), "prompt" in req_input
                if not ok:
                    value, ok = (recipe.get("Request") or {}).get("prompt"), True
            else:
                value, ok = cfg.get(key), key in cfg
                if key in ("seed", "videoSeconds") and ok and isinstance(value, str):
                    try:
                        value = float(value)
                    except ValueError:
                        ok = False
            if ok and isinstance(value, (str, float, int, bool)):
                n["config"][key] = value
        channel = recipe.get("ChannelID") or ""
        if channel and _s(cfg.get("model")):
            n["config"]["modelOption"] = channel + "::" + _s(cfg.get("model"))
        d["nodes"][i] = n
    for i, e in enumerate(d.get("edges") or []):
        bindings = [b for b in (recipes.get(e.get("toNodeId")) or {}).get("Bindings") or []
                    if b.get("NodeID") == e.get("fromNodeId") and not prompt_binding(b.get("Field"))]
        if len(bindings) == 1:
            e["toPort"], e["order"] = bindings[0]["Field"], bindings[0]["Index"]
            d["edges"][i] = e
    if (d.get("presentationVersion") or 0) > 0:
        for n in d.get("nodes") or []:
            if n.get("role") == "operation" or (n.get("role") == "input" and n.get("mediaType") != "text" and not n.get("useDefault")):
                n["resourceId"] = ""
    return d


def node_prompt_bindings(prompt, bindings, nodes, edges, target):
    mentions = []
    for match in _MENTION_RE.finditer(prompt):
        nid = match.group(1)
        node = nodes.get(nid)
        connected = any(e.get("fromNodeId") == nid and e.get("toNodeId") == target for e in edges)
        if node is None or not connected:
            return None, _bad("提示词引用的工作流节点已断开或删除，请重新选择")
        binding = {"NodeID": nid, "Field": "prompt", "Index": len(prompt[:match.start()].encode("utf-8")),
                   "Original": prompt[match.start():match.end()], "ReferenceLabel": ""}
        if node.get("mediaType") != "text":
            index = -1
            for media in bindings:
                if media.get("NodeID") != nid or media.get("Field") != media_field(node.get("mediaType")):
                    continue
                if index >= 0 and index != media.get("Index"):
                    return None, _bad(f"节点 {node.get('title')} 对应多个参考位置，请保留一条引用连线")
                index = media.get("Index")
            if index < 0:
                return None, _bad(f"节点 {node.get('title')} 未建立有效的素材引用")
            binding["Field"] = "promptMention"
            label = {"image": "图片", "video": "视频", "audio": "音频"}[node["mediaType"]]
            binding["ReferenceLabel"] = f"@{label}{index + 1}"
        mentions.append(binding)
    return mentions, None


def clean_bindings(input_):
    metadata = input_.get("metadata") if isinstance(input_.get("metadata"), dict) else None
    keys = ("nodeId", "projectId", "canvasId", "source", "conversationId", "messageId", "clientOperationId",
            "clientOperationHash", "retryTaskId", "retryOfTaskId", "retryOf", "attemptGroupId", "resumeTaskId",
            "resumeOf", "providerRequestId", "providerTaskId", "upstreamTaskId", "pollStage", "nextPollAt",
            "taskId", "generationId", "workflowStepId", "shotId", "operationId", "turnId", "proposalId",
            "requestId", "traceId", "effectKey", "domainProjectId", "chapterId", "batchIndex", "batchCount")
    for key in keys:
        if metadata is not None:
            metadata.pop(key, None)
        input_.pop(key, None)


# ---- 配方 cipher 序列化（Recipe/Binding 用属性名作键；RecipeRequest 用别名映射） ----

def _request_struct(req):
    return Struct([("projectId", req.get("projectId") or ""), ("type", req.get("type") or ""),
                   ("operation", req.get("operation") or ""), ("prompt", req.get("prompt") or ""),
                   ("provider", req.get("provider") or ""), ("model", req.get("model") or ""),
                   ("logicalModelId", req.get("logicalModelId") or ""), ("input", req.get("input") or {})])


def _binding_struct(b):
    return Struct([("NodeID", b.get("NodeID") or ""), ("Field", b.get("Field") or ""),
                   ("Index", b.get("Index") or 0), ("Original", b.get("Original") or ""),
                   ("ReferenceLabel", b.get("ReferenceLabel") or "")])


def _recipe_struct(r):
    bindings = r.get("Bindings") or []
    return Struct([("OutputCount", r.get("OutputCount") or 0), ("Request", _request_struct(r.get("Request") or {})),
                   ("Bindings", [_binding_struct(b) for b in bindings] if bindings else None),
                   ("ChannelID", r.get("ChannelID") or ""),
                   ("VideoDurationSourceNodeID", r.get("VideoDurationSourceNodeID") or "")])


def marshal_recipes(recipes):
    return encode_struct({nid: _recipe_struct(r) for nid, r in recipes.items()})


def credential_fingerprint(input_):
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    creds = {k: config[k] for k in ("apiKey", "secretKey", "headers", "baseUrl", "credentialRef") if k in config}
    return canonical_json(creds)


def channel_id(host, input_, logical):
    if not host.local_mode() or logical:
        return "", None
    config = input_.get("config") if isinstance(input_.get("config"), dict) else None
    if config is None:
        return "", _bad("原生成步骤缺少模型配置")
    if is_managed_channel(config.get("channelId"), config.get("credentialRef"), config.get("baseUrl")):
        return "", _bad(RETIRED_MANAGED_MSG)
    snapshot = host.provider_config()
    model_name = _s(config.get("model"))
    base = _s(config.get("baseUrl")).rstrip("/")
    selected = _s(config.get("channelId"))
    ids = set()
    for c in parse_local_channel_models(snapshot):
        if (c["Model"] == model_name and (c["BaseURL"] or "").rstrip("/") == base and c["Enabled"]
                and (selected == "" or c["ChannelID"] == selected)):
            ids.add(c["ChannelID"])
    if len(ids) != 1:
        return "", _bad("无法唯一找到原生成步骤的可用渠道，请在设置中启用原模型渠道并重新手动运行该节点")
    return next(iter(ids)), None


def refresh_credentials(host, input_, channel):
    if not host.local_mode() or not channel:
        return None
    config = input_.get("config") if isinstance(input_.get("config"), dict) else None
    if config is None:
        return _bad("生成步骤的模型配置缺失")
    if is_official_workflow_channel(channel):
        return _bad(RETIRED_MANAGED_MSG)
    snapshot = host.provider_config()
    current = None
    for raw in snapshot.get("channels") or []:
        if isinstance(raw, dict) and _s(raw.get("id")) == channel:
            current = raw
            break
    if current is None:
        return _bad("工作流使用的模型渠道已删除，请恢复渠道或重新保存工作流")
    if isinstance(current.get("enabled"), bool) and not current["enabled"]:
        return _bad("工作流使用的模型渠道已停用，请先在设置中启用")
    model_name = _s(config.get("model"))
    found = False
    for c in parse_local_channel_models(snapshot):
        if c["ChannelID"] == channel and c["Model"] == model_name and c["Enabled"]:
            found = True
            if c["Protocol"] and c["Protocol"] != _s(config.get("interfaceType")):
                return _bad("工作流模型的协议已改变，请手动运行节点后重新保存工作流")
    if not found:
        return _bad("工作流使用的模型已从渠道移除，请恢复模型或重新保存工作流")
    for key in ("apiKey", "secretKey", "headers", "baseUrl", "referenceAssetOrigin"):
        if key in current:
            config[key] = current[key]
        else:
            config.pop(key, None)
    return None


def select_model(host, n, recipe):
    option = _s((n.get("config") or {}).get("modelOption"))
    if not option:
        return False, None
    snapshot = host.provider_config()
    for c in parse_local_channel_models(snapshot):
        from ..modelcatalog.admission import _upscale_media_type
        if (not c["Enabled"] or _upscale_media_type(c["Model"]) or c["Capability"] != n.get("mediaType")
                or not c["Protocol"] or c["ChannelID"] + "::" + c["Model"] != option):
            continue
        old = (recipe["Request"].get("input") or {}).get("config")
        old = old if isinstance(old, dict) else {}
        recipe["ChannelID"] = c["ChannelID"]
        if (_s(old.get("model")) == c["Model"] and _s(old.get("interfaceType")) == c["Protocol"]
                and _s(old.get("baseUrl")).rstrip("/") == (c["BaseURL"] or "").rstrip("/")):
            return False, None
        config = {"model": c["Model"], "interfaceType": c["Protocol"], "baseUrl": c["BaseURL"],
                  "capabilityConfig": c.get("CapabilityConfig")}
        for key in ("size", "quality", "vquality", "videoSeconds", "seed", "generateAudio", "watermark", "count"):
            if key in old:
                config[key] = old[key]
        recipe["Request"]["input"]["config"] = config
        recipe["Request"]["model"] = c["Model"]
        recipe["Request"]["provider"] = ""
        recipe["Request"]["logicalModelId"] = ""
        return True, None
    return False, _bad("请选择当前已启用、类型匹配的模型")


def describe_models(snapshot):
    out = []
    for c in parse_local_channel_models(snapshot):
        if not c["Enabled"] or c["Capability"] != "text" or not c["Protocol"]:
            continue
        cc = c.get("CapabilityConfig")
        if isinstance(cc, dict):
            text = cc.get("text") if isinstance(cc.get("text"), dict) else None
            refs = text.get("references") if isinstance(text, dict) else None
            if not isinstance(refs, dict) or (refs.get("maxImages") or 0) < 1:
                continue
        out.append(c)
    preferred = _s(snapshot.get("textModel"))
    for i, item in enumerate(out):
        if item["ChannelID"] + "::" + item["Model"] == preferred:
            out[0], out[i] = out[i], out[0]
            break
    return out


def describe_request(host, n, resource, operation):
    option = _s((n.get("config") or {}).get("modelOption"))
    snapshot = host.provider_config()
    for c in describe_models(snapshot):
        if not c["Enabled"] or c["Capability"] != "text" or c["ChannelID"] + "::" + c["Model"] != option or not c["Protocol"]:
            continue
        config = {"model": c["Model"], "interfaceType": c["Protocol"], "baseUrl": c["BaseURL"],
                  "capabilityConfig": c.get("CapabilityConfig")}
        input_ = {"mode": "text", "config": config}
        channel = c["ChannelID"]
        err = refresh_credentials(host, input_, channel)
        if err:
            return None, err
        prompt = n.get("config", {}).get("prompt")
        prompt = prompt if isinstance(prompt, str) else ""
        if not prompt.strip():
            prompt = _DESCRIBE_PROMPT
        input_["prompt"] = prompt
        if resource:
            input_["referenceImages"] = [{"storageKey": "resource:" + resource}]
        input_["metadata"] = {"clientOperationId": operation, "nodeId": n.get("id"), "source": "canvas-workflow"}
        return {"Type": "canvas_text", "Prompt": prompt, "Model": c["Model"], "Input": input_}, None
    return None, _bad("请选择已启用、支持识图的文本模型")


def source_input(host, task):
    raw = task.get("input_json") or ""
    if task.get("workflow_source_cipher"):
        try:
            raw = host.decrypt_setting(task["workflow_source_cipher"])
        except Exception:
            raise _bad("无法解密原工作流配方，请先恢复工作区密钥或重新手动运行节点")
    try:
        plain = host.decrypt_task_input(raw)
    except Exception:
        raise _bad("无法读取原任务配方，请重新手动运行该节点")
    try:
        input_ = json.loads(plain)
    except ValueError:
        input_ = None
    if not isinstance(input_, dict):
        raise _bad("原任务配方格式无效")
    if not isinstance(input_.get("config"), dict):
        raise _bad("此历史任务的完整配方已清理，请先手动重新运行该生成节点，再将成功流程保存为工作流")
    return input_


class CompileHost:
    def __init__(self, conn, data_dir):
        self.conn = conn
        self.data_dir = data_dir

    def decrypt_setting(self, v):
        return localcrypto.decrypt(self.data_dir, v)

    def encrypt_setting(self, v):
        return localcrypto.encrypt(self.data_dir, v)

    def decrypt_task_input(self, raw):
        return localcrypto.decrypt_input_json(raw, self.data_dir)

    def protect(self, input_):
        from ..task import admission as task_admission
        task_admission.protect_secrets(input_, self.data_dir)

    def provider_config(self):
        from .. import modelconfig
        eff, _health = modelconfig.ProviderConfig(self.data_dir).load_effective()
        return eff["config"]

    def local_mode(self):
        return True

    def upscale_available(self, channel_id, model, media_type):
        """工作流的超分模型必须落在用户自己的、已启用的处理类渠道上。"""
        from ..media import processing
        for c in parse_local_channel_models(self.provider_config()):
            if c["ChannelID"] != channel_id or c["Model"] != model or not c["Enabled"]:
                continue
            if not processing.supports_operation(c["Protocol"], "upscale"):
                continue
            kind = processing.protocol_media_type(c["Protocol"]) or c["Capability"] or ""
            if media_type and kind and kind != media_type:
                continue
            return
        raise AppError(400, "工作流的超分模型不可用：请选择已启用且支持超分的渠道模型",
                       reason="invalid_argument")

    def validate_shape(self, input_):
        from ..task import capability as task_capability
        out = task_capability.validate_configured_task(self.conn, input_)
        cfg = out.get("config") if isinstance(out.get("config"), dict) else None
        if cfg is None:
            return "", False, None
        return cfg.get("vquality") or "", True, None

    def source_task(self, user, tid):
        from ..task import reads as task_reads
        return task_reads._full_task_row(self.conn, user, tid)

    def output_count(self, result, kind):
        from ..task import reads as task_reads
        return len(task_reads.canonical_outputs(result, kind))

    def ready_resource(self, user, rid, kind):
        from .workflows import _ready_resource
        return _ready_resource(self.conn, user, rid, kind)

    def failure_blocks_retry(self, msg, stage, code):
        from ..failure import classify as failure_classify
        return failure_classify.persisted_failure_blocks_retry(msg, stage, code)

    def image_retry_blocked(self, task):
        from ..task import admission as task_admission
        try:
            task_admission._validate_image_retry(self.conn, task)
            return False
        except AppError:
            return True

    def image_create_accepted(self, user, tid):
        rows = self.conn.execute(
            "SELECT status_code FROM api_call_logs WHERE user_id=? AND task_id=? AND capability='image' "
            "AND request_kind='create' AND method='POST' ORDER BY created_at DESC LIMIT 1", (user, tid)).fetchall()
        if not rows:
            return False, None
        sc = rows[0][0] or 0
        return 200 <= sc < 300, None


def _blen(s):
    return len((s or "").encode("utf-8"))


def compile(host, user, d, existing=None):
    order, err = validate(d)
    if err:
        raise err
    recipes, previous, previous_nodes = {}, {}, {}
    if existing is not None:
        old = json.loads(existing["definition_json"])
        for node in old.get("nodes") or []:
            previous_nodes[node["id"]] = node
        previous = json.loads(host.decrypt_setting(existing["recipe_cipher"]))
    refs = set()
    nodes = {n["id"]: n for n in order}
    edges = d.get("edges") or []
    for n in order:
        if n.get("resourceId"):
            host.ready_resource(user, n["resourceId"], n.get("mediaType"))
            refs.add(n["resourceId"])
        if n.get("role") == "constant" and n.get("mediaType") != "text" and not n.get("resourceId"):
            raise _bad("素材节点 " + n["title"] + " 缺少持久资源，请先保存素材")
        if n.get("role") == "depth" or n.get("operationId") == "video.depth":
            for e in edges:
                if e.get("toNodeId") == n["id"] and (nodes.get(e.get("fromNodeId")) or {}).get("mediaType") != "video":
                    raise _bad("深度步骤需要视频输入")
            continue
        if n.get("role") != "generation" and not (n.get("operationId") or "").startswith("generate."):
            if n.get("operationId") == "image.describe":
                _, e2 = describe_request(host, n, "", "")
                if e2:
                    raise e2
            if (n.get("operationId") or "").endswith(".ai-upscale"):
                req = upscale_request(n)
                if isinstance(req, AppError):
                    raise req
                host.upscale_available(req["ChannelID"], req["Model"], n.get("mediaType") or "")
            continue
        prev = previous.get(n["id"])
        pn = previous_nodes.get(n["id"]) or {}
        task, input_, reusing = None, None, False
        if prev is not None and pn.get("sourceTaskId") == n.get("sourceTaskId") and pn.get("mediaType") == n.get("mediaType"):
            reusing = True
            pr = prev.get("Request") or {}
            input_ = json.loads(canonical_json(pr.get("input") or {}))
            task = {"status": "succeeded", "type": pr.get("type"), "operation": pr.get("operation"),
                    "prompt": pr.get("prompt"), "provider": pr.get("provider"), "model": pr.get("model"),
                    "logical_model_id": pr.get("logicalModelId"), "result_json": ""}
        elif not n.get("sourceTaskId") and (n.get("operationId") or "").startswith("generate."):
            input_ = {"mode": n["mediaType"], "config": {}, "prompt": ""}
            task = {"status": "succeeded", "type": "canvas_" + n["mediaType"], "result_json": ""}
        else:
            task = host.source_task(user, n.get("sourceTaskId"))
        if task is None or task.get("status") != "succeeded":
            raise _bad("生成步骤 " + n["title"] + " 的原任务不存在或尚未成功")
        output_count = host.output_count(task.get("result_json"), task.get("type"))
        if output_count > 1 and n.get("mediaType") != "image":
            raise _bad("此类多结果任务暂不支持封装，请使用单结果生成任务")
        if input_ is None:
            input_ = source_input(host, task)
        mode = input_.get("mode")
        if mode not in ("image", "video", "audio", "text"):
            raise _bad("此任务类型暂不能封装，请使用标准图片、视频、文本或音频生成节点")
        if mode != n.get("mediaType"):
            raise _bad("生成步骤的输出类型与原任务不一致")
        if input_.get("agentRequests") is not None:
            raise _bad("Agent 工具请求暂不能封装为工作流")
        clean_bindings(input_)
        input_.pop("clientOperationId", None)
        input_.pop("retryTaskId", None)
        for rid in reference_ids(input_):
            host.ready_resource(user, rid, "")
            refs.add(rid)
        recipe = {"OutputCount": 0,
                  "Request": {"type": "canvas_" + mode, "operation": task.get("operation") or "",
                              "prompt": task.get("prompt") or "", "provider": task.get("provider") or "",
                              "model": task.get("model") or "", "logicalModelId": task.get("logical_model_id") or "",
                              "input": input_},
                  "Bindings": [], "ChannelID": "", "VideoDurationSourceNodeID": ""}
        model_edited, merr = select_model(host, n, recipe)
        if merr:
            raise merr
        if reusing and not model_edited:
            output_count = max(output_count, prev.get("OutputCount") or 0)
        if n.get("mediaType") == "image":
            cfg = input_.get("config") if isinstance(input_.get("config"), dict) else {}
            count_raw = _s(cfg.get("count"))
            count = int(count_raw) if count_raw.lstrip("-").isdigit() else 0
            from ..modelcatalog import defaults
            profile = defaults.default_image_capability_config(cfg.get("interfaceType") or "", cfg.get("model") or "")
            cc = cfg.get("capabilityConfig")
            if isinstance(cc, dict) and isinstance(cc.get("image"), dict):
                profile = cc["image"]
            recipe["OutputCount"] = max(output_count, count, profile.get("fixedOutputs") or 0)
            if recipe["OutputCount"] > 1:
                for e in edges:
                    if e.get("fromNodeId") == n["id"] and (nodes.get(e.get("toNodeId")) or {}).get("operationId") != "image.select":
                        raise _bad("多张生成图片请先连接「选择图片结果」，再连接处理步骤")
        if n.get("videoDurationSourceNodeId"):
            cfg = input_.get("config") if isinstance(input_.get("config"), dict) else {}
            if cfg.get("videoSeconds") is None:
                raise _bad("节点 " + n["title"] + " 的来源模型未声明时长参数，不能跟随参考视频")
            recipe["VideoDurationSourceNodeID"] = n["videoDurationSourceNodeId"]
        parameter_edited, prompt_edited = model_edited, False
        for key in ("prompt", "size", "quality", "vquality", "videoSeconds", "seed"):
            if key not in (n.get("config") or {}):
                continue
            value = n["config"][key]
            if key == "prompt":
                old_prompt = input_.get("prompt") or ""
                if not old_prompt:
                    old_prompt = task.get("prompt") or ""
                if old_prompt != value:
                    parameter_edited, prompt_edited = True, True
                input_[key] = value
                recipe["Request"]["prompt"] = value
            else:
                cfg = input_.get("config")
                if not isinstance(cfg, dict):
                    raise _bad("生成步骤缺少模型配置")
                if _s(cfg.get(key)) != _s(value):
                    parameter_edited = True
                cfg[key] = _s(value) if isinstance(cfg.get(key), str) else value
        if not recipe["ChannelID"]:
            cid, cerr = channel_id(host, input_, recipe["Request"]["logicalModelId"])
            if cerr:
                raise cerr
            recipe["ChannelID"] = cid
        for field in ("referenceImages", "referenceVideos", "referenceAudios"):
            for index, item in enumerate(input_.get(field) or []):
                rid = reference_id(item)
                if not rid:
                    if reusing and any(b.get("Field") == field and b.get("Index") == index for b in (prev.get("Bindings") or [])):
                        continue
                    raise _bad("原任务包含无法持久引用的素材，请重新上传保存后运行")
                host.ready_resource(user, rid, "")
                refs.add(rid)
        references_edited = False
        for e in edges:
            if e.get("toNodeId") != n["id"]:
                continue
            source = nodes.get(e.get("fromNodeId")) or {}
            if source.get("mediaType") == "text":
                prompt = input_.get("prompt") or ""
                if node_mention_token(source["id"]) in prompt:
                    continue
                anchor = source.get("text") or ""
                if reusing and not prompt_edited:
                    for b in (prev.get("Bindings") or []):
                        if b.get("NodeID") == source["id"] and b.get("Field") == "prompt":
                            anchor = b.get("Original")
                            break
                if (source.get("text") or "") == "" and e.get("toPort") == "prompt":
                    prompt = input_.get("prompt") or ""
                    if not prompt:
                        prompt = recipe["Request"]["prompt"]
                        input_["prompt"] = prompt
                    recipe["Bindings"].append({"NodeID": source["id"], "Field": "prompt", "Index": 0,
                                               "Original": prompt, "ReferenceLabel": ""})
                    continue
                if not (anchor or "").strip():
                    raise _bad("文本输入 " + source["title"] + " 缺少原文，无法定位提示词")
                prompt = input_.get("prompt") or ""
                if not prompt:
                    prompt = task.get("prompt") or ""
                    input_["prompt"] = prompt
                if prompt.count(anchor) != 1:
                    raise _bad("文本 " + source["title"] + " 必须在原提示词中唯一匹配，请调整连线或文本")
                byte_index = _blen(prompt[:prompt.index(anchor)])
                recipe["Bindings"].append({"NodeID": source["id"], "Field": "prompt", "Index": byte_index,
                                           "Original": anchor, "ReferenceLabel": ""})
                continue
            field = media_field(source.get("mediaType"))
            items = input_.get(field) or []
            if e.get("toPort"):
                order_i = e.get("order") or 0
                if e["toPort"] != field or order_i < 0 or order_i >= len(items) + len(edges):
                    raise _bad("「" + n["title"] + "」的素材连接位置无效，请重新连接")
                if order_i >= len(items):
                    while len(items) <= order_i:
                        items.append({"type": source.get("mediaType")})
                    input_[field] = items
                    references_edited = True
                recipe["Bindings"].append({"NodeID": source["id"], "Field": field, "Index": order_i,
                                           "Original": "", "ReferenceLabel": ""})
                continue
            matches = 0
            for index, item in enumerate(items):
                if source.get("resourceId") and reference_id(item) == source["resourceId"]:
                    matches += 1
                    recipe["Bindings"].append({"NodeID": source["id"], "Field": field, "Index": index,
                                               "Original": "", "ReferenceLabel": ""})
            if matches != 1:
                raise _bad("无法将 " + source["title"] + " 唯一映射到 " + n["title"] + " 的原参考素材，请先用此素材手动运行目标节点")
        for field in ("referenceImages", "referenceVideos", "referenceAudios"):
            items = input_.get(field) or []
            kept = []
            for index, item in enumerate(items):
                bound = any(b.get("Field") == field and b.get("Index") == index for b in recipe["Bindings"])
                previously_bound = reusing and any(b.get("Field") == field and b.get("Index") == index for b in (prev.get("Bindings") or []))
                if not bound and (reference_id(item) == "" or previously_bound):
                    references_edited = True
                    continue
                for b in recipe["Bindings"]:
                    if b.get("Field") == field and b.get("Index") == index:
                        b["Index"] = len(kept)
                kept.append(item)
            if items:
                input_[field] = kept
        if references_edited or parameter_edited:
            mode2 = input_.get("mode")
            if references_edited and (mode2 not in ("image", "video") or (
                    mode2 == "image" and (len(input_.get("referenceVideos") or []) > 0 or len(input_.get("referenceAudios") or []) > 0))):
                raise _bad("「" + n["title"] + "」不支持新增这类参考素材，请使用对应的生成步骤")
            vq, ok, verr = host.validate_shape(input_)
            if verr:
                raise _bad("「" + n["title"] + "」的模型或素材配置无效：" + str(verr))
            if ok:
                cfg = input_.get("config")
                if isinstance(cfg, dict):
                    cfg["vquality"] = vq
        prompt = input_.get("prompt") or ""
        if not prompt:
            prompt = recipe["Request"]["prompt"]
            input_["prompt"] = prompt
        mentions, merr = node_prompt_bindings(prompt, recipe["Bindings"], nodes, edges, n["id"])
        if merr:
            raise merr
        recipe["Bindings"].extend(mentions)
        bound = set()
        for b in recipe["Bindings"]:
            if prompt_binding(b["Field"]):
                for other in recipe["Bindings"]:
                    if (prompt_binding(other["Field"]) and other["NodeID"] != b["NodeID"]
                            and b["Index"] < other["Index"] + _blen(other["Original"])
                            and other["Index"] < b["Index"] + _blen(b["Original"])):
                        raise _bad("文本输入片段互相重叠，请连接独立的提示词片段")
            key = f"{b['Field']}:{b['Index']}:{b['Original']}"
            if key in bound:
                raise _bad("多个输入映射到了同一素材槽位，请移除重复连线")
            bound.add(key)
        recipes[n["id"]] = recipe
    return {"Recipes": recipes, "References": refs}


def materialize(host, user, operation, recipe, nodes, steps):
    r = recipe.get("Request") or {}
    req = {"ProjectID": r.get("projectId") or "", "Type": r.get("type") or "", "Operation": r.get("operation") or "",
           "Prompt": r.get("prompt") or "", "Provider": r.get("provider") or "", "Model": r.get("model") or "",
           "LogicalModelID": r.get("logicalModelId") or "", "Input": r.get("input")}
    if req["Input"] is None:
        raise _bad("生成配方输入缺失")
    err = refresh_credentials(host, req["Input"], recipe.get("ChannelID") or "")
    if err:
        raise err
    metadata = req["Input"].get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        req["Input"]["metadata"] = metadata
    metadata["source"] = "canvas-workflow"
    metadata["clientOperationId"] = operation
    bindings = sorted(recipe.get("Bindings") or [], key=lambda b: b.get("Index") or 0, reverse=True)
    for b in bindings:
        value = steps.get(b["NodeID"])
        if value is None or value.get("status") != "succeeded":
            raise _bad("执行步骤的输入尚未就绪")
        if prompt_binding(b["Field"]):
            prompt = req["Input"].get("prompt") or ""
            pb = prompt.encode("utf-8")
            end = b["Index"] + _blen(b["Original"])
            if b["Index"] < 0 or end > len(pb) or pb[b["Index"]:end] != b["Original"].encode("utf-8"):
                raise _bad("提示词变量位置失效，请重新保存工作流")
            replacement = value.get("text") or ""
            if b["Field"] == "promptMention":
                replacement = b.get("ReferenceLabel") or ""
            req["Input"]["prompt"] = (pb[:b["Index"]] + replacement.encode("utf-8") + pb[end:]).decode("utf-8")
            req["Prompt"] = req["Input"]["prompt"]
            continue
        resource = host.ready_resource(user, value.get("resourceId"), (nodes.get(b["NodeID"]) or {}).get("mediaType"))
        items = req["Input"].get(b["Field"]) or []
        if b["Index"] < 0 or b["Index"] >= len(items):
            raise _bad("素材槽位缺失")
        item = items[b["Index"]] if isinstance(items[b["Index"]], dict) else None
        if item is None:
            raise _bad("原参考素材槽位格式无效，请重新保存工作流")
        old_rid = reference_id(item)
        logical = item.get("id")
        logical = logical if isinstance(logical, str) else ""
        from ..library import resource_id as _rid
        if logical == "" or logical == old_rid or logical.startswith("resource:") or _rid(logical):
            item["id"] = resource["id"] if isinstance(resource, dict) else resource
        item.pop("url", None)
        item.pop("dataUrl", None)
        if "resourceId" in item:
            item["resourceId"] = resource["id"] if isinstance(resource, dict) else resource
        rid = resource["id"] if isinstance(resource, dict) else resource
        item["type"] = (nodes.get(b["NodeID"]) or {}).get("mediaType")
        item["storageKey"] = "resource:" + rid
        if isinstance(resource, dict):
            item["mimeType"] = resource.get("mime_type")
            item["bytes"] = resource.get("size")
            item["width"] = resource.get("width")
            item["height"] = resource.get("height")
            item["durationMs"] = resource.get("duration_ms")
        items[b["Index"]] = item
        req["Input"][b["Field"]] = items
    if recipe.get("VideoDurationSourceNodeID"):
        vid = recipe["VideoDurationSourceNodeID"]
        value = steps.get(vid)
        if value is None or value.get("status") != "succeeded" or (nodes.get(vid) or {}).get("mediaType") != "video":
            raise _bad("时长参考视频尚未就绪")
        resource = host.ready_resource(user, value.get("resourceId"), "video")
        dur = resource.get("duration_ms") or 0 if isinstance(resource, dict) else 0
        if dur <= 0:
            raise _bad("无法读取时长参考视频的有效时长，请更新视频素材信息后重试")
        seconds = dur // 1000 + (1 if dur % 1000 else 0)
        cfg = req["Input"].get("config")
        if not isinstance(cfg, dict) or cfg.get("videoSeconds") is None:
            raise _bad("生成配方缺少时长参数")
        cfg["videoSeconds"] = str(seconds) if isinstance(cfg["videoSeconds"], str) else float(seconds)
    return req


def prepare_retry_credentials(host, run, node_id, task):
    from ..failure import classify as failure_classify
    if (not host.local_mode() or task is None or task.get("status") not in ("failed", "cancelled")
            or task.get("provider_request_id") or task.get("poll_stage") or task.get("next_poll_at")
            or task.get("stage") == "submission_unknown"):
        return "", None
    auth_failure = failure_classify._persisted_failure(task.get("error"), task.get("error_code")).category == "auth"
    if host.failure_blocks_retry(task.get("error"), task.get("stage"), task.get("error_code")) and not auth_failure:
        return "", None
    if task.get("type") == "canvas_image":
        if host.image_retry_blocked(task):
            return "", None
        accepted, err = host.image_create_accepted(task.get("user_id"), task.get("id"))
        if err:
            return "", err
        if accepted:
            return "", None
    try:
        plain = host.decrypt_setting(run["recipe_cipher"])
    except Exception:
        return "", _bad("无法读取工作流配方，请先恢复工作区密钥")
    try:
        recipes = json.loads(plain)
    except ValueError:
        return "", _bad("工作流配方无法读取，请重新保存模板")
    recipe = recipes.get(node_id)
    if not recipe or not recipe.get("ChannelID"):
        return "", None
    try:
        decoded = host.decrypt_task_input(task.get("input_json"))
    except Exception:
        return "", _bad("原任务配方无法解密，请先恢复工作区密钥")
    try:
        input_ = json.loads(decoded)
    except ValueError:
        input_ = None
    if not isinstance(input_, dict):
        return "", _bad("原任务配方无法读取，请重新保存模板")
    previous_fp = credential_fingerprint(input_)
    err = refresh_credentials(host, input_, recipe["ChannelID"])
    if err:
        return "", err
    if previous_fp == credential_fingerprint(input_):
        if auth_failure:
            return "", _bad("此步骤上次鉴权失败，当前连接凭据尚未更新，请在设置中修正 API Key 后再重试")
        return "", None
    host.protect(input_)
    return canonical_json(input_), None


def present_operations(host):
    from .workflows import operations
    ops = operations()
    try:
        snapshot = host.provider_config()
    except Exception:
        snapshot = None
    if snapshot is not None:
        from ..media import processing
        text_models = [{"label": c["DisplayName"], "value": c["ChannelID"] + "::" + c["Model"]}
                       for c in describe_models(snapshot) if c["Enabled"] and c["Capability"] == "text" and c["Protocol"]]
        for op in ops:
            for field in op.get("fields") or []:
                if op["id"].startswith("generate.") and field["key"] == "modelOption":
                    opts = field.get("options") or []
                    for c in parse_local_channel_models(snapshot):
                        if (c["Enabled"] and not processing.protocol_operations(c["Protocol"])
                                and c["Capability"] == op["outputType"] and c["Protocol"]):
                            opts.append({"label": c["DisplayName"] + " · " + c["ChannelID"],
                                         "value": c["ChannelID"] + "::" + c["Model"],
                                         "capabilities": c.get("CapabilityConfig")})
                    if opts:
                        field["options"] = opts
                    else:
                        field.pop("options", None)
                if op["id"].endswith(".ai-upscale") and field["key"] == "modelOption":
                    # 超分模型来自用户自己的渠道：只列出协议声明了 upscale 的模型。
                    kind = op["outputType"]
                    opts = []
                    for c in parse_local_channel_models(snapshot):
                        if not c["Enabled"] or not c["Protocol"]:
                            continue
                        if not processing.supports_operation(c["Protocol"], "upscale"):
                            continue
                        if (processing.protocol_media_type(c["Protocol"]) or c["Capability"]) != kind:
                            continue
                        opts.append({"label": c["DisplayName"] + " · " + c["ChannelID"],
                                     "value": c["ChannelID"] + "::" + c["Model"]})
                    if opts:
                        field["options"] = opts
                    else:
                        field.pop("options", None)
                if op["id"] == "image.describe" and field["key"] == "modelOption":
                    if text_models:
                        field["options"] = text_models
                    else:
                        field.pop("options", None)
    import os
    import shutil
    path = os.environ.get("OPENDESIGN_FFMPEG_PATH") or shutil.which("ffmpeg")
    ok = bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
    if not ok:
        for op in ops:
            from .workflows import _MEDIA_OP_IDS
            if op["id"] in _MEDIA_OP_IDS or op["id"] in ("video.trim", "video.merge"):
                op["unavailableReason"] = "本机媒体编码器不可用，请更新安装版后重试"
    return ops