"""detached 行日志跨进程重放：重启后从 assistant_detached_lines 续读完整事件。

后台 turn 行落盘；清空本进程 live 注册（模拟重启）后 read_turn_stream(conn) 仍重放完整 NDJSON
（含 turn_end）；after 游标续读。
"""
import json
import pathlib
import sqlite3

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


class ScriptedModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="scripted",
                         stream=False, parameters=ScriptedModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()

    async def _call_api(self, *args, **kwargs):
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
async def test_detached_lines_replay_after_restart(conn, monkeypatch, tmp_path):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model", lambda provider, reserve_request=None: ScriptedModel())
    turn = await assistant_detached.start_detached_turn(conn, str(tmp_path), uid, "c1",
                                                        "aabbccdd11223344", "你好")
    await turn.task
    assert turn.done
    # 模拟跨进程重启：清空 live 注册，仅余行日志表。
    assistant_detached._turns.clear()
    lines = [json.loads(l) async for l in assistant_detached.read_turn_stream("aabbccdd11223344", conn=conn)]
    assert lines[-1]["type"] == "turn_end"
    tail = [json.loads(l) async for l in assistant_detached.read_turn_stream("aabbccdd11223344", after=len(lines) - 1, conn=conn)]
    assert len(tail) == 1 and tail[0]["type"] == "turn_end"