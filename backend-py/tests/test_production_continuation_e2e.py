"""Real sidecar/task-worker/continuation-worker E2E against a loopback-only mock.

The migration mock cannot script propose -> submit -> resume and only serves MP4
files, so this file keeps the smallest local OpenAI-compatible mock needed for an
image generation. No production module is patched and no non-loopback URL is used.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import sqlite3
import struct
import sys
import threading
import time
from typing import Any
import zlib

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import uvicorn


BACKEND_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = BACKEND_ROOT / "src"
TEST_FILE = Path(__file__).resolve()
AUTO_CONTINUATION_TEXT = "【自动继续】根据生成结果继续制作。"


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content", "output"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                        break
        return "\n".join(parts)
    return "" if content is None else str(content)


def _request_text(body: dict) -> str:
    return "\n".join(
        _content_text(message.get("content"))
        for message in body.get("messages") or []
        if message.get("role") == "user"
    )


def _canvas_args(body: dict) -> tuple[str, list[str]]:
    text = _request_text(body)
    canvas = re.search(r"canvasId=([A-Za-z0-9_-]+)", text)
    node = re.search(r"nodeId=([A-Za-z0-9_-]+)", text)
    if not canvas or not node:
        raise AssertionError("mock did not receive canvasId/nodeId in user context")
    return canvas.group(1), list(dict.fromkeys(re.findall(r"nodeId=([A-Za-z0-9_-]+)", text)))


def _available_tools(body: dict) -> set[str]:
    names = set()
    for tool in body.get("tools") or []:
        function = tool.get("function") or {}
        name = function.get("name") or tool.get("name")
        if name:
            names.add(name)
    return names


def _tool_name(body: dict, operation: str) -> str:
    available = _available_tools(body)
    for candidate in (operation, operation.replace(".", "_")):
        if candidate in available:
            return candidate
    return operation.replace(".", "_")


def _completed_tool(body: dict) -> tuple[str, str] | None:
    """Return the most recent completed (tool name, result text) pair."""
    results = {}
    for message in body.get("messages") or []:
        if message.get("role") != "tool":
            continue
        call_id = str(message.get("tool_call_id") or "")
        name = str(message.get("name") or "")
        results[call_id] = (name, _content_text(message.get("content")))
    for message in reversed(body.get("messages") or []):
        if message.get("role") != "assistant":
            continue
        for call in reversed(message.get("tool_calls") or []):
            call_id = str(call.get("id") or "")
            if call_id not in results:
                continue
            function = call.get("function") or {}
            name = str(function.get("name") or results[call_id][0])
            return name, results[call_id][1]
    return None


def _sse_chunk(body: dict, delta: dict, finish_reason: str | None) -> str:
    payload = {
        "id": "chatcmpl-local-e2e",
        "object": "chat.completion.chunk",
        "created": 1700000000,
        "model": body.get("model") or "mock-chat",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _tool_stream(body: dict, call_id: str, operation: str, arguments: dict):
    name = _tool_name(body, operation)
    yield _sse_chunk(body, {"role": "assistant", "tool_calls": [{
        "index": 0,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }]}, None)
    yield _sse_chunk(body, {}, "tool_calls")
    yield "data: [DONE]\n\n"


def _tools_stream(body: dict, calls: list[tuple[str, str, dict]]):
    """Emit parallel external calls in one assistant reply."""
    for index, (call_id, operation, arguments) in enumerate(calls):
        yield _sse_chunk(body, {"role": "assistant", "tool_calls": [{
            "index": index,
            "id": call_id,
            "type": "function",
            "function": {
                "name": _tool_name(body, operation),
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }]}, None)
    yield _sse_chunk(body, {}, "tool_calls")
    yield "data: [DONE]\n\n"


def _text_stream(body: dict, text: str):
    yield _sse_chunk(body, {"role": "assistant", "content": text}, None)
    yield _sse_chunk(body, {}, "stop")
    yield "data: [DONE]\n\n"


def _png_bytes() -> bytes:
    """A valid 2x2 RGB PNG, generated with the standard library only."""
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(
            ">I", zlib.crc32(kind + payload) & 0xFFFFFFFF
        )

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * 2 for _ in range(2))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _create_mock_app() -> FastAPI:
    app = FastAPI()
    state: dict[str, Any] = {
        "chat_requests": 0,
        "tool_calls": [],
        "image_requests": [],
        "image_cache": {},
        "call_sequence": 0,
        "resume_requests": 0,
        "image_count": 1,
        "image_release": asyncio.Event(),
        "resume_release": asyncio.Event(),
        "chat_release": asyncio.Event(),
    }
    state["image_release"].set()
    state["resume_release"].set()
    state["chat_release"].set()

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        state["chat_requests"] += 1
        await state["chat_release"].wait()
        canvas_id, node_ids = _canvas_args(body)
        completed = _completed_tool(body)
        state["call_sequence"] += 1
        call_id = f"call-local-{state['call_sequence']}"

        operation = ""
        arguments: dict = {}
        submit_calls: list[tuple[str, str, dict]] = []
        text = ""
        if completed is None:
            operation = "canvas.generation.propose"
            arguments = {"canvasId": canvas_id, "nodeIds": node_ids, "kind": "image"}
        else:
            name, result = completed
            if name.replace("_", ".") == "canvas.generation.propose":
                proposal = re.search(r"prop-[a-f0-9]{24}", result)
                if not proposal:
                    return JSONResponse(
                        {"error": {"message": "proposal id missing from tool result", "code": "mock_script"}},
                        status_code=502,
                    )
                operation = "canvas.generation.submit"
                arguments = {
                    "canvasId": canvas_id,
                    "proposalId": proposal.group(0),
                    "nodeIds": node_ids,
                    "kind": "image",
                }
                if len(node_ids) > 1:
                    submit_calls = [
                        (
                            f"{call_id}-{index}",
                            operation,
                            {**arguments, "nodeIds": [node_id]},
                        )
                        for index, node_id in enumerate(node_ids)
                    ]
                    operation = ""
            elif name.replace("_", ".") == "canvas.generation.submit":
                state["resume_requests"] += 1
                await state["resume_release"].wait()
                if re.search(r'"status"\s*:\s*"failed"', result, re.IGNORECASE):
                    text = "生成失败，未重新购买。"
                else:
                    operation = "canvas.get"
                    arguments = {"canvasId": canvas_id}
            elif name.replace("_", ".") == "canvas.get":
                text = "自动继续完成：已读取生成后的画布。"
            else:
                return JSONResponse(
                    {"error": {"message": f"unexpected completed tool: {name}", "code": "mock_script"}},
                    status_code=502,
                )

        if submit_calls:
            state["tool_calls"].extend(operation for _call, operation, _args in submit_calls)
            return StreamingResponse(
                _tools_stream(body, submit_calls), media_type="text/event-stream"
            )
        if operation:
            state["tool_calls"].append(operation)
            return StreamingResponse(
                _tool_stream(body, call_id, operation, arguments),
                media_type="text/event-stream",
            )
        return StreamingResponse(_text_stream(body, text), media_type="text/event-stream")

    @app.post("/v1/images/generations")
    async def image_generations(request: Request):
        body = await request.json()
        key = request.headers.get("idempotency-key", "")
        if not key:
            return JSONResponse(
                {"error": {"message": "Idempotency-Key required", "code": "missing_key"}},
                status_code=400,
            )
        prompt = str(body.get("prompt") or "")
        state["image_requests"].append({"key": key, "prompt": prompt})
        await state["image_release"].wait()
        cached = state["image_cache"].get(key)
        if cached is not None:
            if cached["prompt"] != prompt:
                return JSONResponse(
                    {"error": {"message": "idempotency conflict", "code": "conflict"}},
                    status_code=409,
                )
            return JSONResponse(cached["response"], status_code=cached["status"])
        if "FAIL_LOCAL_GENERATION" in prompt:
            response = {"error": {"message": "local mock generation failure", "code": "mock_failure"}}
            status = 500
        else:
            encoded = base64.b64encode(_png_bytes()).decode("ascii")
            response = {
                "created": 1700000000,
                "data": [{"b64_json": encoded} for _ in range(state["image_count"])],
            }
            status = 200
        state["image_cache"][key] = {"prompt": prompt, "response": response, "status": status}
        return JSONResponse(response, status_code=status)

    @app.post("/__test/configure")
    async def configure(request: Request):
        body = await request.json()
        if "imageCount" in body:
            state["image_count"] = max(1, min(int(body["imageCount"]), 8))
        for key, event_key in (("holdImages", "image_release"), ("holdResume", "resume_release"),
                               ("holdChat", "chat_release")):
            if key in body:
                event = state[event_key]
                if body[key]:
                    event.clear()
                else:
                    event.set()
        return {"accepted": True}

    @app.get("/__test/snapshot")
    async def snapshot():
        return {
            "chatRequests": state["chat_requests"],
            "resumeRequests": state["resume_requests"],
            "toolCalls": list(state["tool_calls"]),
            "imageRequests": list(state["image_requests"]),
            "uniqueImageKeys": len(state["image_cache"]),
        }

    return app


def _serve_mock(port_file: Path) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port_file.write_text(str(sock.getsockname()[1]), encoding="ascii")
    server = uvicorn.Server(uvicorn.Config(
        _create_mock_app(), fd=sock.fileno(), log_level="warning", access_log=False
    ))
    server.run()


def _isolated_env(tmp_path: Path, *, mock: bool = False) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        "TMPDIR": str(tmp_path),
        "PYTHONPATH": str(SRC_ROOT),
        "PYTHONUNBUFFERED": "1",
        "PYTHONFAULTHANDLER": "1",
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "ALL_PROXY": "",
        "NO_PROXY": "*",
        "http_proxy": "",
        "https_proxy": "",
        "all_proxy": "",
        "no_proxy": "*",
    }
    if not mock:
        env.update({
            "CANVAS_PROFILE": "desktop",
            "CANVAS_DESKTOP_BACKEND_ADDR": "127.0.0.1:0",
            # main.py currently consults --data-dir only when storage_root is set;
            # mirroring the shell's explicit data-dir env keeps this test isolated.
            "CANVAS_DESKTOP_DATA_DIR": str((tmp_path / "data").resolve()),
            "CANVAS_DESKTOP_LAUNCH_TOKEN": secrets.token_hex(24),
            "CANVAS_DESKTOP_UI_BOOTSTRAP_TOKEN": secrets.token_hex(24),
            "OPENDESIGN_AGENT_INSTANCE_NONCE": secrets.token_hex(24),
            "OPENDESIGN_AGENT_LIFETIME_STDIN": "1",
            "CANVAS_WORKER": "1",
            "CANVAS_CONTINUATION_WORKER": "1",
            "CANVAS_WORKER_CONCURRENCY": "1",
            "CANVAS_ACCESS_LOG": "0",
        })
    return env


def _wait_until(fn, *, description: str, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception as exc:  # startup/DB races are retried, then reported below
            last_error = exc
        time.sleep(0.1)
    suffix = f"; last error: {last_error}" if last_error else ""
    raise AssertionError(f"timed out waiting for {description}{suffix}")


class _Harness:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir()
        self.processes: list[Any] = []
        self.log_handles: list[Any] = []
        self.client: httpx.Client | None = None
        self.mock_client: httpx.Client | None = None
        self.base_url = ""
        self.mock_base_url = ""
        self.proxy_headers: dict[str, str] = {}
        self.ui_headers: dict[str, str] = {}
        self.owner = ""
        self.env: dict[str, str] = {}
        self.sidecar: Any = None
        self.sidecar_log = tmp_path / "sidecar.log"
        self.mock_log = tmp_path / "mock.log"

    def start(self, *, continuation_worker: bool = False) -> None:
        mock_port_file = self.tmp_path / "mock-port"
        mock_handle = self.mock_log.open("wb")
        self.log_handles.append(mock_handle)
        mock = self._spawn(
            [sys.executable, str(TEST_FILE), "--mock", str(mock_port_file)],
            _isolated_env(self.tmp_path, mock=True),
            mock_handle,
        )
        self.processes.append(mock)
        mock_port = _wait_until(
            lambda: mock_port_file.read_text().strip() if mock_port_file.exists() else "",
            description="loopback mock listener",
        )
        self.mock_base_url = f"http://127.0.0.1:{mock_port}"
        self.mock_client = httpx.Client(trust_env=False, timeout=10)

        from opendesign_backend.domains.modelconfig import ProviderConfig
        from opendesign_backend.runtime import credentials

        ProviderConfig(str(self.data_dir)).save(json.dumps({
            "schemaVersion": 1,
            "revision": 0,
            "config": {
                "assistantModel": "local::mock-chat",
                "textModel": "local::mock-chat",
                "imageModel": "local::mock-image",
                "channels": [{
                    "id": "local",
                    "name": "Local E2E mock",
                    "enabled": True,
                    "baseUrl": self.mock_base_url + "/v1",
                    "apiKey": "local-e2e-key",
                    "apiFormat": "openai",
                    "interfaceType": "chat-completion",
                    "models": ["mock-chat", "mock-image"],
                    "modelProfiles": [
                        {"model": "mock-chat", "capability": "text", "protocol": "chat-completion"},
                        {"model": "mock-image", "capability": "image", "protocol": "openai"},
                    ],
                }],
            },
        }))
        self.env = _isolated_env(self.tmp_path)
        self.proxy_headers = {
            "X-Desktop-Token": self.env["CANVAS_DESKTOP_LAUNCH_TOKEN"],
            "X-Opendesign-Instance-Nonce": self.env["OPENDESIGN_AGENT_INSTANCE_NONCE"],
            "X-Opendesign-UI-Bootstrap": self.env["CANVAS_DESKTOP_UI_BOOTSTRAP_TOKEN"],
        }
        self.start_sidecar(continuation_worker=continuation_worker)

    def stop_sidecar(self, *, kill: bool = False) -> None:
        if self.sidecar is not None and self.sidecar.poll() is None:
            if kill:
                os.killpg(self.sidecar.pid, signal.SIGKILL)
            else:
                self.sidecar.terminate()
            self.sidecar.wait(timeout=10)
        if self.sidecar is not None and self.sidecar.stdin is not None:
            self.sidecar.stdin.close()

    def start_sidecar(
        self, *, continuation_worker: bool, task_worker: bool = True, kill: bool = False
    ) -> None:
        """Start the real main module against the same isolated SQLite file."""
        self.stop_sidecar(kill=kill)
        env = dict(self.env)
        env["CANVAS_WORKER"] = "1" if task_worker else "0"
        env["CANVAS_CONTINUATION_WORKER"] = "1" if continuation_worker else "0"
        sidecar_handle = self.sidecar_log.open("ab")
        self.log_handles.append(sidecar_handle)
        sidecar = self._spawn(
            [
                sys.executable,
                "-c",
                "import faulthandler, runpy, signal; "
                "faulthandler.register(signal.SIGUSR1); "
                "runpy.run_module('opendesign_backend.main', run_name='__main__')",
                "--data-dir", str(self.data_dir.resolve()),
            ],
            env,
            sidecar_handle,
        )
        self.sidecar = sidecar
        self.processes.append(sidecar)
        runtime_file = self.data_dir / "runtime.json"

        def ready() -> bool:
            if sidecar.poll() is not None or not runtime_file.exists():
                return False
            try:
                runtime = json.loads(runtime_file.read_text())
            except (OSError, ValueError):
                return False
            if runtime.get("pid") != sidecar.pid:
                return False
            self.base_url = runtime["baseUrl"].removesuffix("/api")
            response = httpx.get(
                self.base_url + "/api/health/live",
                headers=self.proxy_headers,
                trust_env=False,
                timeout=2,
            )
            if response.status_code != 200:
                raise AssertionError(f"sidecar health returned {response.status_code}: {response.text}")
            return True

        _wait_until(ready, description="real sidecar health with desktop headers")
        if self.client is None:
            self.client = httpx.Client(trust_env=False, timeout=90)
        issued = self.client.post(
            self.base_url + "/api/assistant/ui-session",
            headers={**self.proxy_headers, "X-Opendesign-Owner": self.owner},
        )
        assert issued.status_code == 200, issued.text
        self.ui_headers = {
            **self.proxy_headers,
            "X-Opendesign-Ui-Session": issued.json()["data"]["token"],
        }

    @staticmethod
    def _spawn(command: list[str], env: dict[str, str], log_handle) -> Any:
        import subprocess

        return subprocess.Popen(
            command,
            cwd=str(BACKEND_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def close(self) -> None:
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
        for process in reversed(self.processes):
            try:
                process.wait(timeout=10)
            except Exception:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            if process.stdin is not None:
                process.stdin.close()
        for client in (self.mock_client, self.client):
            if client is not None:
                client.close()
        for handle in self.log_handles:
            handle.close()
        assert all(process.poll() is not None for process in self.processes)

    def diagnostics(self) -> str:
        parts = []
        for name in ("sidecar", "mock"):
            path = getattr(self, f"{name}_log")
            if path.exists():
                parts.append(f"{name} log:\n{path.read_text(errors='replace')[-8000:]}")
        return "\n".join(parts)


@pytest.fixture()
def e2e(tmp_path, request):
    harness = _Harness(tmp_path)
    try:
        harness.start(continuation_worker=bool(getattr(request, "param", False)))
        yield harness
    finally:
        harness.close()


def _db(e2e: _Harness) -> sqlite3.Connection:
    conn = sqlite3.connect(
        f"file:{e2e.data_dir / 'open_ai_canvas.db'}?mode=ro", uri=True, timeout=10
    )
    conn.row_factory = sqlite3.Row
    return conn


def _task_row(e2e: _Harness, task_id: str) -> dict | None:
    with _db(e2e) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None


def _parked_row(e2e: _Harness, session_id: str) -> dict:
    with _db(e2e) as conn:
        row = conn.execute(
            "SELECT reply_id, parked_tool_calls_json FROM assistant_agent_states WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        assert row is not None
        return dict(row)


def _continuation_row(e2e: _Harness, continuation_id: str) -> dict:
    with _db(e2e) as conn:
        row = conn.execute(
            "SELECT * FROM assistant_continuations WHERE id = ?", (continuation_id,)
        ).fetchone()
        assert row is not None
        return dict(row)


def _task_count(e2e: _Harness, canvas_id: str) -> int:
    with _db(e2e) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE project_id = ?", (canvas_id,)
        ).fetchone()[0]


def _mock_snapshot(e2e: _Harness) -> dict:
    assert e2e.mock_client is not None
    response = e2e.mock_client.get(e2e.mock_base_url + "/__test/snapshot")
    assert response.status_code == 200, response.text
    return response.json()


def _configure_mock(e2e: _Harness, **options) -> None:
    assert e2e.mock_client is not None
    response = e2e.mock_client.post(e2e.mock_base_url + "/__test/configure", json=options)
    assert response.status_code == 200, response.text


def _create_canvas_and_session(
    e2e: _Harness, *, fail_generation: bool, node_count: int = 1, image_count: int = 1
) -> dict:
    assert e2e.client is not None
    canvas_id = "cv-e2e-" + secrets.token_hex(6)
    prompt = "FAIL_LOCAL_GENERATION" if fail_generation else "E2E_SUCCESS local lighthouse"
    project = {
        "id": canvas_id,
        "revision": 0,
        "title": "production continuation e2e",
        "nodes": [{
            "id": f"n{index + 1}",
            "type": "image",
            "title": f"lighthouse {index + 1}",
            "position": {"x": index * 300, "y": 0},
            "width": 256,
            "height": 256,
            "metadata": {
                "prompt": prompt,
                "model": "local::mock-image",
                "count": str(image_count),
                "status": "idle",
            },
        } for index in range(node_count)],
        "connections": [],
    }
    response = e2e.client.put(
        e2e.base_url + f"/api/canvas-projects/{canvas_id}",
        headers=e2e.ui_headers,
        json={"project": project},
    )
    assert response.status_code == 200, response.text
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/sessions",
        headers=e2e.ui_headers,
        json={"canvasId": canvas_id, "title": "e2e"},
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["data"]["sessionId"]
    assert session_id.startswith("durable:")
    node_ids = [f"n{index + 1}" for index in range(node_count)]
    return {"canvasId": canvas_id, "nodeId": node_ids[0], "nodeIds": node_ids, "sessionId": session_id}


def _new_session(e2e: _Harness, canvas_id: str) -> str:
    assert e2e.client is not None
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/sessions",
        headers=e2e.ui_headers,
        json={"canvasId": canvas_id, "title": "second e2e session"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sessionId"]


def _activate_session(e2e: _Harness, canvas_id: str, session_id: str) -> None:
    assert e2e.client is not None
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/sessions/activate",
        headers=e2e.ui_headers,
        json={"canvasId": canvas_id, "sessionId": session_id},
    )
    assert response.status_code == 200, response.text


def _chat_until_parked(e2e: _Harness, identity: dict, *, disconnect: bool = False) -> dict:
    assert e2e.client is not None
    node_ids = identity.get("nodeIds") or [identity["nodeId"]]
    marker = "E2E_FAILURE" if identity["failGeneration"] else "E2E_SUCCESS"
    message = (
        f"{marker} 请在 canvasId={identity['canvasId']}、"
        + "、".join(f"nodeId={node_id}" for node_id in node_ids)
        + " 提出图片生成方案，确认后提交，完成后读取画布。"
    )
    events = []
    with e2e.client.stream(
        "POST",
        e2e.base_url + "/api/assistant/chat",
        headers=e2e.ui_headers,
        json={
            "canvasId": identity["canvasId"],
            "sessionId": identity["sessionId"],
            "message": message,
            "permissionMode": "canvas",
            "selectedNodeIds": node_ids,
            "requestId": "req-e2e-" + secrets.token_hex(8),
        },
    ) as response:
        assert response.status_code == 200, response.read().decode(errors="replace")
        assert response.headers.get("x-opendesign-turn-admission") == "admitted"
        for line in response.iter_lines():
            if line.strip():
                event = json.loads(line)
                events.append(event)
                if disconnect and event.get("type") == "turn_end":
                    response.close()
                    break
    ends = [event for event in events if event.get("type") == "turn_end"]
    assert len(ends) == 1 and ends[0]["status"] == "done", ends
    proposals = ends[0].get("proposals") or []
    unique_proposals = {item["proposalId"]: item for item in proposals if item.get("proposalId")}
    assert len(unique_proposals) == 1, proposals
    proposal = next(iter(unique_proposals.values()))
    assert proposal.get("proposalId", "").startswith("prop-"), proposal
    parked = _parked_row(e2e, identity["sessionId"])
    calls = json.loads(parked["parked_tool_calls_json"] or "[]")
    assert len(calls) == len(node_ids), calls
    assert all(call["name"] == "canvas.generation.submit" for call in calls), calls
    assert all(proposal["proposalId"] in call["input"] for call in calls), calls
    return {
        "turnId": ends[0]["turnId"],
        "proposal": proposal,
        "proposalCards": proposals,
        "parkedReplyId": parked["reply_id"],
    }


def _confirm_with_retry(e2e: _Harness, identity: dict, parked: dict) -> dict:
    assert e2e.client is not None
    proposal = parked["proposal"]
    targets = (proposal.get("production") or {}).get("targets") or proposal["targets"]
    node_ids = identity.get("nodeIds") or [identity["nodeId"]]
    body = {
        "canvasId": identity["canvasId"],
        "targets": targets,
        "kind": "image",
        "nodeIds": node_ids,
        "sessionId": identity["sessionId"],
        "continuePlan": True,
    }
    path = (
        e2e.base_url
        + f"/api/assistant/turns/{parked['turnId']}/proposals/{proposal['proposalId']}/production"
    )
    first = e2e.client.post(path, headers=e2e.ui_headers, json=body)
    assert first.status_code == 200, first.text
    second = e2e.client.post(path, headers=e2e.ui_headers, json=body)
    assert second.status_code == 200, second.text
    first_data = first.json()["data"]
    second_data = second.json()["data"]
    assert first_data["taskIds"] == second_data["taskIds"]
    assert first_data["continuationId"] == second_data["continuationId"]
    assert len(first_data["taskIds"]) == len(node_ids)
    assert _task_count(e2e, identity["canvasId"]) == len(node_ids)
    return first_data


def _attach_task_to_canvas(
    e2e: _Harness, identity: dict, task_id: str, *, node_id: str = "", output_index: int = 0
) -> None:
    """Mirror the UI's durable task association before consuming the result."""
    assert e2e.client is not None
    node_id = node_id or identity["nodeId"]
    response = e2e.client.get(
        e2e.base_url + f"/api/canvas-projects/{identity['canvasId']}",
        headers=e2e.ui_headers,
    )
    assert response.status_code == 200, response.text
    project = response.json()["data"]["project"]
    node = next(node for node in project["nodes"] if node["id"] == node_id)
    metadata = dict(node.get("metadata") or {})
    metadata.update({
        "taskId": task_id,
        "taskOutputIndex": output_index,
        "taskStatus": "queued",
        "status": "loading",
    })
    node["metadata"] = metadata
    response = e2e.client.put(
        e2e.base_url + f"/api/canvas-projects/{identity['canvasId']}",
        headers=e2e.ui_headers,
        json={"project": project},
    )
    assert response.status_code == 200, response.text


