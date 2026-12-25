"""B12 会话/历史自持比对：会话仓库的会话面，以及代理层对 history 的二次改写。

覆盖三块行为：historyOf/listCanvasSessions/deleteSession、
history 改写与 sessions 四条路由、
history 里进行中轮次按回执重建 change。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.assistant_engine import assistant_agent_state as st
from opendesign_backend.domains.assistant_engine import assistant_sessions as sess
from opendesign_backend.domains.assistant_engine import engine_registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def _payload(turn_id, session_id, user_text, **extra):
    payload = {"type": "turn_end", "turnId": turn_id, "sessionId": session_id, "userText": user_text,
               "permissionMode": "canvas", "reply": "好", "toolCalls": [], "proposals": [],
               "plan": None, "reasoning": [], "cancelled": False, "status": "completed",
               "outputs": [], "proposalsInvalidated": False}
    payload.update(extra)
    return payload


def _receipt(conn, user_id, turn_id, op_id, op, result):
    conn.execute("INSERT INTO agent_op_records (user_id, op_id, op, payload_hash, status, result_json, "
                 "turn_id, caller_kind, client_id, client_label, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (user_id, op_id, op, "h" * 32, "succeeded", json.dumps(result), turn_id,
                  "assistant", "", "", "2026-01-01 00:00:00", "2026-01-01 00:00:00"))


def test_record_turn_keeps_first_created_at(conn):
    uid = _uid(conn)
    sid = st.create_session(conn, uid, "c1")
    first = st.record_turn(conn, sid, uid, "c1", "t1", _payload("t1", sid, "第一个请求"))
    again = st.record_turn(conn, sid, uid, "c1", "t1", _payload("t1", sid, "第一个请求", reply="改"))
    assert again["createdAt"] == first["createdAt"], "重录只覆盖载荷，不能刷新时间（updatedAt 会漂）"
    turns = st.list_turns(conn, sid)
    assert len(turns) == 1 and turns[0]["reply"] == "改"
    assert st.turn_count(conn, [sid]) == {sid: 1}


def test_title_from_first_user_text_capped_at_40(conn):
    uid = _uid(conn)
    sid = st.create_session(conn, uid, "c1")
    long_text = "镜" * 60
    st.record_turn(conn, sid, uid, "c1", "t1", _payload("t1", sid, ""))
    st.record_turn(conn, sid, uid, "c1", "t2", _payload("t2", sid, long_text))
    view = sess.view(conn, uid, "c1")
    assert view["sessions"][0]["title"] == long_text[:40], "标题取首个非空 userText 前 40 字"
    assert view["sessions"][0]["turnCount"] == 2


def test_view_current_pointer_and_updated_at(conn):
    uid = _uid(conn)
    sess.create(conn, uid, "c1")
    second = sess.create(conn, uid, "c1")
    st.record_turn(conn, second, uid, "c1", "t9", _payload("t9", second, "x"))
    view = sess.view(conn, uid, "c1")
    assert view["currentSessionId"] == second
    assert [s["sessionId"] for s in view["sessions"]][0] == second, "有更新的会话排前"
    assert all(s["kind"] == "durable" for s in view["sessions"])
    assert view["sessions"][0]["updatedAt"] == sess._iso(st.list_turns(conn, second)[0]["createdAt"])


def test_activate_moves_pointer_and_rejects_unknown(conn):
    uid = _uid(conn)
    first = sess.create(conn, uid, "c1")
    second = sess.create(conn, uid, "c1")
    assert sess.activate(conn, uid, "c1", first) == first
    assert sess.current_session_id(conn, uid, "c1") == first
    assert sess.view(conn, uid, "c1")["currentSessionId"] == first
    with pytest.raises(sess.SessionError) as err:
        sess.activate(conn, uid, "c1", "durable:00000000000000000000000000000000")
    assert err.value.reason == "session_not_found" and err.value.status == 404
    with pytest.raises(sess.SessionError):
        sess.activate(conn, uid, "other-canvas", second)


def test_busy_session_rejects_activate_and_delete(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    engine_registry.register("t-running", object(), sid)
    try:
        for call in (lambda: sess.activate(conn, uid, "c1", sid),
                     lambda: sess.remove(conn, uid, "c1", sid)):
            with pytest.raises(sess.SessionError) as err:
                call()
            assert err.value.reason == "session_busy" and err.value.status == 409
    finally:
        engine_registry.unregister("t-running")
    assert sess.remove(conn, uid, "c1", sid)["deleted"] is True


def test_delete_current_falls_back_to_most_recent(conn):
    uid = _uid(conn)
    old = sess.create(conn, uid, "c1")
    newer = sess.create(conn, uid, "c1")
    st.record_turn(conn, old, uid, "c1", "t1", _payload("t1", old, "旧会话"))
    st.save_state(conn, old, uid, {"engine": "agentscope", "engine_version": "2.0.12", "state": {}})
    out = sess.remove(conn, uid, "c1", newer)
    assert out["deleted"] is True and out["sessionId"] == newer
    assert out["currentSessionId"] == old, "删掉当前会话回退到最近一条（Node install(remaining[0])）"
    assert sess.current_session_id(conn, uid, "c1") == old
    assert st.list_turns(conn, old) != [] and st.load_state(conn, old) is not None, "别的会话留痕不动"
    assert st.list_turns(conn, newer) == [] and st.load_state(conn, newer) is None
    assert conn.execute("SELECT COUNT(*) FROM assistant_sessions WHERE session_id = ?",
                        (newer,)).fetchone()[0] == 0


def test_delete_last_session_clears_pointer(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    out = sess.remove(conn, uid, "c1", sid)
    # 宿主无会话时 currentSessionId 回 null。
    assert out == {"deleted": True, "sessionId": sid, "currentSessionId": None}
    assert sess.current_session_id(conn, uid, "c1") == ""
    assert sess.view(conn, uid, "c1") == {"currentSessionId": None, "sessions": []}


def _begin_turn(conn, uid, canvas_id, turn_id):
    reader = lambda c, u, cid: json.dumps({"id": cid, "revision": 7, "nodes": [], "connections": []}).encode()
    assistant_turns.begin(conn, uid, canvas_id, turn_id, {"permission_mode": "canvas"}, reader)
    return reader


def test_history_enriches_turns_like_go(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    _begin_turn(conn, uid, "c1", "aa01")
    _receipt(conn, uid, "aa01", f"{sid}:call-1", "canvas.nodes.create",
             {"canvasId": "c1", "revision": 8, "created": [{"id": "n1"}]})
    st.record_turn(conn, sid, uid, "c1", "aa01", _payload("aa01", sid, "加一个节点"))
    out = sess.history(conn, uid, "c1", sid)
    assert out["sessionId"] == sid and out["active"] is None
    turn = out["turns"][0]
    assert turn["outputs"] == [], "outputs 键恒在（即使为空也强制注入）"
    assert turn["permissionMode"] == "canvas" and turn["undone"] is False
    assert turn["proposalsInvalidated"] is False
    change = turn["change"]
    assert change["revisionBefore"] == 7 and change["revisionAfter"] == 8
    assert change["createdNodeIds"] == ["n1"], "open 轮次按回执重建 change，不 settle"


def test_history_settled_change_not_rebuilt(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    _begin_turn(conn, uid, "c1", "aa02")
    st.record_turn(conn, sid, uid, "c1", "aa02", _payload("aa02", sid, "你好"))
    assistant_turns.finalize(conn, "aa02")
    out = sess.history(conn, uid, "c1", sid)
    assert out["turns"][0]["change"] is None, "已结算轮次沿用落库 change，不再按回执重建"
    assert out["turns"][0]["status"] == "completed"


def test_history_active_from_live_projection(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")

    class _Live:
        text = "正在写"
        plan = {"steps": ["分镜"]}

        def snapshot(self):
            return {"turnId": "t-live", "sessionId": sid, "userText": "开跑", "reply": self.text,
                    "toolCalls": [], "reasoning": [], "proposals": [], "cancelled": False}

    engine_registry.register_live("t-live", _Live(), sid)
    try:
        out = sess.history(conn, uid, "c1", sid)
    finally:
        engine_registry.unregister_live("t-live")
    assert out["turns"] == []
    assert out["plan"] == {"steps": ["分镜"]}
    active = out["active"]
    assert active["streamed"] == "正在写" and active["requestId"] == "t-live"
    assert active["outputs"] == [] and active["userText"] == "开跑"


def test_history_requires_owned_session(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    with pytest.raises(sess.SessionError) as err:
        sess.history(conn, uid, "c2", sid)
    assert err.value.reason == "session_not_found"
    with pytest.raises(sess.SessionError):
        sess.history(conn, uid, "c1", "durable:ffffffffffffffffffffffffffffffff")


def test_history_state_guards(conn):
    uid = _uid(conn)
    sid = sess.create(conn, uid, "c1")
    assert assistant_turns.history_state(conn, uid, "c1", "") is None
    assert assistant_turns.history_state(conn, "", "", "t1") is None
    _begin_turn(conn, uid, "c1", "aa03")
    st.record_turn(conn, sid, uid, "c1", "aa03", _payload("aa03", sid, "hi"))
    assert assistant_turns.history_state(conn, uid, "other", "aa03") is None
    state = assistant_turns.history_state(conn, uid, "c1", "aa03")
    assert state["permissionMode"] == "canvas" and state["undone"] is False


def test_legacy_continuation_same_second_keeps_submission_order(conn):
    from opendesign_backend.domains.assistant_engine.assistant_chat import _last_turn_meta
    uid = _uid(conn)
    sid = st.create_session(conn, uid, "c1")
    # 旧版续跑时间只精确到秒，来源回合却精确到毫秒。
    for key, when in (("source", "2026-12-25T00:35:11.530Z"),
                      ("auto", "2026-12-25T00:35:11.000Z"),
                      ("earlier", "2026-12-25T00:35:10.900Z")):
        extra = {"continuationId": key} if key == "auto" else {}
        st.record_turn(conn, sid, uid, "c1", key, _payload(key, sid, key, createdAt=when, **extra))
    assert [t["turnId"] for t in st.list_turns(conn, sid)] == ["earlier", "source", "auto"]
    assert _last_turn_meta(conn, sid)["turnId"] == "auto"
