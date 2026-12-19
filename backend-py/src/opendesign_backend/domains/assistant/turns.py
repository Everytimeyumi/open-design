"""assistant turns 核心。

回合是业务轮次：Document 是 turn 前画布快照（非聊天 transcript）。turn 守卫
verify_open_turn_in_tx 与 agent_op_records 同事务，拒绝 settled/undone/foreign/canvas 不符
/只读轮次，并为跨画布写补快照。undo/continuations/change 重建在 B2 后续与 B10。
"""
import json
from dataclasses import dataclass, field

from ..library import _canvas_media_references
from ...runtime.dbutil import _db_now, _tx

PERMISSION_CANVAS = "canvas"
PERMISSION_READ_ONLY = "read-only"
PERMISSION_FULL_ACCESS = "full-access"
STATE_OPEN = "open"
STATE_SETTLED = "settled"


class TurnError(Exception):
    def __init__(self, reason, message=""):
        super().__init__(message or reason)
        self.reason = reason
        self.message = message or reason


def mode(value):
    return value or PERMISSION_CANVAS


def valid_mode(value):
    return mode(value) in (PERMISSION_CANVAS, PERMISSION_READ_ONLY, PERMISSION_FULL_ACCESS)


def normalize_turn_id(turn_id):
    trimmed = (turn_id or "").strip()
    if not trimmed or len(trimmed) > 64:
        return ""
    if any(not (("0" <= c <= "9") or ("a" <= c <= "f")) for c in trimmed):
        return ""
    return trimmed


def require_actor(user_id, canvas_id):
    if not (user_id or "").strip() or not (canvas_id or "").strip():
        raise TurnError("turn_identity_required", "助手回合需要用户和画布身份")


def unique_sorted(values):
    seen, out = set(), []
    for value in values or []:
        trimmed = (value or "").strip()
        if trimmed and trimmed not in seen:
            seen.add(trimmed)
            out.append(trimmed)
    return sorted(out)


def document_revision(doc):
    value = doc.get("revision") if isinstance(doc, dict) else None
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def associated_references(raw):
    assets = []
    try:
        for ref in _canvas_media_references(raw):
            aid = (ref.get("asset_id") or "").strip()
            if aid:
                assets.append(aid)
    except (ValueError, TypeError):
        pass
    tasks = []
    try:
        payload = json.loads(raw)
        for node in payload.get("nodes", []):
            batch = (node.get("metadata") or {}).get("generationBatch") or {}
            for tid in (batch.get("taskId"), (batch.get("agentGenerationContinuation") or {}).get("taskId")):
                if (tid or "").strip():
                    tasks.append(tid.strip())
    except (ValueError, TypeError, AttributeError):
        pass
    return unique_sorted(assets), unique_sorted(tasks)


@dataclass
class Record:
    turn_id: str = ""
    user_id: str = ""
    canvas_id: str = ""
    permission_mode: str = PERMISSION_CANVAS
    revision_before: int = 0
    state: str = STATE_OPEN
    created_at: str = ""
    selected_node_ids: list = field(default_factory=list)
    referenced_asset_ids: list = field(default_factory=list)
    referenced_canvas_ids: list = field(default_factory=list)
    associated_asset_ids: list = field(default_factory=list)
    associated_task_ids: list = field(default_factory=list)
    skill_pins: list = field(default_factory=list)
    undone: bool = False
    continuation_invalidated: bool = False
    canvas_snapshots: dict = field(default_factory=dict)
    change: dict = None
    document: bytes = b""
    durable_session_id: str = ""
    generation_authorization_json: str = ""

    def effective_state(self):
        return self.state.strip() or STATE_SETTLED

    def same_begin_scope(self, user_id, canvas_id, inp):
        return (self.user_id == user_id and self.canvas_id == canvas_id
                and mode(self.permission_mode) == mode(inp.get("permission_mode"))
                and unique_sorted(self.selected_node_ids) == unique_sorted(inp.get("selected_node_ids"))
                and unique_sorted(self.referenced_asset_ids) == unique_sorted(inp.get("asset_ids"))
                and unique_sorted(self.referenced_canvas_ids) == unique_sorted(inp.get("canvas_ids")))


