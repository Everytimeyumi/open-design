"""chat 准入边界。

X-Opendesign-Turn-Admission 三段只在回合开启之前能证明「没有业务回合」：早退一律
rejected，写快照前置 unknown，快照成功置 admitted（快照失败退回 rejected）。回合身份只由
服务端生成，客户端 requestId 只是停止/重发键，不能当 turnId 用。
引用与选中对象必须真的属于该画布/工作区：任何一项非法整轮拒绝，不把「模型说能读」当授权。
"""
import json
import re
import secrets

from ..assistant import turns as assistant_turns

from ..canvas import projects as canvas_projects
from ..projects import NotFound
from .agent_registry import AGENT_ID_PATTERN, BUILTIN_DIRECTOR_ID

MAX_BODY = 64 << 10
MAX_REFERENCES = 16
MAX_ATTACHMENTS = 16
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
ADMISSION_HEADER = "X-Opendesign-Turn-Admission"
REJECTED = "rejected"
UNKNOWN = "unknown"
ADMITTED = "admitted"

_PURPOSES = {"analysis", "character", "scene", "style", "motion", "first-frame", "last-frame",
             "rhythm", "sound"}
_KINDS = {"image", "video", "audio"}


class AdmissionError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def new_turn_id():
    """轮次标识格式：12 随机字节 → 24 位小写十六进制。"""
    return secrets.token_hex(12)


def parse(raw):
    """请求体 → 已校验的入参；拒绝顺序固定（限额 → 必填 → requestId → 权限模式）。"""
    if len(raw or b"") > MAX_BODY:
        raise AdmissionError(413, "请求体超过限制")
    try:
        body = json.loads(raw or b"")
    except ValueError:
        raise AdmissionError(400, "canvasId 与 message 必填")
    if not isinstance(body, dict):
        raise AdmissionError(400, "canvasId 与 message 必填")
    canvas_id = (body.get("canvasId") or "").strip()
    message = body.get("message") or ""
    attachments = body.get("attachments") or []
    if not isinstance(attachments, list):
        attachments = []
    if not canvas_id or (not str(message).strip() and not attachments):
        raise AdmissionError(400, "canvasId 与 message 必填")
    request_id = body.get("requestId")
    if request_id is not None and not REQUEST_ID_PATTERN.match(request_id or ""):
        raise AdmissionError(400, "requestId 无效")
    permission_mode = (body.get("permissionMode") or "").strip()
    if not assistant_turns.valid_mode(permission_mode):
        raise AdmissionError(400, "助手权限无效")
    plan_mode = body.get("planMode", False)
    if not isinstance(plan_mode, bool):
        raise AdmissionError(400, "planMode 无效")
    raw_agent = body.get("agentId")
    selected = body.get("selectedModel")
    if "selectedModel" in body:
        # v2 必须带明确连接。旧服务拒绝该版本，防止忽略新字段后调用全局默认。
        if (type(body.get("schemaVersion")) is not int or body["schemaVersion"] != 2 or not raw_agent
                or not isinstance(selected, str) or len(selected) > 384
                or not (re.fullmatch(r"codex:[a-zA-Z0-9_-][a-zA-Z0-9._/-]{0,119}", selected)
                        or re.fullmatch(r"[^:\s]+::[^\s]+", selected))):
            raise AdmissionError(400, "请选择有效的模型与渠道")
    elif "schemaVersion" in body and (type(body["schemaVersion"]) is not int
                                    or body["schemaVersion"] != 1 or not raw_agent):
        raise AdmissionError(400, "新协议必须明确指定助手与版本")
    agent_id = BUILTIN_DIRECTOR_ID if raw_agent is None or raw_agent == "" else raw_agent
    if not isinstance(agent_id, str) or not AGENT_ID_PATTERN.match(agent_id.strip()):
        raise AdmissionError(400, "助手标识无效")
    agent_id = agent_id.strip()
    validate_attachments(attachments)
    return {**({"selectedModel": selected} if selected else {}), "canvasId": canvas_id, "message": message,
            "permissionMode": assistant_turns.mode(permission_mode), "planMode": plan_mode,
            "agentId": agent_id, **({"designAction": body["designAction"]} if "designAction" in body else {}),
            "sessionId": (body.get("sessionId") or "").strip(),
            "requestId": request_id or "", "attachments": attachments,
            "selectedNodeIds": _string_list(body.get("selectedNodeIds")),
            "references": body.get("references") or [], "skills": body.get("skills") or []}


