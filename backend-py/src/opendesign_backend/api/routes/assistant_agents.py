"""可配置助手管理路由（/api/assistant/agents）。

与内置助手的对话路由分开：这里只读写助手注册表，不触碰会话与画布。全部路由走
desktop 身份，错误 reason 直接复用注册表的机器码，前端按 code 分支。
"""
import json

from ...domains.assistant_engine import agent_registry
from ...kernel.errors import AppError, error_response
from ..serialization import ok
from fastapi import Request

_MAX_BODY = 64 << 10


def register(app, ctx):
    _assistant_guard = ctx._assistant_guard
    conn = ctx.conn
    data_dir = ctx.data_dir

    def failed(err):
        return error_response(AppError(err.status, err.message, reason=err.code))

    async def body(request):
        raw = await request.body()
        if len(raw) > _MAX_BODY:
            raise agent_registry.AgentError("invalid_agent", "请求体超过限制")
        try:
            value = json.loads(raw or b"{}")
        except ValueError:
            raise agent_registry.AgentError("invalid_agent", "请求体不是合法 JSON")
        if not isinstance(value, dict):
            raise agent_registry.AgentError("invalid_agent", "请求体不是合法 JSON")
        return value

    @app.get("/api/assistant/agents")
    async def assistant_agents_list(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        agents = agent_registry.list_agents(conn, user_id)
        return ok({"agents": [agent.public() for agent in agents]})

    @app.get("/api/assistant/agents/options")
    async def assistant_agents_options(request: Request):
        _user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        return ok(agent_registry.tool_options(data_dir))

    @app.post("/api/assistant/agents")
    async def assistant_agents_create(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            agent = agent_registry.create_agent(conn, user_id, await body(request), data_dir)
            return ok({"agent": agent.public()})
        except agent_registry.AgentError as err:
            return failed(err)

    @app.put("/api/assistant/agents/{agent_id}")
    async def assistant_agents_update(agent_id: str, request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            agent = agent_registry.update_agent(conn, user_id, agent_id, await body(request), data_dir)
            return ok({"agent": agent.public()})
        except agent_registry.AgentError as err:
            return failed(err)

    @app.delete("/api/assistant/agents/{agent_id}")
    async def assistant_agents_delete(agent_id: str, request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            agent_registry.delete_agent(conn, user_id, agent_id)
            return ok({"deleted": True, "agentId": agent_id})
        except agent_registry.AgentError as err:
            return failed(err)