def _loads_list(value):
    try:
        parsed = json.loads(value) if value else []
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def record_from_row(row):
    return Record(
        turn_id=row["turn_id"], user_id=row["user_id"], canvas_id=row["canvas_id"],
        permission_mode=row["permission_mode"] or PERMISSION_CANVAS,
        revision_before=row["revision_before"] or 0, state=row["state"] or STATE_SETTLED,
        created_at=row["created_at"] or "",
        selected_node_ids=_loads_list(row["selected_node_ids"]),
        referenced_asset_ids=_loads_list(row["referenced_asset_ids"]),
        referenced_canvas_ids=_loads_list(row["referenced_canvas_ids"]),
        associated_asset_ids=_loads_list(row["associated_asset_ids"]),
        associated_task_ids=_loads_list(row["associated_task_ids"]),
        skill_pins=_loads_list(row["skill_pins_json"]),
        undone=bool(row["undone"]), continuation_invalidated=bool(row["continuation_invalidated"]),
        canvas_snapshots=json.loads(row["canvas_snapshots_json"]) if row["canvas_snapshots_json"] else {},
        change=json.loads(row["change_json"]) if row["change_json"] else None,
        document=(row["document"] or "").encode("utf-8"),
        durable_session_id=row["durable_session_id"] or "",
        generation_authorization_json=row["generation_authorization_json"] or "")


def _row(conn, turn_id):
    row = conn.execute("SELECT * FROM assistant_turns WHERE turn_id = ? LIMIT 1", (turn_id,)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM assistant_turns LIMIT 0").description]
    return dict(zip(columns, row))


def _insert(conn, rec, now):
    conn.execute(
        "INSERT INTO assistant_turns (turn_id, user_id, canvas_id, permission_mode, revision_before, "
        "state, created_at, updated_at, selected_node_ids, referenced_asset_ids, referenced_canvas_ids, "
        "associated_asset_ids, associated_task_ids, skill_pins_json, undone, continuation_invalidated, "
        "canvas_snapshots_json, change_json, document, durable_session_id, generation_authorization_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rec.turn_id, rec.user_id, rec.canvas_id, rec.permission_mode, rec.revision_before,
         rec.state, rec.created_at or now, now, json.dumps(rec.selected_node_ids),
         json.dumps(rec.referenced_asset_ids), json.dumps(rec.referenced_canvas_ids),
         json.dumps(rec.associated_asset_ids), json.dumps(rec.associated_task_ids),
         json.dumps(rec.skill_pins), int(rec.undone), int(rec.continuation_invalidated),
         json.dumps(rec.canvas_snapshots), json.dumps(rec.change) if rec.change else "",
         rec.document.decode("utf-8"), rec.durable_session_id, rec.generation_authorization_json))


def _persist(conn, rec, now):
    conn.execute("UPDATE assistant_turns SET canvas_snapshots_json = ?, change_json = ?, "
                 "continuation_invalidated = ?, updated_at = ? WHERE turn_id = ?",
                 (json.dumps(rec.canvas_snapshots), json.dumps(rec.change) if rec.change else "",
                  int(rec.continuation_invalidated), now, rec.turn_id))