def validate_agent_skills(conn, user_id, pins):
    """校验技能 pin：安装态、版本、contentHash、所需能力逐项核对。"""
    from ..projects import _rows
    seen = set()
    result = []
    for pin in pins or []:
        if not isinstance(pin, dict):
            raise AdmissionError(400, "技能信息不完整")
        skill_id = (pin.get("skillId") or "").strip()
        version_id = (pin.get("versionId") or "").strip()
        content_hash = (pin.get("contentHash") or "").strip()
        if not skill_id or not version_id:
            raise AdmissionError(400, "技能信息不完整")
        if skill_id in seen:
            raise AdmissionError(400, "同一轮不能选择同一技能的多个版本")
        seen.add(skill_id)
        states = _rows(conn, "SELECT added, installed_version_id FROM user_skill_states "
                             "WHERE user_id = ? AND skill_id = ? LIMIT 1", (user_id, skill_id))
        if not states or (not states[0]["added"] and not (states[0]["installed_version_id"] or "").strip()):
            raise AdmissionError(403, "只能读取本对话选择或已安装的技能版本")
        versions = _rows(conn, "SELECT content_hash, market_release_json FROM skill_versions "
                               "WHERE id = ? AND skill_id = ? LIMIT 1", (version_id, skill_id))
        if not versions:
            raise AdmissionError(404, "技能版本不存在")
        if content_hash and (versions[0]["content_hash"] or "") != content_hash:
            raise AdmissionError(400, "技能版本与内容指纹不一致")
        try:
            required = (json.loads(versions[0]["market_release_json"] or "{}") or {}).get("requirements") or []
        except ValueError:
            required = []
        for cap in required:
            if cap == "opendesign.canvas":
                continue
            if cap == "model.image":
                raise AdmissionError(409, "无法确认当前模型的图片输入支持。请暂时选择不要求图片理解的技能。")
            raise AdmissionError(409, "这个技能要求尚未确认的能力：" + str(cap))
        result.append({"skillId": skill_id, "versionId": version_id,
                       "contentHash": content_hash or versions[0]["content_hash"] or ""})
    return result


def _string_list(value):
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] \
        if isinstance(value, list) else []


