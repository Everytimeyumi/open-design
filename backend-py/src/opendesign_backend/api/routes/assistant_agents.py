"""可配置助手管理路由（/api/assistant/agents）。

与内置助手的对话路由分开：这里只读写助手注册表，不触碰会话与画布。全部路由走
desktop 身份，错误 reason 直接复用注册表的机器码，前端按 code 分支。
"""
import json

from ...domains.assistant_engine import agent_registry, design_profiles
from ...domains.projects import _tx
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
        if "designTeam" in request.query_params:
            from ...domains.assistant_engine import assistant_sessions, design_runs
            canvas = request.query_params.get("canvasId", "")
            session = request.query_params.get("sessionId", "")
            team = request.query_params["designTeam"]
            if not assistant_sessions.owned(conn, user_id, canvas, session):
                return error_response(AppError(404, "会话不存在", reason="session_not_found"))
            from ...domains.assistant.settings import long_term_memory_enabled
            from ...domains.assistant_engine.design_memory import current
            cards = design_profiles.resolve(conn, user_id)
            profile = design_profiles.runtime_agent(cards, team)
            memory = bool(profile and profile.enabled and profile.use_project_memory and long_term_memory_enabled(conn))
            scope = (user_id, canvas, session, team)
            run = design_runs.latest(conn, scope)
            return ok({"run": design_runs.summary(run), "deliveryTurns": design_runs.delivery_turns(conn, scope, run),
                       "memoryEnabled": memory, "projectRule": current(conn, user_id, canvas) if memory else None})
        agents = agent_registry.list_agents(conn, user_id)
        if request.query_params.get("schemaVersion") == "1" and design_profiles.entry_enabled():
            cards = design_profiles.resolve(conn, user_id)
            names = [a.name for a in agents] + [c["name"] for c in cards.values()]
            items = []
            for key in cards:
                if not design_profiles.entry_enabled(cards[key]["kind"] == "team"):
                    continue
                agent = design_profiles.runtime_agent(cards, key)
                if agent and not any(a.agent_id == key for a in agents):
                    item = agent.public()
                    card = cards[key]
                    item["designInfo"] = {"example": card["example"], "category": card.get("category"),
                                          "boundary": design_profiles.role_boundary(card),
                                          "memberMode": card.get("mode"), "lead": card.get("lead"),
                                          "unavailable": [cards[k]["name"] for k in card["unavailable"]]}
                    if card["kind"] == "team":
                        from ...domains.assistant_engine.design_runs import preview_plan
                        plan = preview_plan(cards, key)
                        item["designInfo"]["plan"] = plan
                        first_owner = plan["stages"][0]["ownerId"]
                        item["designInfo"]["firstModel"] = (agent.model_key if first_owner == card["lead"] else
                                                            cards[first_owner].get("modelKey") or agent.model_key)
                    if names.count(agent.name) > 1:
                        item["name"] += f"（{key}）"
                    items.append(item)
            return ok({"agents": items + [agent.public() for agent in agents]})
        return ok({"agents": [agent.public() for agent in agents]})

    @app.get("/api/assistant/agents/options")
    async def assistant_agents_options(request: Request):
        _user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        if "profileRevision" in request.query_params:
            number = request.query_params["profileRevision"]
            revision = int(number) if number.isascii() and number.isdecimal() and len(number) <= 19 else 0
            saved = design_profiles.saved_revision(conn, _user_id, request.query_params.get("profileId"), revision)
            if saved is None:
                return error_response(AppError(404, "模板修订不存在", reason="unknown_revision"))
            return ok(saved)
        options = agent_registry.tool_options(data_dir)
        if not design_profiles.entry_enabled():
            return ok({**options, "designProfiles": []})
        cards = design_profiles.resolve(conn, _user_id)
        registered = {tool["id"] for tool in options["tools"]}
        defaults = design_profiles.bases(conn, _user_id)
        from ...domains.ops.factory import build_ops_registry
        from ...domains.assistant_engine.design_scope import preview_modes
        from ...domains.skills import BUILTIN_SKILL_SEED
        skill_names = {s["skill_id"]: s["skill_name"] for s in BUILTIN_SKILL_SEED}
        registry = build_ops_registry(data_dir)
        for key, card in cards.items():
            card["skillLabels"] = {k: skill_names.get(k, k) for k in card.get("skills", []) + card.get("optional", [])}
            card["modePreview"] = preview_modes(cards, key, registry)
            if card["kind"] == "team":
                from ...domains.assistant_engine.design_runs import _graph
                card["stagePreview"] = _graph(card)
                base_graph = _graph({**card, "stageEdits": {}})
                for stage_id, stage in card["stagePreview"].items():
                    stage["baseTask"] = base_graph[stage_id]["task"]
            effective = design_profiles.runtime_agent(cards, key)
            card["effectiveOps"] = sorted(set(effective.tool_ids) & registered)
            card["effectivePrompt"] = effective.persona
            card["defaults"] = {field: defaults[key].get(field) for field in card["changes"]}
            card["candidateOps"] = sorted(set(design_profiles.runtime_agent(defaults, key).tool_ids) & registered)
        options["designProfiles"] = [c for c in cards.values() if design_profiles.entry_enabled(c["kind"] == "team")]
        return ok(options)

    @app.post("/api/assistant/agents")
    async def assistant_agents_create(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
            if "schemaVersion" in payload:
                version = payload.pop("schemaVersion")
                if type(version) is not int or version != 1:
                    raise agent_registry.AgentError("invalid_agent", "不支持的设计模板版本")
                try:
                    with _tx(conn):
                        profile_id = design_profiles.create(conn, user_id, payload)
                except ValueError as err:
                    if "conflict" in str(err):
                        return error_response(AppError(409, "配置已变化，请刷新后重试", reason="profile_conflict"))
                    raise agent_registry.AgentError("invalid_agent", "请检查名称、来源和成员配置") from err
                return ok({"profileId": profile_id})
            agent = agent_registry.create_agent(conn, user_id, payload, data_dir)
            return ok({"agent": agent.public()})
        except agent_registry.AgentError as err:
            return failed(err)

    @app.put("/api/assistant/agents/{agent_id}")
    async def assistant_agents_update(agent_id: str, request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            payload = await body(request)
            if agent_id.startswith("od_") and "schemaVersion" in payload:
                if not design_profiles.entry_enabled(agent_id.startswith("od_team_")):
                    raise agent_registry.AgentError("agent_disabled", "设计入口已关闭")
                if (type(payload["schemaVersion"]) is not int or payload["schemaVersion"] != 1
                        or set(payload) - {"schemaVersion", "revision", "changes", "reset"}
                        or type(payload.get("reset", False)) is not bool
                        or ("changes" in payload) == payload.get("reset", False)):
                    raise agent_registry.AgentError("invalid_agent", "模板更新格式错误")
                fields = payload.get("changes", {})
                if isinstance(fields, dict) and "modelKey" in fields:
                    fields["modelKey"] = agent_registry._clean_model_key(data_dir, fields["modelKey"])
                try:
                    with _tx(conn):
                        revision = design_profiles.save_override(
                            conn, user_id, agent_id, payload.get("revision"),
                            payload.get("changes", {}), reset=payload.get("reset", False))
                except ValueError as err:
                    if "conflict" in str(err):
                        return error_response(AppError(409, "配置已变化，请刷新后重试", reason="profile_conflict"))
                    raise agent_registry.AgentError("invalid_agent", "模板字段无效") from err
                return ok({"revision": revision})
            agent = agent_registry.update_agent(conn, user_id, agent_id, payload, data_dir)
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