def begin(conn, user_id, canvas_id, turn_id, inp, canvas_reader, session_id=""):
    require_actor(user_id, canvas_id)
    tid = normalize_turn_id(turn_id)
    if not tid:
        raise TurnError("turn_not_found", "轮次标识无效")
    if not valid_mode(inp.get("permission_mode")):
        raise TurnError("invalid_permission_mode", "助手权限无效")
    now = _db_now()
    with _tx(conn):
        existing_row = _row(conn, tid)
        if existing_row is not None:
            existing = record_from_row(existing_row)
            if not existing.same_begin_scope(user_id, canvas_id, inp):
                raise TurnError("turn_id_conflict", "轮次身份冲突")
            return existing.revision_before
        raw = canvas_reader(conn, user_id, canvas_id)
        doc = json.loads(raw)
        assets, tasks = associated_references(raw)
        rec = Record(turn_id=tid, user_id=user_id, canvas_id=canvas_id,
                     permission_mode=mode(inp.get("permission_mode")),
                     revision_before=document_revision(doc), state=STATE_OPEN, created_at=now,
                     selected_node_ids=unique_sorted(inp.get("selected_node_ids")),
                     referenced_asset_ids=unique_sorted(inp.get("asset_ids")),
                     referenced_canvas_ids=unique_sorted(inp.get("canvas_ids")),
                     associated_asset_ids=assets, associated_task_ids=tasks,
                     skill_pins=inp.get("skill_pins") or [], document=raw,
                     durable_session_id=session_id or "")
        if session_id:
            busy = conn.execute(
                "SELECT 1 FROM assistant_turns WHERE user_id=? AND durable_session_id=? "
                "AND state=? AND undone=0 AND turn_id<>? LIMIT 1",
                (user_id, session_id, STATE_OPEN, tid),
            ).fetchone()
            if busy is not None:
                raise TurnError("session_busy", "这一轮还在进行，请先停止或等它结束")
        _insert(conn, rec, now)
        return rec.revision_before


def _continuation_turn_allowed(conn, rec):
    if rec.continuation_invalidated:
        raise TurnError("continuation_intent_changed", "本轮助手意图已变化")


def verify_open_turn_in_tx(conn, user_id, turn_id, canvas_id, canvas_reader):
    """turn 守卫：与 agent_op_records 同事务调用。空 turn_id 放行（CLI/MCP）。"""
    if not (turn_id or "").strip():
        return
    require_actor(user_id, canvas_id)
    tid = normalize_turn_id(turn_id)
    if not tid:
        raise TurnError("turn_not_found", "轮次标识无效")
    row = _row(conn, tid)
    if row is None:
        raise TurnError("turn_not_open", "这一轮不存在或已结束")
    rec = record_from_row(row)
    if (rec.user_id != user_id
            or (rec.canvas_id != canvas_id and mode(rec.permission_mode) != PERMISSION_FULL_ACCESS)
            or rec.undone or rec.effective_state() != STATE_OPEN):
        raise TurnError("turn_not_open", "这一轮不存在或已结束")
    _continuation_turn_allowed(conn, rec)
    now = _db_now()
    updated = conn.execute("UPDATE assistant_turns SET updated_at = ? WHERE turn_id = ? AND user_id = ? "
                           "AND state = ? AND undone = 0", (now, tid, user_id, STATE_OPEN))
    if updated.rowcount != 1:
        raise TurnError("turn_not_open", "这一轮不存在或已结束")
    if mode(rec.permission_mode) == PERMISSION_READ_ONLY:
        raise TurnError("scope_denied", "本轮助手只能读取")
    if canvas_id not in rec.canvas_snapshots:
        if canvas_id == rec.canvas_id:
            raw = rec.document
            rev = rec.revision_before
        else:
            raw = canvas_reader(conn, user_id, canvas_id)
            rev = document_revision(json.loads(raw))
        rec.canvas_snapshots[canvas_id] = {"revisionBefore": rev, "document": raw.decode("utf-8")}
        _persist(conn, rec, now)


def finalize(conn, turn_id):
    """最小终态：标记 settled。完整 change_from_receipts/continuation done 随 B10。"""
    tid = normalize_turn_id(turn_id)
    if not tid:
        return
    with _tx(conn):
        row = _row(conn, tid)
        if row is None:
            return
        rec = record_from_row(row)
        if rec.undone or rec.effective_state() == STATE_SETTLED:
            return
        conn.execute("UPDATE assistant_turns SET state = ?, updated_at = ? WHERE turn_id = ?",
                     (STATE_SETTLED, _db_now(), tid))


