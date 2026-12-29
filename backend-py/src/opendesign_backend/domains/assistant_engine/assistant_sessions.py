"""助手会话自持。

会话与历史由本模块自持：单当前会话指针（assistant_sessions.current）、标题取首轮 userText
前 40 字、updatedAt 取末轮 createdAt、turnCount 取留痕条数。删除当前会话后回退到最近一条，
无剩余则清空指针。busy 判定取本进程在跑的 turn（engine_registry），只在进程内成立。
"""
from datetime import datetime, timezone

from ..assistant import turns as assistant_turns
from ..projects import _tx
from ...runtime.dbutil import _db_now
from . import assistant_agent_state, engine_registry

_TITLE_CHARS = 40

# publicDurableTurn 白名单：历史/turn_end 共用，
# 流式专有键（type/persistence）不进历史投影。
_PUBLIC_TURN_KEYS = ("selectedModel", "permissionMode", "turnId", "requestId", "submissionId", "continuationId",
                     "userText", "selectedNodeIds", "attachments", "skills", "references",
                     "supplements", "supplementInputs", "createdAt", "reply", "toolCalls",
                     "change", "proposals", "scriptProposals", "plan", "planMode", "reasoning",
                     "cancelled", "error", "errorReason", "sessionId", "status",
                     "agentId", "agentName", "agentKind", "delegations")


class SessionError(Exception):
    def __init__(self, reason, message="", status=409):
        super().__init__(reason)
        self.reason = reason
        self.message = message
        self.status = status


def session_title(turns):
    for turn in turns:
        text = (turn.get("userText") or "").strip()
        if text:
            return text[:_TITLE_CHARS]
    return ""


def current_session_id(conn, user_id, canvas_id):
    row = conn.execute("SELECT session_id FROM assistant_sessions WHERE user_id = ? AND canvas_id = ? "
                       "AND current = 1 LIMIT 1", (user_id, canvas_id)).fetchone()
    return row[0] if row else ""


def _owned_row(conn, user_id, canvas_id, session_id):
    return conn.execute("SELECT session_id FROM assistant_sessions WHERE user_id = ? AND canvas_id = ? "
                        "AND session_id = ? LIMIT 1", (user_id, canvas_id, session_id)).fetchone()


def owned(conn, user_id, canvas_id, session_id):
    """会话归属判定（记忆类端点用）：只看归属，不要求是当前会话。"""
    return bool(session_id) and _owned_row(conn, user_id, canvas_id, session_id) is not None


def _demote(conn, user_id, canvas_id):
    conn.execute("UPDATE assistant_sessions SET current = 0 WHERE user_id = ? AND canvas_id = ?",
                 (user_id, canvas_id))


def create(conn, user_id, canvas_id, session_id=None, title=""):
    return assistant_agent_state.create_session(conn, user_id, canvas_id, session_id, title)


def ensure_current(conn, user_id, canvas_id):
    return current_session_id(conn, user_id, canvas_id) or create(conn, user_id, canvas_id)


def resolve_for_chat(conn, user_id, canvas_id, session_id=""):
    """解析 chat 要用的会话。

    显式会话必须就是当前指针（不能借旧会话偷偷提交），且该会话没有在跑的轮次。
    """
    if not session_id:
        return ensure_current(conn, user_id, canvas_id)
    if not _owned_row(conn, user_id, canvas_id, session_id):
        raise SessionError("session_not_found", "会话不存在", status=404)
    if current_session_id(conn, user_id, canvas_id) != session_id:
        raise SessionError("session_not_current", "该会话不是当前会话")
    _reject_busy(session_id)
    return session_id


def touch(conn, session_id):
    assistant_agent_state.ensure_tables(conn)
    with _tx(conn):
        conn.execute("UPDATE assistant_sessions SET updated_at = ? WHERE session_id = ?",
                     (_db_now(), session_id))


