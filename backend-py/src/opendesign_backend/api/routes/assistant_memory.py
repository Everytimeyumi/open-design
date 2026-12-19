"""助手记忆路由（/api/assistant/memory*）。

与对话路由分开：这里只读写记忆（短期上下文状态 + 长期记忆目录），不发起回合、不触碰画布。
鉴权沿用内置助手入口的本机同源 + 身份闸门；写操作（清除/压缩）要求可写身份。
"""
import json

from ...domains.assistant_engine import assistant_memory
from ...kernel.errors import AppError, error_response
from ..serialization import ok
from fastapi import Request

_MAX_BODY = 16 << 10
_MAX_INSTRUCTIONS = 2000


def register(app, ctx):
    _assistant_guard = ctx._assistant_guard
    _assistant_canvas_guard = ctx._assistant_canvas_guard
    conn = ctx.conn
    data_dir = ctx.data_dir

    def failed(err):
        return error_response(AppError(err.status, err.message, reason=err.reason))

    async def body(request):
        raw = await request.body()
        if len(raw) > _MAX_BODY:
            raise assistant_memory.MemoryError("invalid_request", "请求体超过限制", status=400)
        try:
            value = json.loads(raw or b"{}")
        except ValueError:
            raise assistant_memory.MemoryError("invalid_request", "请求体不是合法 JSON", status=400)
        if not isinstance(value, dict):
            raise assistant_memory.MemoryError("invalid_request", "请求体不是合法 JSON", status=400)
        return value

    def guarded(user_id, canvas_id):
        return _assistant_canvas_guard(user_id, canvas_id)

    @app.get("/api/assistant/memory")
    async def assistant_memory_status(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        canvas_id = (request.query_params.get("canvasId") or "").strip()
        bad = guarded(user_id, canvas_id)
        if bad is not None:
            return bad
        try:
            return ok(assistant_memory.status(
                conn, user_id, canvas_id,
                (request.query_params.get("sessionId") or "").strip(),
                (request.query_params.get("agentId") or "").strip(),
                data_dir=data_dir))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.post("/api/assistant/memory/clear")
    async def assistant_memory_clear(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
        except assistant_memory.MemoryError as err:
            return failed(err)
        canvas_id = (payload.get("canvasId") or "").strip()
        bad = guarded(user_id, canvas_id)
        if bad is not None:
            return bad
        try:
            return ok(assistant_memory.clear(
                conn, user_id, canvas_id, (payload.get("sessionId") or "").strip(),
                (payload.get("agentId") or "").strip()))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.post("/api/assistant/memory/compress")
    async def assistant_memory_compress(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
        except assistant_memory.MemoryError as err:
            return failed(err)
        canvas_id = (payload.get("canvasId") or "").strip()
        bad = guarded(user_id, canvas_id)
        if bad is not None:
            return bad
        instructions = str(payload.get("instructions") or "")[:_MAX_INSTRUCTIONS]
        try:
            return ok(await assistant_memory.compress(
                conn, data_dir, user_id, canvas_id, (payload.get("sessionId") or "").strip(),
                (payload.get("agentId") or "").strip(), instructions))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.get("/api/assistant/memory/long-term")
    async def assistant_memory_long_term(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        agent_id = (request.query_params.get("agentId") or "").strip()
        try:
            assistant_memory._require_agent(conn, user_id, agent_id)
            return ok(assistant_memory.long_term_status(data_dir, user_id, agent_id or "director"))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.get("/api/assistant/memory/long-term/file")
    async def assistant_memory_long_term_file(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        agent_id = (request.query_params.get("agentId") or "").strip()
        try:
            assistant_memory._require_agent(conn, user_id, agent_id)
            return ok(assistant_memory.long_term_file(
                data_dir, user_id, agent_id or "director",
                request.query_params.get("path") or ""))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.post("/api/assistant/memory/long-term/clear")
    async def assistant_memory_long_term_clear(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
        except assistant_memory.MemoryError as err:
            return failed(err)
        agent_id = (payload.get("agentId") or "").strip()
        try:
            assistant_memory._require_agent(conn, user_id, agent_id)
            return ok(assistant_memory.long_term_clear(data_dir, user_id, agent_id or "director"))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.post("/api/assistant/memory/long-term/reveal")
    async def assistant_memory_long_term_reveal(request: Request):
        """返回校验后的记忆路径（根目录/子目录/选中文件），供桌面桥在文件管理器中打开。"""
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
        except assistant_memory.MemoryError as err:
            return failed(err)
        agent_id = (payload.get("agentId") or "").strip()
        try:
            assistant_memory._require_agent(conn, user_id, agent_id)
            return ok(assistant_memory.long_term_reveal(
                data_dir, user_id, agent_id or "director", str(payload.get("path") or "")))
        except assistant_memory.MemoryError as err:
            return failed(err)

    @app.get("/api/assistant/workspace")
    async def assistant_workspace_get(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        from ...domains.assistant_engine import assistant_workspace
        return ok(assistant_workspace.list_workspace_roots(conn, data_dir, user_id))

    @app.get("/api/assistant/workspace/files")
    async def assistant_workspace_files(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        from ...domains.assistant_engine import assistant_workspace
        return ok(assistant_workspace.list_workspace_files(data_dir, user_id, conn))

    @app.put("/api/assistant/workspace")
    async def assistant_workspace_put(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
        except assistant_memory.MemoryError as err:
            return failed(err)
        from ...domains.assistant_engine import assistant_workspace
        try:
            return ok(assistant_workspace.set_workspace_roots(
                conn, data_dir, user_id, payload.get("roots") or []))
        except assistant_workspace.WorkspaceError as err:
            return error_response(AppError(400, str(err)))