def scope_for_host(conn, user_id, turn_id):
    if not (user_id or "").strip() or not normalize_turn_id(turn_id):
        return None
    row = _row(conn, normalize_turn_id(turn_id))
    if row is None:
        return None
    rec = record_from_row(row)
    if rec.user_id != user_id or rec.undone or rec.effective_state() != STATE_OPEN:
        return None
    _continuation_turn_allowed(conn, rec)
    return {"permissionMode": mode(rec.permission_mode), "canvasId": rec.canvas_id,
            "assetIds": unique_sorted(rec.referenced_asset_ids + rec.associated_asset_ids),
            "canvasIds": unique_sorted(rec.referenced_canvas_ids),
            "taskIds": unique_sorted(rec.associated_task_ids), "skillPins": rec.skill_pins}


def _succeeded_by_turn(conn, user_id, turn_id):
    rows = conn.execute("SELECT * FROM agent_op_records WHERE user_id = ? AND turn_id = ? "
                        "AND status = 'succeeded' ORDER BY created_at ASC", (user_id, turn_id)).fetchall()
    columns = [d[0] for d in conn.execute("SELECT * FROM agent_op_records LIMIT 0").description]
    return [dict(zip(columns, r)) for r in rows]


def undo_turn(conn, user_id, canvas_id, turn_id, canvas_reader):
    """撤销：重建 change→校验画布未再改→恢复 turn 前置文档为新 revision→标记 undone。"""
    from ..canvas import projects as canvas_projects
    from .turns_change import change_from_receipts
    require_actor(user_id, canvas_id)
    tid = normalize_turn_id(turn_id)
    if not tid:
        raise TurnError("turn_not_found", "轮次不存在")
    row = _row(conn, tid)
    if row is None:
        raise TurnError("turn_not_found", "轮次不存在")
    rec = record_from_row(row)
    if rec.user_id != user_id or rec.canvas_id != canvas_id:
        raise TurnError("turn_not_found", "轮次不存在")
    if rec.undone:
        raise TurnError("turn_already_undone", "这一轮已经撤销过了")
    receipts = _succeeded_by_turn(conn, user_id, tid)
    change = rec.change or change_from_receipts(
        {"turnId": tid, "canvasId": canvas_id, "revisionBefore": rec.revision_before}, receipts)
    if change is None:
        raise TurnError("turn_has_no_change", "这一轮没有改动画布")
    current = canvas_reader(conn, user_id, canvas_id)
    current_revision = document_revision(json.loads(current))
    if current_revision != change.get("revisionAfter") or change.get("revisionBefore") != rec.revision_before:
        raise TurnError("canvas_changed_since_turn", "画布在这一轮之后又被改过，已停止撤销")
    restored = json.loads(rec.document)
    restored["id"] = canvas_id
    restored["revision"] = current_revision
    summary = canvas_projects.upsert_canvas_project(conn, user_id, json.dumps(restored).encode("utf-8"))
    with _tx(conn):
        conn.execute("UPDATE assistant_turns SET undone = 1, change_json = ?, updated_at = ? WHERE turn_id = ?",
                     (json.dumps(change), _db_now(), tid))
    return summary["revision"]


def history_state(conn, user_id, canvas_id, turn_id):
    """历史读模型：进行中且未撤销的轮次按回执重建 change，不 settle。

    缺身份或陌生轮次一律读不到（返回 None）。
    """
    if not normalize_turn_id(turn_id):
        return None
    try:
        require_actor(user_id, canvas_id)
    except TurnError:
        return None
    row = _row(conn, turn_id)
    if row is None:
        return None
    rec = record_from_row(row)
    if rec.user_id != user_id or rec.canvas_id != canvas_id:
        return None
    change = rec.change
    if rec.effective_state() == STATE_OPEN and not rec.undone:
        from .turns_change import change_from_receipts
        change = change_from_receipts(
            {"turnId": rec.turn_id, "canvasId": rec.canvas_id, "revisionBefore": rec.revision_before},
            _succeeded_by_turn(conn, user_id, rec.turn_id))
    return {"continuationInvalidated": rec.continuation_invalidated, "undone": rec.undone,
            "change": change, "permissionMode": mode(rec.permission_mode), "skillPins": rec.skill_pins}
