"""B13 detached turn 比对（后台运行→缓冲流→turn_end；重连 after 重放）。"""
import json
import pathlib
import sqlite3
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_chat, assistant_detached

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class _Model(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="m",
                         stream=False, parameters=_Model.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()

    async def _call_api(self, *args: Any, **kwargs: Any):
        return ChatResponse(content=[TextBlock(text="完成")], is_last=True, usage=None)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_detached_turn_streams_to_end(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda d: ({"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model", lambda p, reserve_request=None: _Model())
    turn = await assistant_detached.start_detached_turn(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "你好")
    lines = []
    async for line in turn.stream():
        lines.append(json.loads(line))
    assert turn.done
    assert lines[0]["type"] == "session" and lines[-1]["type"] == "turn_end"
    assert lines[-1]["reply"] == "完成"


@pytest.mark.asyncio
async def test_detached_reconnect_replays(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda d: ({"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model", lambda p, reserve_request=None: _Model())
    turn = await assistant_detached.start_detached_turn(conn, str(tmp_path), uid, "c1", "aabbccdd11223355", "你好")
    await turn.task
    all_lines = list(turn.lines)
    replayed = []
    async for line in assistant_detached.read_turn_stream("aabbccdd11223355", after=1):
        replayed.append(line)
    assert replayed == all_lines[1:]