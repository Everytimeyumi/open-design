"""B13 chat 准入边界比对（X-Opendesign-Turn-Admission 三段 + 4xx 文案 + 服务端签发 turnId）。

写快照之前的失败一律 rejected（前端据此判定
消息未发送），回合身份只由服务端生成，客户端 turnId 不参与授权。
"""
import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.canvas import projects as canvas_projects

TURN_ID = re.compile(r"^[0-9a-f]{24}$")


class _LazyApp:
    """TestClient 在独立线程里跑 ASGI：连接必须在那个线程里建立（sqlite 线程亲和）。"""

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
            {"id": "c1", "title": "T", "revision": 0,
             "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}], "connections": []}).encode())
        conn.commit()
        # 助手入口须先签发内置 UI 会话（env.uiToken）。
        from opendesign_backend.runtime import credentials
        owner = credentials.ensure_owner_token(str(tmp_path))
        issued = client.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": owner})
        assert issued.status_code == 200, issued.text
        client.headers["X-Opendesign-Ui-Session"] = issued.json()["data"]["token"]
        yield client, conn, uid
        conn.close()


def _chat(client, body):
    return client.post("/api/assistant/chat", json=body)


def _rejected(response, status, msg):
    assert response.status_code == status
    assert response.headers["X-Opendesign-Turn-Admission"] == "rejected"
    assert response.json()["msg"] == msg


def test_required_fields(env):
    client, _, _ = env
    _rejected(_chat(client, {}), 400, "canvasId 与 message 必填")
    _rejected(_chat(client, {"canvasId": "c1"}), 400, "canvasId 与 message 必填")


def test_body_cap(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "c1", "message": "x" * (64 << 10)}), 413, "请求体超过限制")


def test_request_id_pattern(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi", "requestId": "bad id!"}),
              400, "requestId 无效")


def test_permission_mode(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi", "permissionMode": "root"}),
              400, "助手权限无效")


def test_foreign_canvas(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "nope", "message": "hi"}), 404, "画布不存在或不属于当前工作区")


def test_selected_node_must_belong_to_canvas(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi", "selectedNodeIds": ["nx"]}),
              400, "选中的对象不属于当前画布: nx")


def test_reference_ownership(env):
    client, _, _ = env
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi",
                             "references": [{"kind": "asset", "id": "a1"}]}),
              400, "引用的素材不存在或不属于当前工作区")
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi",
                             "references": [{"kind": "file", "id": "../secret.txt"}]}),
              400, "引用的文件路径无效")
    _rejected(_chat(client, {"canvasId": "c1", "message": "hi",
                             "references": [{"kind": "video", "id": "a1"}]}),
              400, "不支持的引用类型: video")


def test_admitted_turn_id_is_server_generated(env):
    client, _, _ = env
    response = _chat(client, {"canvasId": "c1", "message": "hi", "turnId": "deadbeefdeadbeef"})
    assert response.status_code == 200
    assert response.headers["X-Opendesign-Turn-Admission"] == "admitted"
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    turn_id = lines[-1]["turnId"]
    assert TURN_ID.match(turn_id) and turn_id != "deadbeefdeadbeef"
    assert lines[-1]["type"] == "turn_end" and "requestId" not in lines[-1]


def test_request_id_is_projected(env):
    client, _, _ = env
    response = _chat(client, {"canvasId": "c1", "message": "hi", "requestId": "req-1"})
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[-1]["requestId"] == "req-1"


def test_non_current_session_rejected(env):
    client, _, _ = env
    first = client.post("/api/assistant/sessions", json={"canvasId": "c1"}).json()["data"]["sessionId"]
    client.post("/api/assistant/sessions", json={"canvasId": "c1"})
    response = _chat(client, {"canvasId": "c1", "message": "hi", "sessionId": first})
    assert response.status_code == 409
    assert response.headers["X-Opendesign-Turn-Admission"] == "rejected"
    assert response.json()["reason"] == "session_not_current"


def test_unknown_session_rejected(env):
    client, _, _ = env
    response = _chat(client, {"canvasId": "c1", "message": "hi", "sessionId": "durable:missing"})
    assert response.status_code == 404 and response.json()["reason"] == "session_not_found"


def test_host_restart_reports_unready(env, monkeypatch):
    client, _, _ = env
    for key in ("OPENDESIGN_AGENT_BASE_URL", "OPENDESIGN_AGENT_API_KEY", "OPENDESIGN_AGENT_MODEL"):
        monkeypatch.delenv(key, raising=False)
    response = client.post("/api/assistant/host/restart", json={})
    assert response.status_code == 503
    assert response.json()["reason"] == "model_not_configured"
    assert response.json()["msg"] == "助手模型或凭据还没准备好"


def test_host_restart_ok_with_provider(env, monkeypatch):
    client, _, _ = env
    monkeypatch.setenv("OPENDESIGN_AGENT_BASE_URL", "https://upstream.invalid/v1")
    monkeypatch.setenv("OPENDESIGN_AGENT_API_KEY", "k")
    monkeypatch.setenv("OPENDESIGN_AGENT_MODEL", "m")
    response = client.post("/api/assistant/host/restart", json={})
    assert response.status_code == 200 and response.json()["data"] == {"restarted": True}


def test_cancel_without_session_is_not_found(env):
    client, conn, uid = env
    # 画布级停止在没有会话时回 404 session_not_found。
    response = client.post("/api/assistant/cancel", json={"canvasId": "c1"})
    assert response.status_code == 404 and response.json()["reason"] == "session_not_found"
    from opendesign_backend.domains.assistant_engine import assistant_sessions as sess
    sess.create(conn, uid, "c1")
    idle = client.post("/api/assistant/cancel", json={"canvasId": "c1"})
    assert idle.status_code == 200 and idle.json()["data"] == {"accepted": True, "busy": False}


def test_steer_without_running_turn_is_not_accepted(env):
    client, _, _ = env
    # 代理层先校验必填（sessionId 缺失 400），宿主侧非当前会话回 409 session_not_current。
    missing = client.post("/api/assistant/steer", json={"canvasId": "c1", "message": "补充"})
    assert missing.status_code == 400
    idle = client.post("/api/assistant/steer",
                       json={"canvasId": "c1",
                             "sessionId": "durable:00000000-0000-0000-0000-000000000000",
                             "message": "补充"})
    assert idle.status_code == 409 and idle.json()["reason"] == "session_not_current"
