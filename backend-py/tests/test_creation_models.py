"""双渠道协议与会话。只使用内存工作区和合成事件。"""
import json
import sqlite3
from pathlib import Path

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas import projects
from opendesign_backend.domains.assistant_engine import assistant_admission as admission, assistant_chat, assistant_sessions
from opendesign_backend.domains.assistant_engine.engine_port import EngineEvent


def request(model):
    return json.dumps(dict(canvasId="c1", agentId="director", message="test", schemaVersion=2,
                           permissionMode="canvas", selectedModel=model)).encode()


@pytest.mark.parametrize("key", ["", "bare", "::m", "codex:", "codex:../x", None, 1, {}, "a::"])
def test_bad_selection(key):
    with pytest.raises(admission.AdmissionError):
        admission.parse(request(key))


def test_explicit_api():
    payload = admission.parse(request("scope::a/b"))
    assert admission.turn_input(payload, [])["selected_model"] == "scope::a/b"


@pytest.mark.asyncio
async def test_codex_durable_and_no_api_fallback(tmp_path, monkeypatch):
    from opendesign_backend.domains.codex import conversation
    db = sqlite3.connect(":memory:")
    db.executescript((Path(__file__).parents[1] / "src/opendesign_backend/runtime/schema_v29.sql").read_text())
    workspace.ensure_local_workspace(db)
    db.commit()
    uid = db.execute("SELECT id FROM workspaces LIMIT 1").fetchone()[0]
    projects.upsert_canvas_project(db, uid, json.dumps(dict(id="c1", title="Demo", revision=0,
                                                            nodes=[], connections=[])).encode())
    def deny(*args):
        pytest.fail("不得调用默认 API")
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", deny)
    seen = []
    async def stream(self, message):
        seen.append(message)
        yield EngineEvent("text_delta", {"delta": "示例回答"})
        yield EngineEvent("reply_end")
    monkeypatch.setattr(conversation.CodexConversation, "reply_stream", stream)
    for n in range(2):
        inp = admission.turn_input(admission.parse(request("codex:demo")), [])
        lines = [json.loads(line) async for line in assistant_chat.run_chat(
            db, str(tmp_path), uid, "c1", f"{n:024x}", "问", turn_input=inp)]
        assert lines[-1]["reply"] == "示例回答"
    assert "示例回答" in seen[-1]
    turns = assistant_sessions.history(db, uid, "c1")["turns"]
    assert [t["selectedModel"] for t in turns] == ["codex:demo"] * 2
    db.close()


def test_no_cross_route(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from opendesign_backend.api.app import create_app
    from opendesign_backend.config import Config
    monkeypatch.setenv("OPENDESIGN_UI_BOOTSTRAP", "1")
    app = create_app(Config().with_defaults(), str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as c:
        headers = {"Origin": "http://127.0.0.1", "X-Opendesign-Conversation": "2"}
        url = "/api/assistant/codex/chat"
        assert c.post(url, headers=headers, content=request("codex:demo")).status_code == 403
        headers["X-Opendesign-Ui-Session"] = c.post("/api/assistant/ui-session", headers=headers).json()["data"]["token"]
        assert c.post(url, headers=headers, content=request("scope::a")).status_code == 400
        assert c.post("/api/assistant/chat", headers=headers, content=request("codex:demo")).status_code == 400
        assert c.post(url, headers=headers, content=request("codex:demo")).status_code == 404
        assert c.post(url, headers=headers | {"Origin": "https://invalid.example"}, content=request("codex:demo")).status_code == 403


@pytest.mark.parametrize("agent_id", ["director", "od_general"])
def test_switch_engines_in_real_session(tmp_path, monkeypatch, agent_id):
    """通过真实请求、权限、工作区、会话与历史链路，替换两个上游。"""
    from fastapi.testclient import TestClient
    from opendesign_backend.api.app import create_app
    from opendesign_backend.config import Config
    from opendesign_backend.domains.assistant import provider
    from opendesign_backend.domains.codex import conversation
    from opendesign_backend.domains.assistant_engine import assistant_agent_state
    monkeypatch.setenv("OPENDESIGN_UI_BOOTSTRAP", "1")
    monkeypatch.setenv("OPENDESIGN_DESIGN_PROFILES", "1")
    app = create_app(Config().with_defaults(), str(tmp_path))
    db = app.state.db
    uid = db.execute("SELECT id FROM workspaces LIMIT 1").fetchone()[0]
    projects.upsert_canvas_project(db, uid, json.dumps(dict(id="c1", title="Demo", revision=0,
                                                            nodes=[], connections=[])).encode())
    snapshot = {"channels": [{"id": "scope", "name": "ModelScope", "enabled": True, "models": ["chat"],
                               "apiKey": "fake-test-only", "baseUrl": "https://mock.invalid",
                               "modelProfiles": [{"model": "chat", "protocol": "chat-completion", "capability": "text"}]}]}
    monkeypatch.setattr(provider, "assistant_config", lambda _: snapshot)
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider", lambda _: pytest.fail("不应解析全局设置"))
    seen = []

    async def stream(self, message):
        seen.append((self.model, message))
        yield EngineEvent("text_delta", {"delta": self.model + " reply"})
        yield EngineEvent("reply_end")

    class FakeEngine:
        model = "scope::chat"
        reply_id = ""
        parked_tool_calls = None
        reply_stream = stream

    def construct(*args, **kwargs):
        assert kwargs["vision_provider"]["modelKey"] == "scope::chat"
        return FakeEngine(), None, None
    monkeypatch.setattr(assistant_chat, "_construct_engine", construct)
    monkeypatch.setattr(assistant_chat, "dump_context", lambda *args: {})
    monkeypatch.setattr(assistant_agent_state, "save_state_for", lambda *args, **kw: None)
    monkeypatch.setattr(conversation.CodexConversation, "reply_stream", stream)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as c:
        headers = {"Origin": "http://127.0.0.1"}
        headers["X-Opendesign-Ui-Session"] = c.post("/api/assistant/ui-session", headers=headers).json()["data"]["token"]
        sid = c.post("/api/assistant/sessions", headers=headers, json={"canvasId": "c1"}).json()["data"]["sessionId"]
        for model in ["codex:demo", "scope::chat", "codex:demo"]:
            codex = model.startswith("codex:")
            path = "/api/assistant/codex/chat" if codex else "/api/assistant/chat"
            h = headers | {"X-Opendesign-Conversation": "2"} if codex else headers
            response = c.post(path, headers=h, json=json.loads(request(model)) | {"sessionId": sid, "agentId": agent_id})
            assert response.status_code == 200, response.text
            end = json.loads(response.text.splitlines()[-1])
            assert end["selectedModel"] == model and end["sessionId"] == sid and not end["error"], end
        assert [model for model, _ in seen] == ["demo", "scope::chat", "demo"]
        assert "demo reply" in seen[1][1] and "scope::chat reply" in seen[2][1]
        assert c.post("/api/assistant/chat", headers=headers, content=request("gone::chat")).status_code == 400
        assert len(seen) == 3