def _wait_task(e2e: _Harness, task_id: str, status: str, *, timeout: float = 30.0) -> dict:
    def terminal() -> dict | None:
        row = _task_row(e2e, task_id)
        return row if row and row["status"] == status else None

    try:
        row = _wait_until(terminal, description=f"task {task_id} reaching {status}", timeout=timeout)
    except AssertionError:
        if e2e.sidecar is not None and e2e.sidecar.poll() is None:
            os.kill(e2e.sidecar.pid, signal.SIGUSR1)
            time.sleep(0.2)
        raise AssertionError(
            f"task={_task_row(e2e, task_id)}; mock={_mock_snapshot(e2e)}\n{e2e.diagnostics()}"
        )
    if status == "succeeded":
        with _db(e2e) as conn:
            output = conn.execute(
                "SELECT payload FROM results WHERE task_id = ? AND kind = 'generation_output'",
                (task_id,),
            ).fetchone()
            resource = conn.execute(
                "SELECT r.id, r.status FROM resources r JOIN results o "
                "ON o.payload LIKE '%' || r.id || '%' "
                "WHERE o.task_id = ? AND o.kind = 'generation_output' AND r.status = 'ready'",
                (task_id,),
            ).fetchone()
        assert output is not None and resource is not None, dict(row)
        payload = json.loads(output["payload"])
        assert payload["resourceId"] == resource["id"]
        assert payload["mediaType"] == "image"
    return row


