"""本机 Codex 只读回合。每次使用独立进程，不自动重发，不启用内置工具。"""
import asyncio
import base64
import json
from contextlib import asynccontextmanager

from ...runtime import workspace_lock
from ..assistant_engine.engine_port import EngineEvent
from .account import _connected, _prepare_root
from .inventory import list_models
from .protocol import ProtocolError, SelectionTool, inline_reference
from .transport import _read, binary_path, open_server


@asynccontextmanager
async def readonly_session(image_dir=None):
    """持有专用账号锁直至回合结束；取消、异常和断线都回收当前子进程。"""
    root = _prepare_root()
    with workspace_lock.acquire(str(root / "codex")):
        server, _ = await open_server(binary_path(), root, dynamic_tools=True, image_dir=image_dir)
        try:
            yield server
        finally:
            await server.close()


def _available(window):
    value = window.get("usedPercent") if isinstance(window, dict) else None
    return type(value) in (int, float) and 0 <= value < 100


async def _verify(server, model, effort, *, vision=False):
    if not await _connected(server):
        raise ProtocolError("not_connected")
    row = next((item for item in await list_models(server) if item["model"] == model), None)
    if not row or (vision and not row["imageInput"]) or (effort and effort not in row["efforts"]):
        raise ProtocolError("model_unavailable")
    # 当前只验证了 Plus 双窗口且无额外积分的情形，未知计费方式不得推断为套餐。
    report = await server.request("account/rateLimits/read", {})
    bucket = report.get("rateLimits")
    if not isinstance(bucket, dict):
        raise ProtocolError("usage_unknown")
    credits = bucket.get("credits")
    if (report.get("ordinaryUsageAllowed") is not True or bucket.get("planType") != "plus"
            or bucket.get("rateLimitReachedType") is not None or not isinstance(credits, dict)
            or credits.get("hasCredits") is not False or credits.get("unlimited") is not False
            or not all(_available(bucket.get(k)) for k in ("primary", "secondary"))):
        raise ProtocolError("usage_unavailable")


async def run_readonly(server, *, model, effort, message, instructions, tool=None, selected_ids=(), source=""):
    """返回标准引擎事件。仅接受宿主提供的选区快照，模型无权自行选择画布。"""
    await _verify(server, model, effort, vision=bool(source))
    inputs = [{"type": "text", "text": message}]
    if source:
        inputs.append(inline_reference(base64.b64decode(source, validate=True))[0])
    enabled = bool(tool and selected_ids)
    info = await server.request("thread/start", {
        "ephemeral": True, "isolatedDynamicTools": True, "sandbox": "read-only", "approvalPolicy": "never",
        "baseInstructions": instructions, "developerInstructions": "仅可使用本轮授权工具。不得声称执行未调用的操作。",
        "environments": [], "dynamicTools": [SelectionTool.spec()] if enabled else [],
        "model": model, "allowProviderModelFallback": False, "serviceTier": "default",
    })
    thread = info.get("thread")
    if (not isinstance(thread, dict) or thread.get("ephemeral") is not True
            or not isinstance(thread.get("id"), str) or not thread["id"]
            or info.get("isolatedDynamicTools") is not True or info.get("model") != model):
        raise ProtocolError("unsafe_thread")
    tid = thread["id"]
    response = await server.request("turn/start", {
        "threadId": tid, "input": inputs,
        **({"effort": effort} if effort else {}),
    })
    turn = response.get("turn")
    if not isinstance(turn, dict) or not isinstance(turn.get("id"), str) or not turn["id"]:
        raise ProtocolError("invalid_turn")
    rid = turn["id"]
    selection = SelectionTool(tid, rid, tool, tuple(selected_ids)) if enabled else None
    partial = {}
    # 由官方进程处理网络重试，宿主只发一次 turn/start。
    async with asyncio.timeout(300):
        while True:
            event = await _read(server.proc.stdout)
            params = event.get("params")
            method = event.get("method")
            if not isinstance(params, dict):
                raise ProtocolError("invalid_event")
            if "id" in event:
                if method != "item/tool/call" or not selection or type(event["id"]) not in (int, str):
                    raise ProtocolError("unexpected_request")
                answer = await selection.call(params)
                if not answer["success"]:
                    raise ProtocolError("selection_unavailable")
                call = {"tool_call_id": params["callId"], "name": "canvas.get"}
                yield EngineEvent("tool_call", call)
                server.proc.stdin.write(json.dumps({"id": event["id"], "result": answer}).encode() + b"\n")
                await server.proc.stdin.drain()
                yield EngineEvent("tool_result", {**call, "state": "success"})
                continue
            if params.get("threadId") != tid:
                continue
            if method == "turn/completed":
                finished = params.get("turn")
                if not isinstance(finished, dict) or finished.get("id") != rid:
                    continue
                if finished.get("status") != "completed":
                    raise ProtocolError("turn_failed")
                yield EngineEvent("reply_end")
                return
            if method == "item/agentMessage/delta" and params.get("turnId") == rid:
                key, delta = params.get("itemId"), params.get("delta")
                if isinstance(key, str) and key and isinstance(delta, str) and delta:
                    partial[key] = partial.get(key, "") + delta
                    yield EngineEvent("text_delta", {"delta": delta})
            if method == "item/completed" and params.get("turnId") == rid:
                item = params.get("item")
                if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                    # 完成事件包含全文，流式客户端只追加尚未收到的尾段。
                    prefix = partial.pop(item.get("id"), "")
                    if not item["text"].startswith(prefix):
                        raise ProtocolError("inconsistent_reply")
                    if rest := item["text"][len(prefix):]:
                        yield EngineEvent("text_delta", {"delta": rest})
