"""本机账号操作仅开放给通过同源和 UI 会话检查的内置界面。"""
from urllib.parse import urlsplit

from fastapi import Request

from ...domains.codex.account import AccountService
from ...domains.codex.protocol import ProtocolError
from ..serialization import fail, ok


def register(app, ctx):
    service = AccountService()
    app.router.on_shutdown.append(service.close)

    @app.post("/api/assistant/codex/{action}")
    async def codex_account(request: Request, action: str):
        if action not in ("status", "start", "cancel", "logout"):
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
        _, bad = ctx._assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            result = ok(await service.action(action))
        except (ProtocolError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ProtocolError) else "codex_unavailable"
            result = fail(503, "无法连接独立 Codex 环境", reason)
        result.headers["Cache-Control"] = "no-store"
        return result