def _iso(value):
    """存储是 sqlite 本地时间戳；宿主收到的是 UTC 毫秒串，出口统一转换。"""
    if not value:
        return value
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return value
    dt = dt.astimezone(timezone.utc)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{dt.microsecond // 1000:03d}Z"


def view(conn, user_id, canvas_id):
    """GET /assistant/sessions 的 data：currentSessionId + durable 形状条目（按 updatedAt 倒序）。"""
    assistant_agent_state.ensure_tables(conn)
    rows = conn.execute("SELECT session_id, title, created_at, updated_at FROM assistant_sessions "
                        "WHERE user_id = ? AND canvas_id = ? ORDER BY updated_at DESC",
                        (user_id, canvas_id)).fetchall()
    ids = [r[0] for r in rows]
    counts = assistant_agent_state.turn_count(conn, ids)
    sessions = []
    for row in rows:
        sid = row[0]
        turns = assistant_agent_state.list_turns(conn, sid)
        sessions.append({"sessionId": sid, "kind": "durable",
                         "title": (row[1] or "") or session_title(turns),
                         "updatedAt": _iso((turns[-1].get("createdAt") if turns else "") or row[3] or ""),
                         "turnCount": counts.get(sid, len(turns))})
    sessions.sort(key=lambda item: item["updatedAt"] or "", reverse=True)
    # 宿主无当前会话时返回 null，不是空串。
    return {"currentSessionId": current_session_id(conn, user_id, canvas_id) or None, "sessions": sessions}


def activate(conn, user_id, canvas_id, session_id):
    if not _owned_row(conn, user_id, canvas_id, session_id):
        raise SessionError("session_not_found", "会话不存在", status=404)
    _reject_busy(session_id)
    with _tx(conn):
        _demote(conn, user_id, canvas_id)
        conn.execute("UPDATE assistant_sessions SET current = 1 WHERE session_id = ?", (session_id,))
    return session_id


def remove(conn, user_id, canvas_id, session_id):
    _reject_busy(session_id)
    if not _owned_row(conn, user_id, canvas_id, session_id):
        raise SessionError("session_not_found", "会话不存在", status=404)
    was_current = current_session_id(conn, user_id, canvas_id) == session_id
    with _tx(conn):
        conn.execute("DELETE FROM assistant_sessions WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM assistant_agent_states WHERE session_id = ?", (session_id,))
    assistant_agent_state.delete_agent_contexts(conn, session_id)
    assistant_agent_state.delete_turns(conn, session_id)
    if was_current:
        remaining = view(conn, user_id, canvas_id)["sessions"]
        if remaining:
            with _tx(conn):
                _demote(conn, user_id, canvas_id)
                conn.execute("UPDATE assistant_sessions SET current = 1 WHERE session_id = ?",
                             (remaining[0]["sessionId"],))
    # 宿主需要删除后的当前指针，无会话时 null，与本次删的是否当前会话无关。
    return {"deleted": True, "sessionId": session_id,
            "currentSessionId": current_session_id(conn, user_id, canvas_id) or None}


def _reject_busy(session_id):
    if engine_registry.get_by_session(session_id) is not None:
        raise SessionError("session_busy", "这一轮还在进行，请先停止或等它结束")


def _enrich(conn, user_id, canvas_id, turn):
    """历史轮次的二次改写：先删 proposalsInvalidated，再补 outputs/状态字段。

    outputs 恒有键（即使为空也注入）。渲染产出与画布导出回执两条来源分别属于
    B7 渲染归属与 B11 canvas.project.export，尚未实现，故当前恒为空列表而非省略键。
    """
    from .assistant_generation_proposals import project_generation_proposals
    turn = dict(turn)
    if "proposals" in turn:
        turn["proposals"] = project_generation_proposals(conn, user_id, canvas_id, turn["proposals"])
    item = {k: turn[k] for k in _PUBLIC_TURN_KEYS if k in turn}
    item.pop("proposalsInvalidated", None)
    item["outputs"] = []
    if "createdAt" in item:
        item["createdAt"] = _iso(item["createdAt"])
    turn_id = (item.get("turnId") or "").strip()
    state = assistant_turns.history_state(conn, user_id, canvas_id, turn_id) if turn_id else None
    if state is not None:
        item["proposalsInvalidated"] = state["continuationInvalidated"]
        item["undone"] = state["undone"]
        item["change"] = state["change"]
        item["permissionMode"] = state["permissionMode"]
    return item


def history(conn, user_id, canvas_id, session_id="", data_dir=None):
    """GET /assistant/history 的 data：{sessionId, turns[], active, plan?, pausedTurnReason?}。

    active 取本进程进行中的投影（streamed/reasoning/lifecycle 与流内同形）；
    跨进程重启后在跑的轮次不存在：模型不可恢复（transient reason）时结算为 unanswered 并回
    pausedTurnReason，active=null。
    """
    assistant_agent_state.ensure_tables(conn)
    sid = session_id or current_session_id(conn, user_id, canvas_id)
    if not session_id and not sid:
        # 宿主无会话时返回 {sessionId:null, turns:[]}，不带 active 键。
        return {"sessionId": None, "turns": []}
    if not _owned_row(conn, user_id, canvas_id, sid):
        raise SessionError("session_not_found", "会话不存在", status=404)
    stored = assistant_agent_state.list_turns(conn, sid)
    turns = [_enrich(conn, user_id, canvas_id, turn) for turn in stored]
    live = engine_registry.live_by_session(sid)
    active = None
    plan = None
    payload_paused = None
    if live is not None:
        active = _enrich(conn, user_id, canvas_id, live.snapshot())
        active["requestId"] = active.get("turnId") or ""
        active["streamed"] = live.text
        if live.plan is not None:
            plan = live.plan
    elif stored:
        last = stored[-1]
        if (last.get("status") or "") == "open":
            paused_reason = _unresumable_reason(data_dir)
            if paused_reason:
                settled = dict(last)
                settled["status"] = "unanswered"
                settled["error"] = None
                settled["errorReason"] = None
                assistant_agent_state.record_turn(conn, sid, user_id, canvas_id,
                                                  settled.get("turnId") or "", settled,
                                                  request_id=settled.get("requestId") or "")
                turns[-1] = _enrich(conn, user_id, canvas_id, settled)
                payload_paused = paused_reason
            else:
                active = _enrich(conn, user_id, canvas_id, last)
        plan = last.get("plan")
    if plan is None:
        for turn in reversed(stored):
            if turn.get("plan"):
                plan = turn["plan"]
                break
    payload = {"sessionId": sid, "turns": turns, "active": active}
    # 停泊的问询不在轮次投影里（白名单不含它）：刷新后要靠这一项把问询卡片恢复出来。
    pending = assistant_agent_state.pending_question(conn, sid)
    if pending:
        payload["pendingQuestion"] = pending
    pending_confirm = assistant_agent_state.pending_confirm(conn, sid)
    if pending_confirm:
        payload["pendingConfirm"] = pending_confirm
    if payload_paused:
        payload["pausedTurnReason"] = payload_paused
    if plan:
        payload["plan"] = plan
    return payload


_TRANSIENT_UNRESUMABLE = {"model_unavailable_for_resume", "turn_model_frozen", "model_not_configured"}


def _unresumable_reason(data_dir):
    """重启后模型不可恢复时给出暂停原因：命中不可恢复集合即回该 reason，否则 None。"""
    if not data_dir:
        return "model_not_configured"
    from ..assistant.provider import resolve_assistant_provider
    _, reason = resolve_assistant_provider(data_dir)
    return reason if reason in _TRANSIENT_UNRESUMABLE else None
