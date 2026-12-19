"""B12 AgentScope 会话/状态持久化比对（AgentState→SQLite 跨请求恢复 + durable: 会话 id）。"""
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_agent_state as st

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


def test_session_id_durable_prefix(conn):
    sid = st.create_session(conn, _uid(conn), "c1")
    assert sid.startswith("durable:")


def test_state_roundtrip(conn):
    uid = _uid(conn)
    sid = st.create_session(conn, uid, "c1")
    blob = {"engine": "agentscope", "engine_version": "2.0.12", "state": {"context": [{"role": "user"}]}}
    st.save_state(conn, sid, uid, blob, reply_id="r1")
    loaded = st.load_state(conn, sid)
    assert loaded == blob and loaded["engine_version"] == "2.0.12"


def test_state_upsert(conn):
    uid = _uid(conn)
    sid = st.create_session(conn, uid, "c1")
    st.save_state(conn, sid, uid, {"state": {"v": 1}})
    st.save_state(conn, sid, uid, {"state": {"v": 2}})
    assert st.load_state(conn, sid)["state"]["v"] == 2
    assert conn.execute("SELECT COUNT(*) FROM assistant_agent_states WHERE session_id=?", (sid,)).fetchone()[0] == 1


def test_load_missing_returns_none(conn):
    assert st.load_state(conn, "durable:nonexistent") is None


def test_list_sessions(conn):
    """会话列表按前端/Node 合同形状：currentSessionId + kind/turnCount/updatedAt，单当前指针。"""
    from opendesign_backend.domains.assistant_engine import assistant_sessions
    uid = _uid(conn)
    st.create_session(conn, uid, "c1", title="会话A")
    sid_b = st.create_session(conn, uid, "c1", title="会话B")
    view = assistant_sessions.view(conn, uid, "c1")
    assert view["currentSessionId"] == sid_b, "创建新会话必须独占当前指针（等价 Node install）"
    assert len(view["sessions"]) == 2
    assert {s["title"] for s in view["sessions"]} == {"会话A", "会话B"}
    assert all(s["kind"] == "durable" and s["turnCount"] == 0 and "updatedAt" in s
               for s in view["sessions"])