def _bind_materialized_result(
    e2e: _Harness, identity: dict, task_id: str, *, node_id: str = "", output_index: int = 0
) -> None:
    assert e2e.client is not None
    node_id = node_id or identity["nodeId"]
    effect_key = f"attach-node:{task_id}:{node_id}:{output_index}"
    response = e2e.client.post(
        e2e.base_url + "/api/ops/canvas.task.bind",
        headers={**e2e.proxy_headers, "X-Opendesign-Owner": e2e.owner},
        json={
            "opId": effect_key,
            "params": {
                "canvasId": identity["canvasId"],
                "taskId": task_id,
                "nodeId": node_id,
                "outputIndex": output_index,
            },
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["data"]["result"]
    assert result["bindingStatus"] == "bound"
    assert result["node"]["metadata"]["status"] == "success"
    assert result["node"]["metadata"]["storageKey"].startswith("resource:")


def _history(e2e: _Harness, identity: dict) -> dict:
    assert e2e.client is not None
    response = e2e.client.get(
        e2e.base_url + "/api/assistant/history",
        headers=e2e.ui_headers,
        params={"canvasId": identity["canvasId"], "sessionId": identity["sessionId"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _wait_continuation(e2e: _Harness, continuation_id: str, *, timeout: float = 30.0) -> dict:
    def terminal() -> dict | None:
        row = _continuation_row(e2e, continuation_id)
        return row if row["state"] in ("done", "failed", "cancelled") else None

    return _wait_until(terminal, description=f"continuation {continuation_id} terminal state", timeout=timeout)


def _assert_automatic_turn(e2e: _Harness, identity: dict) -> dict:
    def visible() -> dict | None:
        turns = _history(e2e, identity).get("turns") or []
        return turns[-1] if len(turns) >= 2 and turns[-1].get("userText") == AUTO_CONTINUATION_TEXT else None

    turn = _wait_until(visible, description="automatic continuation turn in /history")
    assert turn["status"] == "done", turn
    assert turn["continuationId"] == turn["turnId"], turn
    return turn


def _resume_payload(e2e: _Harness, session_id: str) -> dict:
    with _db(e2e) as conn:
        row = conn.execute(
            "SELECT state_json FROM assistant_agent_states WHERE session_id = ?", (session_id,)
        ).fetchone()
    state = json.loads(row["state_json"])
    for message in state["state"]["context"]:
        for block in message.get("content") or []:
            if block.get("type") != "tool_result" or block.get("name") != "canvas.generation.submit":
                continue
            for output in block.get("output") or []:
                if output.get("type") == "text":
                    payload = json.loads(output["text"])
                    if payload.get("proposalId"):
                        return payload
    raise AssertionError("resumed generation.submit result missing from durable AgentScope state")


def _cancel_continuation_and_chat(e2e: _Harness, identity: dict, continuation_id: str) -> dict:
    assert e2e.client is not None
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/continuations/cancel",
        headers=e2e.ui_headers,
        json={"canvasId": identity["canvasId"], "sessionId": identity["sessionId"]},
    )
    assert response.status_code == 200, response.text
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/cancel",
        headers=e2e.ui_headers,
        json={
            "canvasId": identity["canvasId"],
            "sessionId": identity["sessionId"],
            "requestId": "generation_" + continuation_id,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_failed_generation_is_not_repurchased(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=True)
    identity["failGeneration"] = True
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    task = _wait_task(e2e, task_id, "failed")
    assert task["error"] == "图片接口返回 500：local mock generation failure"
    assert _continuation_row(e2e, submitted["continuationId"])["state"] == "waiting"
    e2e.start_sidecar(continuation_worker=True)

    continuation = _wait_continuation(e2e, submitted["continuationId"])
    assert continuation["state"] == "done", continuation
    turn = _assert_automatic_turn(e2e, identity)
    assert "未重新购买" in turn["reply"]
    assert all(call["tool"] not in ("canvas.generation.propose", "canvas.generation.submit")
               for call in turn["toolCalls"])
    assert json.loads(_parked_row(e2e, identity["sessionId"])["parked_tool_calls_json"] or "[]") == []
    assert _task_count(e2e, identity["canvasId"]) == 1
    snapshot = _mock_snapshot(e2e)
    assert snapshot["uniqueImageKeys"] == 1
    assert [item["key"] for item in snapshot["imageRequests"]] == [task_id]


def test_successful_generation_resumes_same_reply_and_records_history(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity, disconnect=True)
    _configure_mock(e2e, holdImages=True)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    assert _task_row(e2e, task_id)["status"] in ("queued", "running")
    _wait_until(
        lambda: [item["key"] for item in _mock_snapshot(e2e)["imageRequests"]] == [task_id],
        description="held image request reaching mock upstream",
    )
    _attach_task_to_canvas(e2e, identity, task_id)
    _configure_mock(e2e, holdImages=False)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    waiting = _continuation_row(e2e, submitted["continuationId"])
    assert waiting["state"] == "waiting"
    e2e.start_sidecar(continuation_worker=True)

    continuation = _wait_continuation(e2e, submitted["continuationId"])
    if continuation["state"] != "done":
        with _db(e2e) as conn:
            outputs = [dict(row) for row in conn.execute(
                "SELECT task_id, payload FROM results WHERE task_id = ? AND kind = 'generation_output'",
                (task_id,),
            ).fetchall()]
            canvas = conn.execute(
                "SELECT payload_json FROM canvas_projects WHERE id = ?", (identity["canvasId"],)
            ).fetchone()
        raise AssertionError(
            "successful materialized generation did not resume; "
            f"continuation={continuation}; outputs={outputs}; "
            f"canvas={canvas['payload_json'] if canvas else None}; task={_task_row(e2e, task_id)}\n"
            f"{e2e.diagnostics()}"
        )

    turn = _assert_automatic_turn(e2e, identity)
    assert any(call["tool"] == "canvas.get" for call in turn["toolCalls"]), turn
    assert json.loads(_parked_row(e2e, identity["sessionId"])["parked_tool_calls_json"] or "[]") == []
    assert _parked_row(e2e, identity["sessionId"])["reply_id"] == parked["parkedReplyId"]
    assert _task_count(e2e, identity["canvasId"]) == 1
    snapshot = _mock_snapshot(e2e)
    assert snapshot["uniqueImageKeys"] == 1
    assert [item["key"] for item in snapshot["imageRequests"]] == [task_id]
    assert snapshot["toolCalls"].count("canvas.generation.submit") == 1
    assert snapshot["toolCalls"].count("canvas.get") == 1
    refreshed = _history(e2e, identity)
    assert refreshed["turns"][-1]["turnId"] == turn["turnId"]
    assert refreshed["turns"][-1]["userText"] == AUTO_CONTINUATION_TEXT
    assert _mock_snapshot(e2e)["chatRequests"] == snapshot["chatRequests"]


@pytest.mark.parametrize("e2e", [True], indirect=True)
def test_concurrent_waiting_continuation_does_not_starve_task_worker(e2e: _Harness):
    """The real task worker must progress while a continuation is waiting."""
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded", timeout=5)
    _bind_materialized_result(e2e, identity, task_id)
    assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"


@pytest.mark.parametrize("e2e", [True], indirect=True)
def test_multiple_external_calls_resume_once_with_all_outputs(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False, node_count=2)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    for task_id, node_id in zip(submitted["taskIds"], identity["nodeIds"]):
        _attach_task_to_canvas(e2e, identity, task_id, node_id=node_id)
        _wait_task(e2e, task_id, "succeeded")
        _bind_materialized_result(e2e, identity, task_id, node_id=node_id)

    assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"
    turn = _assert_automatic_turn(e2e, identity)
    assert [call["tool"] for call in turn["toolCalls"]] == ["canvas.get"]
    payload = _resume_payload(e2e, identity["sessionId"])
    assert payload["status"] == "succeeded"
    assert len(payload["taskIds"]) == 2
    assert len(payload["submissions"]) == 2
    assert all(item["state"] == "ready" and len(item["resources"]) == 1
               for item in payload["submissions"])
    assert _task_count(e2e, identity["canvasId"]) == 2
    snapshot = _mock_snapshot(e2e)
    assert snapshot["uniqueImageKeys"] == 2
    assert snapshot["toolCalls"].count("canvas.generation.submit") == 2
    assert snapshot["toolCalls"].count("canvas.get") == 1


def test_browser_disconnect_and_backend_restart_preserve_waiting_continuation(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity, disconnect=True)
    e2e.start_sidecar(continuation_worker=False, task_worker=False)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    assert _continuation_row(e2e, submitted["continuationId"])["state"] == "waiting"

    e2e.start_sidecar(continuation_worker=True, task_worker=True, kill=True)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"
    _assert_automatic_turn(e2e, identity)
    assert _task_count(e2e, identity["canvasId"]) == 1


def test_stop_waiting_continuation_closes_parked_reply_without_resume(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    e2e.start_sidecar(continuation_worker=False, task_worker=False)
    submitted = _confirm_with_retry(e2e, identity, parked)
    _attach_task_to_canvas(e2e, identity, submitted["taskIds"][0])
    before = _mock_snapshot(e2e)

    stopped = _cancel_continuation_and_chat(e2e, identity, submitted["continuationId"])
    assert stopped["state"] == "stopped"
    assert _continuation_row(e2e, submitted["continuationId"])["state"] == "cancelled"
    assert json.loads(_parked_row(e2e, identity["sessionId"])["parked_tool_calls_json"] or "[]") == []

    e2e.start_sidecar(continuation_worker=True, task_worker=False)
    assert _mock_snapshot(e2e)["chatRequests"] == before["chatRequests"]
    assert len(_history(e2e, identity)["turns"]) == 1


def test_stop_running_continuation_cancels_only_its_request(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    _configure_mock(e2e, holdResume=True)
    before = _mock_snapshot(e2e)
    e2e.start_sidecar(continuation_worker=True)
    _wait_until(
        lambda: _mock_snapshot(e2e)["resumeRequests"] > before["resumeRequests"],
        description="continuation entering mocked model resume",
    )

    unrelated = _create_canvas_and_session(e2e, fail_generation=False)
    unrelated["failGeneration"] = False
    _configure_mock(e2e, holdChat=True)
    unrelated_result = {}

    def run_unrelated_chat():
        try:
            with httpx.Client(trust_env=False, timeout=90) as client:
                with client.stream(
                    "POST",
                    e2e.base_url + "/api/assistant/chat",
                    headers=e2e.ui_headers,
                    json={
                        "canvasId": unrelated["canvasId"],
                        "sessionId": unrelated["sessionId"],
                        "message": (
                            f"E2E_SUCCESS 请在 canvasId={unrelated['canvasId']}、"
                            f"nodeId={unrelated['nodeId']} 提出图片生成方案，确认后提交。"
                        ),
                        "permissionMode": "canvas",
                        "selectedNodeIds": unrelated["nodeIds"],
                        "requestId": "req-unrelated-" + secrets.token_hex(8),
                    },
                ) as response:
                    assert response.status_code == 200, response.read().decode(errors="replace")
                    events = [json.loads(line) for line in response.iter_lines() if line.strip()]
                    unrelated_result["end"] = events[-1]
        except Exception as err:
            unrelated_result["error"] = err

    thread = threading.Thread(target=run_unrelated_chat, daemon=True)
    chat_before = _mock_snapshot(e2e)["chatRequests"]
    thread.start()
    try:
        _wait_until(
            lambda: _mock_snapshot(e2e)["chatRequests"] > chat_before,
            description="unrelated user turn entering mocked model",
        )
        stopped = _cancel_continuation_and_chat(e2e, identity, submitted["continuationId"])
        assert stopped["state"] == "stopped"
        assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "cancelled"
    finally:
        _configure_mock(e2e, holdResume=False, holdChat=False)
        thread.join(timeout=90)

    assert not thread.is_alive()
    assert "error" not in unrelated_result, unrelated_result.get("error")
    assert unrelated_result["end"]["type"] == "turn_end"
    assert unrelated_result["end"]["status"] == "done", unrelated_result["end"]
    unrelated_turns = _history(e2e, unrelated)["turns"]
    assert len(unrelated_turns) == 1 and unrelated_turns[0]["status"] == "done"
    assert not any(turn.get("userText") == AUTO_CONTINUATION_TEXT and turn.get("status") == "done"
                   for turn in _history(e2e, identity)["turns"])
    assert _task_count(e2e, identity["canvasId"]) == 1
    assert _task_count(e2e, unrelated["canvasId"]) == 0


def test_backend_crash_during_resume_fails_without_replaying_model(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    _configure_mock(e2e, holdResume=True)
    before = _mock_snapshot(e2e)
    e2e.start_sidecar(continuation_worker=True)
    _wait_until(
        lambda: _mock_snapshot(e2e)["resumeRequests"] > before["resumeRequests"],
        description="continuation entering mocked model resume",
    )

    e2e.start_sidecar(continuation_worker=True, kill=True)
    _configure_mock(e2e, holdResume=False)
    continuation = _wait_continuation(e2e, submitted["continuationId"])
    assert continuation["state"] == "failed"
    assert continuation["last_error"] == "worker_restart"
    assert _mock_snapshot(e2e)["resumeRequests"] == before["resumeRequests"] + 1
    assert len(_history(e2e, identity)["turns"]) == 1


def test_session_switch_isolated_history_then_source_session_resumes(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    assert e2e.client is not None
    response = e2e.client.post(
        e2e.base_url + "/api/assistant/sessions",
        headers=e2e.ui_headers,
        json={"canvasId": identity["canvasId"]},
    )
    assert response.status_code == 200, response.text
    other = {**identity, "sessionId": response.json()["data"]["sessionId"]}
    assert _history(e2e, other)["turns"] == []

    response = e2e.client.post(
        e2e.base_url + "/api/assistant/sessions/activate",
        headers=e2e.ui_headers,
        json={"canvasId": identity["canvasId"], "sessionId": identity["sessionId"]},
    )
    assert response.status_code == 200, response.text
    e2e.start_sidecar(continuation_worker=True)
    assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"
    _assert_automatic_turn(e2e, identity)
    assert _history(e2e, other)["turns"] == []


def test_durable_chat_links_source_turn_to_session(e2e: _Harness):
    """Production confirmation must work without test-side database repair."""
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    with _db(e2e) as conn:
        source = conn.execute(
            "SELECT durable_session_id FROM assistant_turns WHERE turn_id = ?", (parked["turnId"],)
        ).fetchone()
    assert source["durable_session_id"] == identity["sessionId"]


def test_session_switch_fences_continuation_until_reactivated(e2e: _Harness):
    identity = _create_canvas_and_session(e2e, fail_generation=False)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded")
    _bind_materialized_result(e2e, identity, task_id)
    other_session = _new_session(e2e, identity["canvasId"])
    assert other_session != identity["sessionId"]
    e2e.start_sidecar(continuation_worker=True)
    time.sleep(0.7)
    assert _mock_snapshot(e2e)["resumeRequests"] == 0
    assert len(_history(e2e, identity)["turns"]) == 1
    assert _history(e2e, {**identity, "sessionId": other_session})["turns"] == []
    _activate_session(e2e, identity["canvasId"], identity["sessionId"])
    assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"
    _assert_automatic_turn(e2e, identity)
    assert _history(e2e, {**identity, "sessionId": other_session})["turns"] == []
    assert _mock_snapshot(e2e)["resumeRequests"] == 1


def test_canvas_continuations_and_histories_are_isolated(e2e: _Harness):
    identities = []
    for _ in range(2):
        identity = _create_canvas_and_session(e2e, fail_generation=False)
        identity["failGeneration"] = False
        parked = _chat_until_parked(e2e, identity)
        submitted = _confirm_with_retry(e2e, identity, parked)
        task_id = submitted["taskIds"][0]
        _attach_task_to_canvas(e2e, identity, task_id)
        _wait_task(e2e, task_id, "succeeded")
        _bind_materialized_result(e2e, identity, task_id)
        identities.append((identity, submitted))
    assert identities[0][0]["canvasId"] != identities[1][0]["canvasId"]
    assert identities[0][0]["sessionId"] != identities[1][0]["sessionId"]
    e2e.start_sidecar(continuation_worker=True)
    for identity, submitted in identities:
        assert _wait_continuation(e2e, submitted["continuationId"])["state"] == "done"
        turn = _assert_automatic_turn(e2e, identity)
        assert turn["sessionId"] == identity["sessionId"]
        with _db(e2e) as conn:
            persisted = conn.execute(
                "SELECT canvas_id FROM assistant_turn_records WHERE turn_id = ?", (turn["turnId"],)
            ).fetchone()
        assert persisted["canvas_id"] == identity["canvasId"]
        assert _task_count(e2e, identity["canvasId"]) == 1
    assert _mock_snapshot(e2e)["resumeRequests"] == 2


def test_single_target_extra_outputs_fail_without_resume_or_repurchase(e2e: _Harness):
    _configure_mock(e2e, imageCount=2)
    identity = _create_canvas_and_session(e2e, fail_generation=False, image_count=2)
    identity["failGeneration"] = False
    parked = _chat_until_parked(e2e, identity)
    submitted = _confirm_with_retry(e2e, identity, parked)
    task_id = submitted["taskIds"][0]
    _attach_task_to_canvas(e2e, identity, task_id)
    _wait_task(e2e, task_id, "succeeded")
    with _db(e2e) as conn:
        outputs = conn.execute(
            "SELECT COUNT(*) FROM results WHERE task_id = ? AND kind = 'generation_output'", (task_id,)
        ).fetchone()[0]
    assert outputs == 2
    _bind_materialized_result(e2e, identity, task_id, output_index=0)
    e2e.start_sidecar(continuation_worker=True)
    time.sleep(1.5)
    row = _continuation_row(e2e, submitted["continuationId"])
    assert row["state"] == "failed"
    assert row["last_error"] == "task_mismatch"
    assert row["attempt_count"] == 0
    assert _parked_row(e2e, identity["sessionId"])["parked_tool_calls_json"]
    snapshot = _mock_snapshot(e2e)
    assert snapshot["resumeRequests"] == 0
    assert len(snapshot["imageRequests"]) == 1
    assert snapshot["uniqueImageKeys"] == 1
    assert _task_count(e2e, identity["canvasId"]) == 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--mock":
        raise SystemExit("usage: test_production_continuation_e2e.py --mock PORT_FILE")
    _serve_mock(Path(sys.argv[2]).resolve())
