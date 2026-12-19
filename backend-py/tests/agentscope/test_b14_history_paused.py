"""history 跨进程暂停结算：恢复读取遇到不可恢复轮次时结算并给出 pausedTurnReason。

重启后在跑的轮次（status open、无本进程 live 投影）且模型不可恢复 → 结算 unanswered、
active=null、pausedTurnReason=model_not_configured；模型可用时保持 active（恢复语义随后续）。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_agent_state, assistant_sessions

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


def _seed_open_turn(conn, uid):
    assistant_agent_state.ensure_tables(conn)
    conn.execute("INSERT INTO assistant_sessions (user_id,canvas_id,session_id,current,title,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?)",
                 (uid, "c1", "durable:11111111-1111-1111-1111-111111111111", 1, "t",
                  "2026-01-01 00:00:00", "2026-01-01 00:00:00"))
    assistant_agent_state.record_turn(conn, "durable:11111111-1111-1111-1111-111111111111", uid, "c1",
                                      "aabbccdd11223344",
                                      {"type": "turn_end", "turnId": "aabbccdd11223344",
                                       "sessionId": "durable:11111111-1111-1111-1111-111111111111",
                                       "userText": "hi", "reply": "", "status": "open",
                                       "requestId": "req-open-1"}, request_id="req-open-1")
    conn.commit()


def test_paused_when_model_unavailable(conn, tmp_path):
    uid = _uid(conn)
    _seed_open_turn(conn, uid)
    data = assistant_sessions.history(conn, uid, "c1", data_dir=str(tmp_path))
    assert data["active"] is None
    assert data["pausedTurnReason"] == "model_not_configured"
    assert data["turns"][-1]["status"] == "unanswered"


def test_open_turn_settled_persisted(conn, tmp_path):
    uid = _uid(conn)
    _seed_open_turn(conn, uid)
    assistant_sessions.history(conn, uid, "c1", data_dir=str(tmp_path))
    again = assistant_sessions.history(conn, uid, "c1", data_dir=str(tmp_path))
    assert again["active"] is None and again["turns"][-1]["status"] == "unanswered"