def resolve_media_resource(conn, user_id, canvas_id, node_id, asset_id, resource_id):
    """解析授权素材资源：canvasId 加恰好一个 nodeId 或 assetId → 授权资源 id。"""
    from ..canvas.ops_bind import referenced_media_resource_ids
    from ..canvas.projects import _canvas_row, _canvas_payload
    from ..projects import _rows
    node_id = (node_id or "").strip()
    asset_id = (asset_id or "").strip()
    if not (canvas_id or "").strip() or (not node_id) == (not asset_id):
        raise AdmissionError(400, "指定 canvasId 和一个 nodeId 或 assetId")
    row = _canvas_row(conn, user_id, canvas_id)
    if row is None:
        raise AdmissionError(404, "画布不存在或无权访问")
    doc = _canvas_payload(row)
    if node_id:
        target = next((n for n in doc.get("nodes") or []
                       if isinstance(n, dict) and n.get("id") == node_id), None)
        if target is None:
            raise AdmissionError(403, "节点不属于指定画布")
    else:
        arows = _rows(conn, "SELECT payload_json FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                      (asset_id, user_id))
        if not arows:
            raise AdmissionError(404, "素材不存在")
        target = json.loads(arows[0]["payload_json"] or "{}")
    ids = referenced_media_resource_ids(target)
    resource_id = (resource_id or "").strip()
    if resource_id:
        if resource_id not in ids:
            raise AdmissionError(400, "资源不属于指定素材或节点")
        return resource_id
    if len(ids) != 1:
        raise AdmissionError(400, "素材没有唯一资源，请选择 resourceId")
    return ids[0]


def validate_attachment_media(conn, user_id, canvas_id, items):
    """附件 mime 交叉核对：声明类型必须与资源实际类型一致。"""
    from ..projects import _rows
    for a in items:
        if not isinstance(a, dict):
            continue
        rid = resolve_media_resource(conn, user_id, canvas_id, a.get("nodeId"), a.get("assetId"),
                                     a.get("resourceId"))
        rrows = _rows(conn, "SELECT mime_type, status FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                      (rid, user_id))
        if not rrows or rrows[0]["status"] != "ready":
            raise AdmissionError(412, "任务资源未就绪")
        mime = (rrows[0]["mime_type"] or "").lower()
        if not mime.startswith((a.get("kind") or "").strip() + "/"):
            raise AdmissionError(400, "素材类型与实际文件不一致")


def validate_attachments(items):
    """附件的形状与时间校验。

    素材与实际文件 mime 的交叉核对要等 B11 media ops 落地；在那之前只认已登记的
    assetId，避免把陌生资源当授权。
    """
    if len(items) > MAX_ATTACHMENTS:
        raise AdmissionError(400, "一次最多添加 16 个素材")
    for item in items:
        if not isinstance(item, dict):
            raise AdmissionError(400, "素材信息不完整")
        name = item.get("name") or ""
        if not (item.get("resourceId") or "").strip() or (item.get("purpose") or "") not in _PURPOSES \
                or len(name) > 512:
            raise AdmissionError(400, "素材信息不完整")
        kind = (item.get("kind") or "").strip()
        if kind not in _KINDS:
            raise AdmissionError(400, "不支持的素材类型")
        start, end = item.get("start"), item.get("end")
        for value in (start, end):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or value != value or value in (float("inf"), float("-inf")) \
                    or value < 0 or value > 86400:
                raise AdmissionError(400, "素材片段时间无效")
        if start is not None and end is not None and end <= start:
            raise AdmissionError(400, "片段结束时间必须晚于开始时间")


def normalize_references(conn, user_id, items):
    """规范化引用列表：严格模式，去重后逐项核对归属。"""
    if not isinstance(items, list) or not items:
        return []
    if len(items) > MAX_REFERENCES:
        raise AdmissionError(400, f"一次对话最多引用 {MAX_REFERENCES} 个资源")
    seen, out = set(), []
    for item in items:
        kind = ((item or {}).get("kind") or "").strip() if isinstance(item, dict) else ""
        rid = ((item or {}).get("id") or "").strip() if isinstance(item, dict) else ""
        if not rid:
            raise AdmissionError(400, "引用缺少资源 id")
        key = (kind, rid)
        if key in seen:
            continue
        if kind == "asset":
            if not _owned_asset(conn, user_id, rid):
                raise AdmissionError(400, "引用的素材不存在或不属于当前工作区")
        elif kind == "canvas":
            if not _owned_canvas(conn, user_id, rid):
                raise AdmissionError(400, "引用的画布不存在或不属于当前工作区")
        elif kind in ("file", "memory"):
            if not _safe_reference_path(rid) or (kind == "memory" and not rid.lower().endswith(".md")):
                raise AdmissionError(400, "引用的文件路径无效")
        elif kind == "skill":
            if not _owned_skill(conn, user_id, rid):
                raise AdmissionError(400, "引用的技能不存在或未安装")
        elif kind == "task":
            if len(rid) > 120:
                raise AdmissionError(400, "引用的任务标识无效")
        else:
            raise AdmissionError(400, "不支持的引用类型: " + kind)
        seen.add(key)
        out.append({"kind": kind, "id": rid})
    return out


def _owned_asset(conn, user_id, asset_id):
    row = conn.execute("SELECT id FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                       (asset_id, user_id)).fetchone()
    return row is not None


def _owned_canvas(conn, user_id, canvas_id):
    try:
        return canvas_projects._canvas_row(conn, user_id, canvas_id) is not None
    except NotFound:
        return False


def _safe_reference_path(path):
    """工作区文件/记忆引用的结构校验：相对路径、无越界、非敏感文件。"""
    from .assistant_workspace import is_sensitive
    from pathlib import PurePosixPath
    if not isinstance(path, str) or not path or len(path) > 512:
        return False
    if path.startswith(("/", "\\", "~")) or "\\" in path or "\x00" in path:
        return False
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("..", "") for part in parts):
        return False
    return not is_sensitive(path)


def _owned_skill(conn, user_id, skill_id):
    row = conn.execute(
        "SELECT 1 FROM skills s LEFT JOIN user_skill_states st "
        "ON st.skill_id=s.id AND st.user_id=? "
        "WHERE s.id=? AND (s.owner_id=? OR st.added=1 OR COALESCE(st.installed_version_id,'')<>'') "
        "LIMIT 1", (user_id, skill_id, user_id)).fetchone()
    return row is not None


def check_selected_nodes(payload, canvas_doc):
    selected = payload.get("selectedNodeIds") or []
    if not selected:
        return
    owned = {(node.get("id") or "") for node in canvas_doc.get("nodes") or []}
    for node_id in selected:
        if node_id not in owned:
            raise AdmissionError(400, "选中的对象不属于当前画布: " + node_id)


def turn_input(payload, references):
    """组装回合入参：额外画布只进读取范围，不进写范围。

    技能 pin 进回合记录（撤销/重放的身份比对要用），附件随回合带上供上下文渲染。
    """
    return {"permission_mode": payload["permissionMode"],
            **({"selected_model": payload["selectedModel"]} if payload.get("selectedModel") else {}),
            **({"design_action": payload["designAction"]} if "designAction" in payload else {}),
            "plan_mode": bool(payload.get("planMode")),
            "selected_node_ids": payload.get("selectedNodeIds") or [],
            "asset_ids": [item["id"] for item in references if item["kind"] == "asset"],
            "canvas_ids": [item["id"] for item in references if item["kind"] == "canvas"],
            "references": references,
            "skill_pins": payload.get("skills") or [],
            "attachments": payload.get("attachments") or []}