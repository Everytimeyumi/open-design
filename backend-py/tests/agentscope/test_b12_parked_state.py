"""停泊态持久化：external 工具挂起 → AgentState.parked_tool_calls 落盘。

external 工具（canvas.generation.submit）触发 RequireExternalExecution → turn_end proposals +
parked_tool_calls_json 落盘（供恢复 rehydrate），本轮不执行花钱操作。
"""
import json
import pathlib
import sqlite3

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_chat

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class ScriptedModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="scripted",
                         stream=False, parameters=ScriptedModel.Parameters(), context_size=128000)
        self.formatter = OpenAIChatFormatter()
        self.responses = responses
        self.cnt = 0

    async def _call_api(self, *args, **kwargs):
        if self.cnt >= len(self.responses):
            return ChatResponse(content=[TextBlock(text="完成")], is_last=True, usage=None)
        r = self.responses[self.cnt]
        self.cnt += 1
        return r


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_parked_tool_calls_persisted(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [{"id": "n1", "type": "image"}],
         "connections": []}).encode())
    park = ChatResponse(content=[ToolCallBlock(id="tc-sub", name="canvas.generation.submit",
                                               input=json.dumps({"canvasId": "c1", "nodeIds": ["n1"],
                                                                 "proposalId": "p1"}))],
                        is_last=True, usage=None)
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model", lambda provider, reserve_request=None: ScriptedModel([park]))
    lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "提交生成"):
        lines.append(json.loads(line))
    end = lines[-1]
    assert end["type"] == "turn_end" and end["proposals"], end
    row = conn.execute("SELECT parked_tool_calls_json FROM assistant_agent_states "
                       "WHERE session_id = ?", (end["sessionId"],)).fetchone()
    parked = json.loads(row[0]) if row and row[0] else []
    assert any(p.get("name") == "canvas.generation.submit" for p in parked), parked