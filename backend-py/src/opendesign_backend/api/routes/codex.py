"""本机账号操作仅开放给通过同源和 UI 会话检查的内置界面。"""
import asyncio
import json
from urllib.parse import urlsplit

from fastapi import Request

from ...runtime.workspace_lock import WorkspaceLockedError
from ...domains.assistant_engine.agent_registry import AgentError
from ...domains.codex.preview import preview
from ...domains.codex.account import AccountService
from ...domains.codex.inventory import read_inventory
from ...domains.codex.protocol import ProtocolError
from ..serialization import fail, ok


def register(app, ctx):
    service = AccountService()
    app.router.on_shutdown.append(service.close)

    @app.post("/api/assistant/codex/{action}")
    async def codex_account(request: Request, action: str):
        if action not in ("status", "start", "cancel", "logout", "inventory", "chat", "image"):
            return fail(404, "未知的账号操作")
        headers = request.headers
        origin = headers.get("origin", "")
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return fail(403, "无效的请求来源")
        web = parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
        desktop = origin == "opendesign://app" and getattr(request.state, "desktop_authenticated", False)
        forwarded = headers.get("x-forwarded-for")
        if (not (web or desktop) or headers.get("x-opendesign-client") or headers.get("forwarded")
                or (forwarded is not None and forwarded not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"))
                or not headers.get("x-opendesign-ui-session")):
            return fail(403, "仅限本机内置界面")
        uid, bad = ctx._assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            if action == "chat" and headers.get("x-opendesign-conversation") == "2":
                from .assistant import stream_chat
                return await stream_chat(ctx, request, codex=True)
            if action in ("chat", "image"):
                result = await _run(request, ctx, uid, action)
            else:
                result = ok(await read_inventory() if action == "inventory" else await service.action(action))
        except WorkspaceLockedError:
            result = fail(409, "Codex 账号正在使用中")
        except (ValueError, TypeError, KeyError, AttributeError, AgentError, RecursionError):
            result = fail(400, "Codex 请求或响应无效")
        except (ProtocolError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ProtocolError) else "codex_unavailable"
            result = fail(503, "无法连接独立 Codex 环境", reason)
        result.headers["Cache-Control"] = "no-store"
        return result


async def _run(request, ctx, uid, action):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > (9 << 20):
            return fail(413, "请求过大")
    body = json.loads(raw)
    cid = body.get("canvasId") if isinstance(body, dict) else None
    if not isinstance(cid, str) or not cid:
        return fail(400, "缺少画布")
    bad = ctx._assistant_canvas_guard(uid, cid)
    if bad is not None:
        return bad
    task = asyncio.create_task(preview(ctx.conn, uid, action, body))
    try:
        while not task.done():
            if await request.is_disconnected():
                return fail(499, "本机连接断开")
            await asyncio.wait([task], timeout=0.4)
        return ok(task.result())
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
