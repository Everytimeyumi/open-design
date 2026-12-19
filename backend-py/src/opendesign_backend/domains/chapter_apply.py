"""章节生成结果写入（chapter_apply）：来源任务校验 + 幂等回执 + 回执查询。"""
import json

from ..kernel.errors import AppError
from .operations import OperationError, Struct, encode_struct, payload_hash, run
from .projects import _first, _owned, _rows

OP_ID_PREFIX = "chapter-apply:"
OP_STORYBOARD = "project.chapter.storyboard.apply"
OP_CHARACTERS = "project.chapter.characters.apply"
_STORYBOARD_TASK_SOURCE = "short-drama-chapter-storyboard"
_CHARACTER_TASK_OPERATION = "chapter_character_breakdown"
_MAX_RECEIPT_QUERY = 100


def _metadata(input_json):
    try:
        doc = json.loads(input_json or "")
    except ValueError:
        return {}
    metadata = doc.get("metadata") if isinstance(doc, dict) else None
    return metadata if isinstance(metadata, dict) else {}


def _metadata_string(metadata, key):
    value = metadata.get(key)
    return value.strip() if isinstance(value, str) else ""


def _revision_struct(rev):
    return Struct([("plotDescription", rev["plotDescription"]), ("action", rev["action"]),
                   ("dialogue", rev["dialogue"]), ("shotSize", rev["shotSize"]),
                   ("cameraAngle", rev["cameraAngle"]), ("cameraMovement", rev["cameraMovement"]),
                   ("durationMs", rev["durationMs"]), ("imagePrompt", rev["imagePrompt"]),
                   ("videoPrompt", rev["videoPrompt"]), ("negativePrompt", rev["negativePrompt"]),
                   ("continuityNotes", rev["continuityNotes"]), ("actionBeats", rev["actionBeats"])])


def storyboard_payload(unit_id, shots):
    items = []
    for shot in shots:
        items.append(Struct([("title", (shot["title"] or "").strip()),
                             ("description", (shot["description"] or "").strip()),
                             ("durationMs", shot["durationMs"]),
                             ("revision", _revision_struct(shot["revision"])),
                             ("assetVersionIds", shot["assetVersionIds"])]))
    return Struct([("unitId", unit_id), ("shots", items)])


def characters_payload(req):
    items = []
    for candidate in req["candidates"] or []:
        items.append(Struct([("unitId", (candidate["unitId"] or "").strip()),
                             ("shotId", (candidate["shotId"] or "").strip()),
                             ("name", (candidate["name"] or "").strip()),
                             ("category", (candidate["category"] or "").strip()),
                             ("details", candidate["details"])]))
    return Struct([("source", (req["source"] or "").strip()), ("candidates", items)])


def resolve_source(conn, user_id, project_id, unit_id, source_task_id, kind, payload):
    task_id = (source_task_id or "").strip()
    if not task_id:
        return None
    try:
        task = _first(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                      (task_id, user_id))
    except Exception:
        raise AppError(404, "找不到对应的生成任务", reason="not_found")
    if task["status"] != "succeeded":
        raise AppError(400, "生成尚未完成，不能写入结果")
    metadata = _metadata(task["input_json"])
    task_project_id = (task["project_id"] or "").strip()
    if not task_project_id:
        task_project_id = _metadata_string(metadata, "domainProjectId")
    if task_project_id != project_id:
        raise AppError(403, "不能把其他项目的生成结果写入本章", reason="forbidden")
    task_chapter_id = _metadata_string(metadata, "chapterId")
    if not task_chapter_id:
        raise AppError(403, "不能把缺少章节身份的生成结果写入本章", reason="forbidden")
    if unit_id and task_chapter_id != unit_id:
        raise AppError(403, "不能把其他章节的生成结果写入本章", reason="forbidden")
    if kind == "storyboard":
        if _metadata_string(metadata, "source") != _STORYBOARD_TASK_SOURCE \
                and (task["operation"] or "").strip() != "storyboard":
            raise AppError(403, "不能把其他类型的生成结果写入本章分镜", reason="forbidden")
    elif _metadata_string(metadata, "operation") != _CHARACTER_TASK_OPERATION:
        raise AppError(403, "不能把其他类型的生成结果写入本章资产", reason="forbidden")
    op = OP_CHARACTERS if kind == "characters" else OP_STORYBOARD
    encoded = encode_struct(payload)
    return {"task_id": task["id"], "unit_id": task_chapter_id, "op_id": OP_ID_PREFIX + task["id"],
            "op": op, "payload_hash": payload_hash(op, encoded)}


