"""单次预览，不接入通用供应商、收费队列或自动写入。"""
import asyncio
import base64
import tempfile
import uuid

from ..assistant_engine import agent_registry
from ..assistant_engine.assistant_tools import AssistantScope, build_ops_tools, take_tool_log
from ..canvas.ops_read import register_canvas_read_ops
from ..operations.registry import Registry
from .protocol import ProtocolError, image_candidate, inline_reference
from .transport import _read
from .turn import _verify, readonly_session, run_readonly


def _image_sources(body, action):
    """沿用单图入口与总请求预算，拒绝混合两种格式，避免旧字段覆盖多图。"""
    if "sources" not in body:
        return body.get("source", "")
    sources = body["sources"]
    if (action != "image" or "source" in body or not isinstance(sources, list)
            or not 1 <= len(sources) <= 16 or not all(isinstance(v, str) and v for v in sources)
            or sum(map(len, sources)) > 8 << 20):
        raise ProtocolError("invalid_input")
    return sources


async def image_preview(server, cwd, model, effort, prompt, source):
    await _verify(server, model, effort, vision=bool(source))
    inputs = [{"type": "text", "text": prompt}]
    sources = source if isinstance(source, list) else ([source] if source else [])
    digests = []
    for encoded in sources:
        try:
            ref, digest = inline_reference(base64.b64decode(encoded, validate=True))
        except ValueError:
            raise ProtocolError("invalid_reference") from None
        digests.append(digest)
        inputs.append(ref)
    instruction = "Generate one PNG."
    if sources:
        instruction = ("Edit the attached image." if len(sources) == 1 else
                       f"Use all {len(sources)} attached images in the specified order as references for one PNG.")
    info = await server.request("thread/start", {
        "ephemeral": True, "isolatedDynamicTools": False, "sandbox": "read-only",
        "approvalPolicy": "never", "cwd": cwd, "environments": [], "dynamicTools": [],
        "model": model, "allowProviderModelFallback": False, "serviceTier": "default",
        "config": {"web_search": "disabled", "features.shell_tool": False,
                   "features.image_generation": True},
        "baseInstructions": "Use only image generation exactly once. No shell, files, MCP, agents or other tools.",
        "developerInstructions": instruction,
    })
    thread = info.get("thread") or {}
    tid = thread.get("id")
    # 新版 App Server 可省略值为 false 的可选字段。缺省时逐项核实等效执行边界。
    isolated = info.get("isolatedDynamicTools")
    if "isolatedDynamicTools" not in info:
        sandbox = info.get("sandbox")
        if (not isinstance(sandbox, dict) or sandbox.get("type") != "readOnly"
                or sandbox.get("networkAccess") is not False or info.get("approvalPolicy") != "never"
                or info.get("cwd") != cwd or thread.get("environments") != []):
            raise ProtocolError("unsafe_thread")
    elif isolated is not False:
        raise ProtocolError("unsafe_thread")
    if (not tid or thread.get("ephemeral") is not True or info.get("model") != model):
        raise ProtocolError("unsafe_thread")
    result = await server.request("turn/start", {
        "threadId": tid, "input": inputs, **({"effort": effort} if effort else {})})
    rid = (result.get("turn") or {}).get("id")
    if not rid:
        raise ProtocolError("invalid_turn")
    data = None
    verified = False
    while True:
        event = await _read(server.proc.stdout)
        p = event.get("params") or {}
        if "id" in event:
            raise ProtocolError("unexpected_request")
        if p.get("threadId") != tid:
            continue
        if event.get("method") == "turn/completed" and p["turn"].get("id") == rid:
            if p["turn"].get("status") != "completed":
                error = p["turn"].get("error")
                reason = error.get("codexErrorInfo") if isinstance(error, dict) else None
                if reason in ("rateLimitExceeded", "usageLimitExceeded"):
                    raise ProtocolError("image_quota")
                if isinstance(reason, dict) and reason.keys() & {
                    "httpConnectionFailed", "responseStreamConnectionFailed",
                    "responseTooManyFailedAttempts", "responseStreamDisconnected",
                }:
                    raise ProtocolError("image_connection")
                raise ProtocolError("image_turn_failed")
            if not data:
                raise ProtocolError("no_image")
            return {"png": base64.b64encode(data).decode(), "verified": verified}
        if event.get("method") != "item/completed" or p.get("turnId") != rid:
            continue
        kind = p["item"].get("type")
        if kind in ("agentMessage", "reasoning", "userMessage", "plan"):
            continue
        if kind != "imageGeneration" or data:
            raise ProtocolError("unexpected_item")
        failure = p["item"].get("failure")
        if isinstance(failure, dict) and failure.get("type") == "usageLimitExceeded":
            raise ProtocolError("image_quota")
        data = image_candidate(event, tid, rid, digests or None)
        verified = data is not None
        if digests and not data and p["item"].get("inputImages", []) == []:
            data = image_candidate(event, tid, rid)
        if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ProtocolError("invalid_image")


async def preview(db, uid, action, body):
    model, effort, prompt = (body.get(k) for k in ("model", "effort", "message"))
    ids = body.get("selectedIds", [])
    source = _image_sources(body, action)
    if (not all(isinstance(v, str) and len(v) <= 8000 for v in
                (model, effort, prompt, body.get("agentId"))) or not prompt.strip()
            or not model or body.get("speed") or not isinstance(ids, list) or len(ids) > 100
            or not all(isinstance(i, str) and 0 < len(i) <= 256 for i in ids)
            or ("sources" not in body and (not isinstance(source, str) or len(source) > 8 << 20))):
        raise ProtocolError("invalid_input")
    agent = agent_registry.require_agent(db, uid, body["agentId"])
    if agent.team_member_ids:
        raise ProtocolError("unsupported_team")
    async with asyncio.timeout(480):
        if action == "image":
            if agent.agent_id != "director" or body.get("confirmed") is not True:
                raise ProtocolError("confirmation_required")
            with tempfile.TemporaryDirectory() as cwd:
                async with readonly_session(cwd) as server:
                    return await image_preview(server, cwd, model, effort, prompt, source)
        key = uuid.uuid4().hex
        try:
            tool = None
            if ids:
                if agent.tool_ids and "canvas.get" not in agent.tool_ids:
                    raise ProtocolError("selection_unavailable")
                registry = Registry()
                register_canvas_read_ops(registry)
                tools = build_ops_tools(registry, db, uid, key, key,
                                        AssistantScope(body["canvasId"], plan_mode=True),
                                        tool_ids=["canvas.get"], plan_mode=True)
                tool = tools[0]
            async with readonly_session() as server:
                parts = [e.data["delta"] async for e in run_readonly(
                    server, model=model, effort=effort, message=prompt, source=source, tool=tool, selected_ids=ids,
                    instructions=f"{agent.name}\n{agent.persona}\n只读咨询，仅可查看选区类型。")
                         if e.kind == "text_delta"]
            if not "".join(parts).strip():
                raise ProtocolError("empty_reply")
            return {"text": "".join(parts)}
        finally:
            take_tool_log(key)
