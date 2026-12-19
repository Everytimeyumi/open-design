"""B7 task 准入核心比对（建任务 queued + clientOperationId 幂等不重复扣费 + 校验）。"""
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.task import admission as ta
from opendesign_backend.domains import workspace
from opendesign_backend.kernel.errors import AppError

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


def _req(**kw):
    base = {"type": "canvas_image", "prompt": "一只猫", "provider": "managed", "model": "seedream",
            "input": {"config": {"baseUrl": "https://example.com/v1", "model": "seedream"},
                      "metadata": {"clientOperationId": "op-task-001"}}}
    base.update(kw)
    return base


def test_admit_creates_queued_task(conn):
    summary = ta.admit(conn, _uid(conn), _req())
    assert summary["status"] == "queued" and summary["progress"] == 5 and summary["type"] == "canvas_image"
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_admit_idempotent_replay(conn):
    uid = _uid(conn)
    s1 = ta.admit(conn, uid, _req())
    s2 = ta.admit(conn, uid, _req())
    assert s1["id"] == s2["id"]
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_admit_conflict_different_payload(conn):
    uid = _uid(conn)
    ta.admit(conn, uid, _req())
    with pytest.raises(AppError) as ei:
        ta.admit(conn, uid, _req(prompt="另一只猫"))
    assert ei.value.status == 409


def test_admit_invalid_type(conn):
    with pytest.raises(AppError) as ei:
        ta.admit(conn, _uid(conn), _req(type="bogus"))
    assert ei.value.status == 400


def test_admit_video_prefix_type(conn):
    # video_* 类型须带可执行视频配置（mode=video + config.model + channelId/baseUrl+apiKey）。
    summary = ta.admit(conn, _uid(conn), _req(
        type="video_seedream",
        input={"mode": "video", "config": {"baseUrl": "https://example.com/v1", "apiKey": "k", "model": "seedream"}}))
    assert summary["type"] == "video_seedream"


def test_admit_video_prefix_requires_config(conn):
    with pytest.raises(AppError) as ei:
        ta.admit(conn, _uid(conn), _req(type="video_seedream", input={}))
    assert ei.value.status == 400


def test_admit_empty_prompt_rejected(conn):
    with pytest.raises(AppError) as ei:
        ta.admit(conn, _uid(conn), _req(prompt=""))
    assert ei.value.status == 400


def test_client_operation_id_validation(conn):
    with pytest.raises(AppError):
        ta.admit(conn, _uid(conn), _req(input={"metadata": {"clientOperationId": "short"}}))


def test_normalize_input_strips_data_url(conn):
    normalized = ta.normalize_input({"canvasSnapshot": {"image": "data:image/png;base64,AAAA", "keep": "x"}})
    assert normalized["canvasSnapshot"]["image"] == "" and normalized["canvasSnapshot"]["keep"] == "x"


def test_client_operation_hash_stable(conn):
    h1 = ta.client_operation_hash(_req())
    h2 = ta.client_operation_hash(_req())
    assert h1 == h2 and len(h1) == 64
    assert ta.client_operation_hash(_req(prompt="不同")) != h1