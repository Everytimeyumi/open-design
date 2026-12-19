"""B15 chat 助手准入：未登记/停用助手在开流前拒绝、技能白名单、权限上限。

拒绝发生在写回合快照之前，必须带 X-Opendesign-Turn-Admission: rejected；
admitted 后模型未配置属于回合内失败，不改写准入头。
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.canvas import projects as canvas_projects

TURN_HEADER = "X-Opendesign-Turn-Admission"


class _LazyApp:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._app = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(Config().with_defaults(), self.data_dir)
        await self._app(scope, receive, send)


@pytest.fixture()
def env(tmp_path):
    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as client:
        conn = sqlite3.connect(tmp_path / "open_ai_canvas.db")
        conn.row_factory = sqlite3.Row
        uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
        canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
            {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
        conn.commit()
        from opendesign_backend.runtime import credentials
        owner = credentials.ensure_owner_token(str(tmp_path))
        issued = client.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": owner})
        assert issued.status_code == 200, issued.text
        client.headers["X-Opendesign-Ui-Session"] = issued.json()["data"]["token"]
        yield client, conn, uid
        conn.close()


def _chat(client, **body):
    body.setdefault("canvasId", "c1")
    body.setdefault("message", "hi")
    return client.post("/api/assistant/chat", json=body)


def _custom(client, **body):
    body.setdefault("name", "只读助手")
    body.setdefault("toolMode", "read")
    response = client.post("/api/assistant/agents", json=body)
    assert response.status_code == 200, response.text
    return response.json()["data"]["agent"]


def _install_skill(conn, uid):
    conn.execute("INSERT INTO skills (id, owner_id, name) VALUES (?,?,?)", ("s1", uid, "技能一"))
    conn.execute("INSERT INTO skill_versions (id, skill_id, content_hash) VALUES (?,?,?)",
                 ("v1", "s1", "h1"))
    conn.execute("INSERT INTO user_skill_states (id, user_id, skill_id, installed_version_id, added) "
                 "VALUES (?,?,?,?,?)", ("st1", uid, "s1", "v1", 1))
    conn.commit()
    return {"skillId": "s1", "versionId": "v1", "contentHash": "h1"}


def test_unknown_and_invalid_agent_rejected_before_stream(env):
    client, conn, _ = env
    unknown = _chat(client, agentId="missing-agent")
    assert unknown.status_code == 400 and unknown.json()["reason"] == "unknown_agent"
    assert unknown.headers[TURN_HEADER] == "rejected"
    bad = _chat(client, agentId="Bad Id!")
    assert bad.status_code == 400 and bad.json()["msg"] == "助手标识无效"
    assert bad.headers[TURN_HEADER] == "rejected"
    assert conn.execute("SELECT COUNT(*) FROM assistant_turn_records").fetchone()[0] == 0


def test_disabled_agent_rejected_and_not_resumable(env):
    client, _, _ = env
    agent = _custom(client)
    assert client.put(f"/api/assistant/agents/{agent['agentId']}",
                      json={"enabled": False}).status_code == 200
    response = _chat(client, agentId=agent["agentId"])
    assert response.status_code == 400 and response.json()["reason"] == "agent_disabled"
    assert response.headers[TURN_HEADER] == "rejected"
    assert response.json()["msg"] == "助手已停用"


def test_skill_pin_must_be_in_agent_scope(env, monkeypatch):
    client, conn, uid = env
    for key in ("OPENDESIGN_AGENT_BASE_URL", "OPENDESIGN_AGENT_API_KEY", "OPENDESIGN_AGENT_MODEL"):
        monkeypatch.delenv(key, raising=False)
    pin = _install_skill(conn, uid)
    agent = _custom(client, skillIds=[])
    blocked = _chat(client, agentId=agent["agentId"], skills=[pin])
    assert blocked.status_code == 400
    assert blocked.json()["msg"] == "所选技能不在当前助手的技能范围内"
    assert blocked.headers[TURN_HEADER] == "rejected"

    allowed = _custom(client, name="带技能助手", skillIds=["s1"])
    admitted = _chat(client, agentId=allowed["agentId"], skills=[pin], permissionMode="full-access")
    assert admitted.status_code == 200
    assert admitted.headers[TURN_HEADER] == "admitted"
    lines = [json.loads(line) for line in admitted.text.splitlines() if line.strip()]
    end = lines[-1]
    assert end["type"] == "turn_end" and end["errorReason"] == "model_not_configured"
    # 只读助手的上限覆盖客户端请求的高权限。
    assert end["permissionMode"] == "read-only" and end["agentId"] == allowed["agentId"]


def test_director_sees_all_skills(env, monkeypatch):
    client, conn, uid = env
    for key in ("OPENDESIGN_AGENT_BASE_URL", "OPENDESIGN_AGENT_API_KEY", "OPENDESIGN_AGENT_MODEL"):
        monkeypatch.delenv(key, raising=False)
    pin = _install_skill(conn, uid)
    response = _chat(client, skills=[pin])
    assert response.status_code == 200 and response.headers[TURN_HEADER] == "admitted"
    end = [json.loads(line) for line in response.text.splitlines() if line.strip()][-1]
    assert end["agentId"] == "director" and end["agentKind"] == "director"
    assert end["permissionMode"] == "canvas"
