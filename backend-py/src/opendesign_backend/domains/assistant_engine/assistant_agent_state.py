"""AgentScope 会话/状态持久化：AgentState 落 SQLite，跨请求与重启恢复。

表结构资产 runtime/schema_v30.sql：开库时由 runtime.schema.apply_agent_schema 幂等建立，
本模块的 ensure_tables 只为直连 sqlite 的测试/脚本路径兜底（同一资产，不留第二份 DDL）。
会话 id 保留 durable:<uuid> 形状作 opId 前缀，重启后幂等键不漂移。
状态信封带 engine_version，升级时 adapter 迁移 shim 处理 schema 漂移。
"""
import json
import uuid
from pathlib import Path

from ...runtime import schema as _schema
from ..projects import _tx
from ...runtime.dbutil import _db_now

_AGENT_DDL = Path(__file__).resolve().parents[2] / "runtime" / _schema.AGENT_DDL_NAME


def ensure_tables(conn):
    _schema.apply_agent_schema(conn, _AGENT_DDL)


def new_session_id():
    # 宿主校验 ^durable:[a-f0-9-]{36}$，
    # 会话 id 形状必须逐字一致，否则跨运行时历史/opId 前缀对不上。
    return "durable:" + str(uuid.uuid4())


def create_session(conn, user_id, canvas_id, session_id=None, title=""):
    """新建即独占当前指针（宿主以 current.json 记当前会话：一个画布只有一个当前会话）。"""
    sid = session_id or new_session_id()
    ensure_tables(conn)
    now = _db_now()
    with _tx(conn):
        conn.execute("UPDATE assistant_sessions SET current = 0 WHERE user_id = ? AND canvas_id = ?",
                     (user_id, canvas_id))
        conn.execute("INSERT OR IGNORE INTO assistant_sessions (user_id, canvas_id, session_id, "
                     "current, title, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                     (user_id, canvas_id, sid, 1, title, now, now))
        conn.execute("UPDATE assistant_sessions SET current = 1 WHERE session_id = ?", (sid,))
    return sid


def load_state(conn, session_id):
    ensure_tables(conn)
    row = conn.execute("SELECT state_json FROM assistant_agent_states WHERE session_id = ? LIMIT 1",
                       (session_id,)).fetchone()
    if row is None or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


def save_state(conn, session_id, user_id, state_blob, reply_id="", parked_tool_calls=None):
    ensure_tables(conn)
    now = _db_now()
    with _tx(conn):
        conn.execute("INSERT INTO assistant_agent_states (session_id, user_id, state_json, reply_id, "
                     "parked_tool_calls_json, updated_at) VALUES (?,?,?,?,?,?) "
                     "ON CONFLICT(session_id) DO UPDATE SET state_json=excluded.state_json, "
                     "reply_id=excluded.reply_id, parked_tool_calls_json=excluded.parked_tool_calls_json, "
                     "updated_at=excluded.updated_at",
                     (session_id, user_id, json.dumps(state_blob), reply_id,
                      json.dumps(parked_tool_calls or []), now))


def record_turn(conn, session_id, user_id, canvas_id, turn_id, payload, request_id=""):
    """落轮次留痕（publicDurableTurn 投影）；重复收尾只覆盖载荷、保住首次 createdAt。"""
    ensure_tables(conn)
    now = _db_now()
    stored = dict(payload)
    with _tx(conn):
        old = conn.execute("SELECT created_at FROM assistant_turn_records WHERE turn_id = ?",
                           (turn_id,)).fetchone()
        stored.setdefault("createdAt", old[0] if old else now)
        conn.execute(
            "INSERT INTO assistant_turn_records (turn_id, session_id, user_id, canvas_id, request_id, "
            "payload_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(turn_id) DO UPDATE SET payload_json = excluded.payload_json, "
            "request_id = excluded.request_id, updated_at = excluded.updated_at",
            (turn_id, session_id, user_id, canvas_id, request_id,
             json.dumps(stored, ensure_ascii=False), stored["createdAt"], now))
    return stored


def list_turns(conn, session_id, limit=0):
    """按时间升序返回轮次载荷（turns 顺序即提交顺序，updatedAt 取末条 createdAt）。"""
    ensure_tables(conn)
    # 旧续跑时间截断到整秒。同秒使用首次留痕顺序，与恢复入口保持一致。
    sql = ("SELECT payload_json FROM assistant_turn_records WHERE session_id = ? "
           "ORDER BY strftime('%s', created_at) ASC, rowid ASC")
    args = [session_id]
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    out = []
    for row in conn.execute(sql, args).fetchall():
        try:
            out.append(json.loads(row[0]))
        except ValueError:
            continue
    return out


def turn_count(conn, session_ids):
    if not session_ids:
        return {}
    ensure_tables(conn)
    marks = ",".join("?" * len(session_ids))
    rows = conn.execute("SELECT session_id, COUNT(*) FROM assistant_turn_records WHERE session_id IN ("
                        f"{marks}) GROUP BY session_id", session_ids).fetchall()
    return {r[0]: r[1] for r in rows}


def delete_turns(conn, session_id):
    ensure_tables(conn)
    with _tx(conn):
        conn.execute("DELETE FROM assistant_turn_records WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM assistant_turn_agents WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM assistant_agent_contexts WHERE session_id = ?", (session_id,))


def bind_turn_agent(conn, turn_id, session_id, user_id, agent_id, snapshot):
    """记录本轮实际使用的助手快照；同一 turnId 重复收尾时只覆盖为一致内容。"""
    ensure_tables(conn)
    now = _db_now()
    with _tx(conn):
        conn.execute(
            "INSERT INTO assistant_turn_agents (turn_id, session_id, user_id, agent_id, "
            "agent_snapshot_json, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(turn_id) DO UPDATE SET agent_id=excluded.agent_id, "
            "agent_snapshot_json=excluded.agent_snapshot_json",
            (turn_id, session_id, user_id, agent_id,
             json.dumps(snapshot, ensure_ascii=False), now))


def load_turn_agent(conn, turn_id):
    ensure_tables(conn)
    row = conn.execute("SELECT agent_id, agent_snapshot_json FROM assistant_turn_agents "
                       "WHERE turn_id = ? LIMIT 1", (turn_id,)).fetchone()
    if row is None:
        return None
    try:
        snapshot = json.loads(row[1] or "{}")
    except ValueError:
        snapshot = {}
    return {"agentId": row[0] or "", "snapshot": snapshot}


def save_agent_context(conn, session_id, agent_id, user_id, state_blob, reply_id="", parked_tool_calls=None):
    ensure_tables(conn)
    now = _db_now()
    with _tx(conn):
        conn.execute(
            "INSERT INTO assistant_agent_contexts (session_id, agent_id, user_id, state_json, "
            "reply_id, parked_tool_calls_json, updated_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(session_id, agent_id) DO UPDATE SET state_json=excluded.state_json, "
            "reply_id=excluded.reply_id, parked_tool_calls_json=excluded.parked_tool_calls_json, "
            "updated_at=excluded.updated_at",
            (session_id, agent_id, user_id, json.dumps(state_blob), reply_id,
             json.dumps(parked_tool_calls or []), now))


def load_agent_context(conn, session_id, agent_id):
    ensure_tables(conn)
    row = conn.execute("SELECT state_json FROM assistant_agent_contexts "
                       "WHERE session_id = ? AND agent_id = ? LIMIT 1",
                       (session_id, agent_id)).fetchone()
    if row is None or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


def save_state_for(conn, session_id, user_id, agent_id, state_blob, reply_id="", parked_tool_calls=None):
    """导演写 assistant_agent_states 表（历史/恢复行为不变），其他助手写分区上下文。"""
    if agent_id == "director":
        save_state(conn, session_id, user_id, state_blob, reply_id, parked_tool_calls)
        return
    save_agent_context(conn, session_id, agent_id, user_id, state_blob, reply_id, parked_tool_calls)


def load_state_for(conn, session_id, agent_id):
    if agent_id == "director":
        return load_state(conn, session_id)
    from .design_memory import usable_context
    return usable_context(conn, session_id, agent_id, load_agent_context(conn, session_id, agent_id))


def delete_agent_contexts(conn, session_id, agent_id=None):
    ensure_tables(conn)
    with _tx(conn):
        if agent_id:
            conn.execute("DELETE FROM assistant_agent_contexts WHERE session_id = ? AND agent_id = ?",
                         (session_id, agent_id))
        else:
            conn.execute("DELETE FROM assistant_agent_contexts WHERE session_id = ?", (session_id,))


def pending_question(conn, session_id, agent_id=""):
    """当前会话仍停泊的 AskUser 问询（已回答或取消后为空）；agent_id 限定只看该助手的上下文。

    形状与流内 `question` 事件同形：requestId 是要续跑的 replyId，agentId 是持有停泊状态的助手，
    界面据此把答案发回 /assistant/answer。问题内容无法解析时按「没有待回答」处理，不给界面半个卡片。
    """
    ensure_tables(conn)
    rows = conn.execute(
        "SELECT 'director', reply_id, parked_tool_calls_json, updated_at FROM assistant_agent_states "
        "WHERE session_id = ? UNION ALL SELECT agent_id, reply_id, parked_tool_calls_json, updated_at "
        "FROM assistant_agent_contexts WHERE session_id = ?", (session_id, session_id)).fetchall()
    rows.sort(key=lambda row: row[3] or "", reverse=True)
    for row_agent, reply_id, parked_json, _ in rows:
        if agent_id and (row_agent or "") != agent_id:
            continue
        try:
            parked = json.loads(parked_json or "[]")
        except ValueError:
            continue
        if not isinstance(parked, list):
            continue
        for call in parked:
            if not isinstance(call, dict) or call.get("name") != "AskUser":
                continue
            try:
                parsed = json.loads(call.get("input") or "{}")
            except ValueError:
                continue
            questions = parsed.get("questions") if isinstance(parsed, dict) else None
            if not isinstance(questions, list) or not questions:
                continue
            return {"requestId": call.get("replyId") or reply_id or "",
                    "toolCallId": call.get("id") or "",
                    "questions": questions,
                    "participant": call.get("participant") or "leader",
                    "agentId": row_agent or "",
                    "agentName": call.get("agentName") or ""}
    return None


def pending_confirm(conn, session_id, agent_id=""):
    """当前会话仍停泊的写操作确认（允许/拒绝前非空）；形状与流内 `require_confirm` 事件一致。

    AskUser 走 /assistant/answer，外部生成提交走 continuation 回灌，都不属于写操作确认，这里排除。
    刷新/切回会话后界面靠它把确认卡片恢复出来，避免回复停在停泊状态却无人能点。
    """
    ensure_tables(conn)
    rows = conn.execute(
        "SELECT 'director', reply_id, parked_tool_calls_json, updated_at FROM assistant_agent_states "
        "WHERE session_id = ? UNION ALL SELECT agent_id, reply_id, parked_tool_calls_json, updated_at "
        "FROM assistant_agent_contexts WHERE session_id = ?", (session_id, session_id)).fetchall()
    rows.sort(key=lambda row: row[3] or "", reverse=True)
    for row_agent, reply_id, parked_json, _ in rows:
        if agent_id and (row_agent or "") != agent_id:
            continue
        try:
            parked = json.loads(parked_json or "[]")
        except ValueError:
            continue
        if not isinstance(parked, list):
            continue
        calls = [call for call in parked
                 if isinstance(call, dict) and call.get("name") not in ("AskUser", "TeamAssign", "canvas.generation.submit")]
        if not calls:
            continue
        first = calls[0]
        tool_calls = []
        for call in calls:
            raw_input = call.get("input")
            if raw_input is not None and not isinstance(raw_input, str):
                raw_input = json.dumps(raw_input, ensure_ascii=False)
            tool_calls.append({"id": call.get("id") or "", "name": call.get("name") or "", "input": raw_input})
        return {"replyId": first.get("replyId") or reply_id or "",
                "toolCalls": tool_calls,
                "participant": first.get("participant") or "leader",
                "agentId": row_agent or first.get("agentId") or "",
                "agentName": first.get("agentName") or ""}
    return None


def state_of(blob):
    """从状态信封取 AgentState 载荷；未知引擎/损坏信封返回 None（按无上下文处理）。"""
    if not isinstance(blob, dict):
        return None
    if blob.get("engine") not in ("agentscope", "agentscope-team"):
        return None
    state = blob.get("state")
    return state if isinstance(state, dict) else None


def load_resume(conn, session_id):
    """恢复三元组：(state_blob, reply_id, parked_tool_calls)，把挂起状态重新装回引擎。"""
    ensure_tables(conn)
    row = conn.execute("SELECT state_json, reply_id, parked_tool_calls_json FROM assistant_agent_states "
                       "WHERE session_id = ? LIMIT 1", (session_id,)).fetchone()
    if row is None:
        return None, "", []
    import json as _json
    state = _json.loads(row[0]) if row[0] else None
    parked = _json.loads(row[2]) if row[2] else []
    return state, row[1] or "", parked


def load_resume_for(conn, session_id, agent_id):
    """按（会话, 助手）取恢复三元组：导演走会话主表，其余助手走助手上下文表。

    权限确认续跑（阶段 5）用：停泊的 reply_id 与待确认调用都存在助手自己的行里。
    """
    ensure_tables(conn)
    import json as _json
    if not agent_id or agent_id == "director":
        return load_resume(conn, session_id)
    row = conn.execute("SELECT state_json, reply_id, parked_tool_calls_json FROM assistant_agent_contexts "
                       "WHERE session_id = ? AND agent_id = ? LIMIT 1",
                       (session_id, agent_id)).fetchone()
    if row is None:
        return None, "", []
    state = _json.loads(row[0]) if row[0] else None
    parked = _json.loads(row[2]) if row[2] else []
    return state, row[1] or "", parked