def _shot_struct(shot):
    pairs = [("id", shot["id"]), ("projectId", shot["project_id"]), ("unitId", shot["unit_id"])]
    if shot.get("current_revision_id"):
        pairs.append(("currentRevisionId", shot["current_revision_id"]))
    pairs += [("title", shot["title"]), ("description", shot["description"]),
              ("position", shot["position"]), ("durationMs", shot["duration_ms"]),
              ("status", shot["status"]), ("createdAt", shot["created_at_rfc"]),
              ("updatedAt", shot["updated_at_rfc"])]
    return Struct(pairs)


def marshal_receipt(task_id, project_id, unit_id, kind, shots=None, candidates=None):
    pairs = [("taskId", task_id), ("projectId", project_id), ("unitId", unit_id), ("kind", kind)]
    if shots:
        pairs.append(("shots", [_shot_struct(shot) for shot in shots]))
    if candidates:
        pairs.append(("candidates", candidates))
    return encode_struct(Struct(pairs))


def parse_receipt(raw):
    try:
        stored = json.loads(raw)
    except ValueError:
        raise AppError(500, "已写入回执无法读取")
    if not isinstance(stored, dict):
        raise AppError(500, "已写入回执无法读取")
    return stored


def map_chapter_apply_error(exc):
    if isinstance(exc, OperationError):
        message = exc.message
        status = exc.http_status()
        app_code = status
        if exc.reason == "operation_id_reused_with_different_payload":
            message = "这份结果已经按另一份内容写入，不能再覆盖"
            app_code = 40901
        elif exc.reason == "operation_in_progress":
            message = "同一写入正在进行，请稍后重试"
        return AppError(status, message, code=app_code, reason=exc.reason)
    return exc


def chapter_apply_receipts(conn, user_id, project_id, task_ids):
    _owned(conn, user_id, project_id)
    op_ids = []
    seen = set()
    for raw in task_ids:
        task_id = (raw or "").strip()
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        op_ids.append(OP_ID_PREFIX + task_id)
        if len(op_ids) >= _MAX_RECEIPT_QUERY:
            break
    receipts = []
    if not op_ids:
        return receipts
    ph = ",".join("?" * len(op_ids))
    records = _rows(conn, f"SELECT * FROM agent_op_records WHERE user_id = ? AND op_id IN ({ph}) "
                          "AND status = 'succeeded'", [user_id] + op_ids)
    for record in records:
        if record["op"] == OP_STORYBOARD:
            kind = "storyboard"
        elif record["op"] == OP_CHARACTERS:
            kind = "characters"
        else:
            continue
        task_id = record["op_id"][len(OP_ID_PREFIX):] if record["op_id"].startswith(OP_ID_PREFIX) else ""
        if not task_id or task_id == record["op_id"]:
            continue
        try:
            stored = json.loads(record["result_json"] or "")
        except ValueError:
            stored = None
        if not isinstance(stored, dict) or stored.get("taskId") != task_id \
                or not stored.get("unitId") or stored.get("kind") != kind \
                or not stored.get("projectId"):
            raise AppError(500, "已保存的写入记录无法读取，请稍后重试")
        if stored["projectId"] != project_id:
            continue
        receipts.append({"taskId": task_id, "op": record["op"], "kind": kind, "applied": True})
    return receipts