"""B12 live 模型路径实证：真实 OpenAIChatModel 经 HTTP 打脚本化 mock LLM → agent → ops。

证明 AgentScope 真实模型客户端（非 ScriptedModel）驱动 ops 工具改画布。mock 返回非流式
OpenAI chat.completion（tool_calls→text），OpenAIChatModel(stream=False) 对接。
"""
import json
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import SecretStr

from agentscope.credential import OpenAICredential
from agentscope.model import OpenAIChatModel

from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine.agentscope_adapter import (AgentScopeEngine,
                                                                            OpsActingMiddleware)
from opendesign_backend.domains.assistant_engine.assistant_tools import (CanvasScope,
                                                                         build_ops_tools)
from opendesign_backend.domains.ops.factory import build_ops_registry

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


def _completion(content=None, tool_calls=None, finish="stop"):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"id": "chatcmpl-mock", "object": "chat.completion", "created": 0, "model": "mock",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def _tc(id, name, args):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class _MockHandler(BaseHTTPRequestHandler):
    calls = 0
    script = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        idx = _MockHandler.calls
        _MockHandler.calls += 1
        resp = _MockHandler.script[idx] if idx < len(_MockHandler.script) else _completion(content="done")
        body = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def mock_llm():
    _MockHandler.calls = 0
    _MockHandler.script = [
        _completion(tool_calls=[_tc("tc1", "canvas.node.move",
                                    {"canvasId": "c1", "nodeId": "n1", "expectedRevision": 1,
                                     "position": {"x": 7, "y": 8}})], finish="tool_calls"),
        _completion(content="已把节点移到 (7,8)"),
    ]
    server = HTTPServer(("127.0.0.1", 0), _MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_real_openai_client_drives_ops(conn, mock_llm):
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(
        conn, uid, json.dumps({"id": "c1", "title": "T", "revision": 0,
                               "nodes": [{"id": "n1", "position": {"x": 0, "y": 0}}], "connections": []}).encode())
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", TURN, {"permission_mode": "canvas"}, reader)
    guard = lambda c, u, t, cid: assistant_turns.verify_open_turn_in_tx(c, u, t, cid, reader)
    registry = build_ops_registry()
    scope = CanvasScope("c1")
    tools = build_ops_tools(registry, conn, uid, TURN, TURN, scope, turn_guard=guard)
    model = OpenAIChatModel(credential=OpenAICredential(api_key=SecretStr("mock"), base_url=mock_llm),
                            model="mock", stream=False, max_retries=0)
    engine = AgentScopeEngine(model, tools, "你是画布助手", middlewares=[OpsActingMiddleware()])
    events = []
    async for e in engine.reply_stream("把 n1 移到 (7,8)"):
        events.append(e)
    assert "reply_end" in [e.kind for e in events]
    doc = canvas_projects.get_canvas_project(conn, uid, "c1")
    n1 = next(n for n in doc["nodes"] if n["id"] == "n1")
    assert n1["position"] == {"x": 7, "y": 8} and doc["revision"] == 2
    assert f"{TURN}:tc1" in {r[0] for r in conn.execute("SELECT op_id FROM agent_op_records").fetchall()}