"""app.py 拆分（架构清理 S4）：assistant 域路由，逐字移动自 create_app 闭包。"""
import re


_ASSISTANT_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_:-]{1,128}$")

from ...domains import resources as resources_domain
from ...domains.assistant import continuation_worker as assistant_continuation_worker
from ...domains.assistant import continuations as assistant_continuations
from ...domains.assistant import provider as assistant_provider_domain
from ...domains.assistant import settings as assistant_settings
from ...domains.assistant import turns as assistant_turns
from ...domains.assistant_engine import assistant_chat as assistant_chat_domain
from ...domains.assistant_engine import assistant_sessions as assistant_sessions_domain
from ...domains.assistant_engine import assistant_ui_session
from ...domains.generation import order_store as generation_order_store
from ...domains.generation import submit as generation_submit
from ...domains.operations import OperationError
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ...runtime import credentials
from ..serialization import ok
from ..serialization import ops_fail
from fastapi import Request
from fastapi.responses import StreamingResponse
import json
import re


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _assistant_canvas_guard = ctx._assistant_canvas_guard
    _assistant_guard = ctx._assistant_guard
    _assistant_host_json_rejected = ctx._assistant_host_json_rejected
    conn = ctx.conn
    data_dir = ctx.data_dir
    ui_sessions = ctx.ui_sessions


    @app.get("/api/assistant/generation-orders")
    async def assistant_generation_orders(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        canvas_id = (request.query_params.get("canvasId") or "").strip()
        if canvas_id:
            bad = _assistant_canvas_guard(user_id, canvas_id)
            if bad is not None:
                return bad
        from ...domains.generation import order_store
        return ok({"orders": generation_order_store.list_generation_orders(conn, user_id, canvas_id)})

    @app.get("/api/assistant/continuations")
    async def assistant_continuations_list(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        from ...domains.assistant import continuations
        return ok(assistant_continuations.list_continuations(
            conn, user_id, request.query_params.get("canvasId", ""), request.query_params.get("sessionId", "")))

    @app.post("/api/assistant/continuations")
    async def assistant_continuations_arm(request: Request):
        # POST /assistant/continuations：登记续跑，成功返回 continuation 视图。
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        from ...domains.assistant import continuations
        try:
            return ok(assistant_continuations.arm_continuation(conn, user_id, body))
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.post("/api/assistant/continuations/{cont_id}/manifest")
    async def assistant_continuations_manifest(cont_id: str, request: Request):
        # POST /assistant/continuations/{id}/manifest：为指定续跑登记 manifest。
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        from ...domains.assistant import continuations
        try:
            assistant_continuations.register_manifest(conn, user_id, cont_id, body)
            return ok({"accepted": True})
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.post("/api/assistant/continuations/cancel")
    async def assistant_continuations_cancel(request: Request):
        # POST /assistant/continuations/cancel：取消该画布+会话下全部续跑（含非 pending）。
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        session_id = (body.get("sessionId") or "").strip()
        if not canvas_id or not session_id:
            return error_response(AppError(400, "canvasId 与 sessionId 必填"))
        from ...domains.assistant import continuations
        try:
            assistant_continuations.cancel_continuations(conn, user_id, canvas_id, session_id, False)
            return ok({"cancelled": True})
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.post("/api/assistant/runtime/continuations/{cont_id}/verify")
    async def assistant_continuations_verify(cont_id: str, request: Request):
        # POST /assistant/runtime/continuations/{id}/verify：本机 + 宿主令牌，通过后核验续跑。
        state = request.scope.get("state") or {}
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool(state.get("desktop_authenticated"))) \
                or not credentials.host_token_matches(data_dir, request.headers.get("x-opendesign-agent-token", "").strip()):
            return ops_fail(403, "需要内置助手宿主身份", "forbidden")
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        from ...domains.assistant import continuations
        try:
            assistant_continuations.verify_continuation(conn, user_id, cont_id,
                                                        (body.get("turnId") or "").strip(),
                                                        (body.get("sessionId") or "").strip())
            return ok({"allowed": True})
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.get("/api/assistant/settings")
    async def assistant_settings_get(request: Request):
        _user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        return ok({"skillScriptAutoRun": assistant_settings.skill_script_auto_run_enabled(conn),
                   "confirmWrites": assistant_settings.confirm_writes_enabled(conn),
                   "longTermMemory": assistant_settings.long_term_memory_enabled(conn)})

    @app.patch("/api/assistant/settings")
    async def assistant_settings_patch(request: Request):
        _user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error_response(AppError(400, "请填写有效的助手设置"))
        # 三个开关各自可选：只传哪个改哪个，未传项保持原值（前端可局部保存）。
        for key in ("skillScriptAutoRun", "confirmWrites", "longTermMemory"):
            if key in body and not isinstance(body.get(key), bool):
                return error_response(AppError(400, "请填写有效的助手设置"))
        if not any(key in body for key in ("skillScriptAutoRun", "confirmWrites", "longTermMemory")):
            return error_response(AppError(400, "请填写有效的助手设置"))
        if "skillScriptAutoRun" in body:
            assistant_settings.set_skill_script_auto_run(conn, body["skillScriptAutoRun"])
        if "confirmWrites" in body:
            assistant_settings.set_confirm_writes(conn, body["confirmWrites"])
        if "longTermMemory" in body:
            assistant_settings.set_long_term_memory(conn, body["longTermMemory"])
        return ok({"skillScriptAutoRun": assistant_settings.skill_script_auto_run_enabled(conn),
                   "confirmWrites": assistant_settings.confirm_writes_enabled(conn),
                   "longTermMemory": assistant_settings.long_term_memory_enabled(conn)})

    @app.get("/api/assistant/status")
    async def assistant_status():
        return ok(assistant_provider_domain.assistant_status(data_dir))

    @app.post("/api/assistant/ui-session")
    async def assistant_ui_session_issue(request: Request):
        """签发内置 UI 会话凭据：本机同源，且 owner 凭据/显式引导/桌面信任三者之一才签发。"""
        import os
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "外部客户端不能签发界面会话"))
        state = request.scope.get("state") or {}
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool(state.get("desktop_authenticated"))):
            return error_response(AppError(403, "只接受本机同源请求"))
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        owner_ok = credentials.owner_token_matches(
            data_dir, (request.headers.get("x-opendesign-owner") or "").strip())
        dev_bootstrap = os.environ.get("OPENDESIGN_UI_BOOTSTRAP", "").strip() == "1"
        desktop_shell = bool(state.get("desktop_authenticated"))
        if not owner_ok and not dev_bootstrap and not desktop_shell:
            return error_response(AppError(403, "签发内置 UI 会话需要 owner 凭据或显式本地引导"))
        session = ui_sessions.issue(user_id)
        return ok({"token": session["token"], "expiresAt": session["expiresAt"],
                   "scope": "workspace:read-write",
                   "bootstrap": {"ownerToken": owner_ok, "devBootstrap": dev_bootstrap,
                                 "desktopShell": desktop_shell}})

    @app.post("/api/assistant/chat")
    async def assistant_chat(request: Request):
        return await stream_chat(ctx, request)

    @app.post("/api/assistant/confirm")
    async def assistant_confirm(request: Request):
        """写工具权限确认续跑：把用户的允许/拒绝回灌给停泊的回复（NDJSON 流）。"""
        from ...domains.assistant_engine import agent_registry

        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        session_id = (body.get("sessionId") or "").strip()
        if not _ASSISTANT_SESSION_ID_RE.match(session_id):
            return error_response(AppError(400, "sessionId 无效"))
        decisions = body.get("decisions")
        if not isinstance(decisions, list) or not decisions or not all(
                isinstance(item, dict) and isinstance(item.get("id"), str)
                and isinstance(item.get("confirmed"), bool) for item in decisions):
            return error_response(AppError(400, "decisions 无效"))
        agent_id = (body.get("agentId") or "").strip()
        reply_id = str(body.get("replyId") or "").strip()[:160]
        try:
            agent_registry.require_agent(conn, user_id, agent_id or agent_registry.BUILTIN_DIRECTOR_ID)
        except agent_registry.AgentError as e:
            return error_response(AppError(e.status, e.message, reason=e.code))
        from ...domains.assistant_engine import assistant_admission as admission
        turn_id = admission.new_turn_id()

        async def gen():
            async for line in assistant_chat_domain.run_confirm(
                    conn, data_dir, user_id, canvas_id, turn_id, session_id, decisions,
                    request_id=str(body.get("requestId") or ""), agent_id=agent_id,
                    reply_id=reply_id):
                yield line

        return StreamingResponse(gen(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/assistant/answer")
    async def assistant_answer(request: Request):
        """AskUser 问询回答续跑：把用户答案回填给停泊的回复（NDJSON 流）。"""
        from ...domains.assistant_engine import agent_registry

        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        session_id = (body.get("sessionId") or "").strip()
        if not _ASSISTANT_SESSION_ID_RE.match(session_id):
            return error_response(AppError(400, "sessionId 无效"))
        cancel = body.get("cancel") is True
        answers = body.get("answers")
        if cancel:
            answers = answers if isinstance(answers, list) else []
        elif not isinstance(answers, list) or not all(isinstance(item, dict) for item in answers):
            return error_response(AppError(400, "answers 无效"))
        agent_id = (body.get("agentId") or "").strip()
        reply_id = str(body.get("replyId") or "").strip()[:160]
        try:
            agent_registry.require_agent(conn, user_id, agent_id or agent_registry.BUILTIN_DIRECTOR_ID)
        except agent_registry.AgentError as e:
            return error_response(AppError(e.status, e.message, reason=e.code))
        from ...domains.assistant_engine import assistant_admission as admission
        turn_id = admission.new_turn_id()

        async def gen():
            async for line in assistant_chat_domain.run_answer(
                    conn, data_dir, user_id, canvas_id, turn_id, session_id, answers,
                    request_id=str(body.get("requestId") or ""), agent_id=agent_id,
                    reply_id=reply_id, cancel=cancel):
                yield line

        return StreamingResponse(gen(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/assistant/explain")
    async def assistant_explain(request: Request):
        """解释待确认操作（只生成中文解释，不执行任何工具）。"""
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        raw_calls = body.get("toolCalls")
        if not isinstance(raw_calls, list) or not raw_calls or len(raw_calls) > 16 or not all(
                isinstance(item, dict) and isinstance(item.get("name"), str)
                and (item.get("input") is None or isinstance(item.get("input"), str))
                for item in raw_calls):
            return error_response(AppError(400, "toolCalls 无效"))
        agent_id = (body.get("agentId") or "").strip()
        from ...domains.assistant_engine import turn_budget
        try:
            return ok(await assistant_chat_domain.explain_confirmation(
                conn, data_dir, user_id, agent_id, canvas_id,
                [{"name": item["name"], "input": item.get("input") or ""} for item in raw_calls]))
        except turn_budget.BudgetError as err:
            return ops_fail(429, err.message, "budget_exceeded")
        except ValueError as err:
            return error_response(AppError(409, str(err)))

    @app.get("/api/assistant/sessions")
    async def assistant_sessions_list(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        canvas_id = (request.query_params.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        return ok(assistant_sessions_domain.view(conn, user_id, canvas_id))

    @app.post("/api/assistant/sessions")
    async def assistant_sessions_create(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "invalid_request"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant_engine.assistant_sessions import SessionError
        try:
            current = assistant_sessions_domain.current_session_id(conn, user_id, canvas_id)
            if current:
                assistant_sessions_domain._reject_busy(current)
            # createSession(canvasId) 不接受 title：标题取首轮 userText，客户端传值一律忽略。
            sid = assistant_sessions_domain.create(conn, user_id, canvas_id)
        except SessionError as e:
            return _assistant_host_json_rejected(e)
        return ok({"sessionId": sid})

    @app.post("/api/assistant/sessions/activate")
    async def assistant_sessions_activate(request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "invalid_request"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant_engine.assistant_sessions import SessionError
        try:
            sid = assistant_sessions_domain.activate(conn, user_id, canvas_id,
                                                     (body.get("sessionId") or "").strip())
        except SessionError as e:
            return _assistant_host_json_rejected(e)
        return ok({"sessionId": sid})

    @app.delete("/api/assistant/sessions/{session_id}")
    async def assistant_sessions_delete(session_id: str, request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        canvas_id = (request.query_params.get("canvasId") or "").strip()
        if not canvas_id:
            try:
                body = await request.json()
            except ValueError:
                body = {}
            if isinstance(body, dict):
                canvas_id = (body.get("canvasId") or "").strip()
        if not _ASSISTANT_SESSION_ID_RE.match(session_id or ""):
            return error_response(AppError(400, "sessionId 无效"))
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant_engine.assistant_sessions import SessionError
        try:
            return ok(assistant_sessions_domain.remove(conn, user_id, canvas_id, session_id))
        except SessionError as e:
            return _assistant_host_json_rejected(e)

    @app.get("/api/assistant/history")
    async def assistant_history(request: Request):
        user_id, bad = _assistant_guard(request, False)
        if bad is not None:
            return bad
        canvas_id = (request.query_params.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant_engine.assistant_sessions import SessionError
        try:
            return ok(assistant_sessions_domain.history(
                conn, user_id, canvas_id, (request.query_params.get("sessionId") or "").strip(),
                data_dir=data_dir))
        except SessionError as e:
            return _assistant_host_json_rejected(e)


    @app.post("/api/assistant/turns/{turn_id}/proposals/{proposal_id}/run")
    async def assistant_proposal_run(turn_id: str, proposal_id: str, request: Request):
        # 先过生成建议可运行性前置门，通过则返回 {runnable:true}。
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        if not re.match(r"^[A-Za-z0-9_-]{1,80}$", proposal_id or ""):
            return error_response(AppError(400, "生成建议标识无效"))
        from ...domains.assistant import continuations
        try:
            assistant_continuations.check_proposal_runnable(conn, user_id, turn_id, canvas_id)
        except Exception as e:
            reason = getattr(e, "reason", "")
            status = 404 if reason == "turn_not_found" else 409
            return ops_fail(status, getattr(e, "message", "内置创作助手宿主拒绝了该请求"), reason)
        return ok({"runnable": True})

    @app.post("/api/assistant/turns/{turn_id}/proposals/{proposal_id}/production")
    async def assistant_confirm_production(turn_id: str, proposal_id: str, request: Request):
        # Agent 自身凭据不能批准花钱的生成单，
        # 必须由工作区 owner 或界面确认，否则模型可以自批自扣。
        if (request.headers.get("x-opendesign-client") or "").strip() or credentials.host_token_matches(
                data_dir, request.headers.get("x-opendesign-agent-token") or ""):
            return ops_fail(403, "Agent 自身的凭据不能批准生成单，请使用工作区 owner 凭据或在 OpenDesign 界面确认",
                            "agent_token_cannot_approve")
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        raw_canvas_id = body.get("canvasId", "")
        raw_session_id = body.get("sessionId", "")
        raw_kind = body.get("kind", "")
        continue_plan = body.get("continuePlan", False)
        targets = body.get("targets", [])
        node_ids = body.get("nodeIds", [])
        if (not isinstance(raw_canvas_id, str) or not isinstance(raw_session_id, str)
                or not isinstance(raw_kind, str) or not isinstance(continue_plan, bool)
                or not isinstance(targets, list) or not all(isinstance(item, dict) for item in targets)
                or not isinstance(node_ids, list) or not all(isinstance(item, str) for item in node_ids)):
            return error_response(AppError(400, "生产确认字段类型无效"))
        canvas_id = raw_canvas_id.strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        if not re.match(r"^[A-Za-z0-9_-]{1,80}$", proposal_id or ""):
            return error_response(AppError(400, "生成建议标识无效"))
        from ...domains.generation import submit
        # CheckProposalRunnable 前置门：轮次归属、撤销、失效。
        row = generation_submit._turn_row(conn, user_id, turn_id, canvas_id)
        if row is None:
            return ops_fail(404, "轮次不存在", "turn_not_found")
        if row["undone"]:
            return ops_fail(409, "这一轮已撤销，不会生成。", "turn_undone")
        if row["continuation_invalidated"]:
            return ops_fail(409, "暂不能自动继续，请查看本次生成或手动继续", "continuation_intent_changed")
        try:
            outcome = generation_submit.confirm_and_submit_production(
                conn, user_id, turn_id, canvas_id, proposal_id, targets,
                raw_kind.strip(), node_ids,
                raw_session_id.strip(), continue_plan, data_dir=data_dir)
            return ok(outcome)
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.post("/api/assistant/generation-orders/{proposal_id}/approve")
    async def assistant_approve_generation_order(proposal_id: str, request: Request):
        # Agent 自身凭据不能批准花钱生成单。
        if (request.headers.get("x-opendesign-client") or "").strip() or credentials.host_token_matches(
                data_dir, request.headers.get("x-opendesign-agent-token") or ""):
            return ops_fail(403, "Agent 自身的凭据不能批准生成单，请使用工作区 owner 凭据或在 OpenDesign 界面确认",
                            "agent_token_cannot_approve")
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        if not re.match(r"^[A-Za-z0-9_-]{1,80}$", proposal_id or ""):
            return error_response(AppError(400, "生成单标识无效"))
        from ...domains.generation import submit
        try:
            return ok(generation_submit.approve_order(conn, user_id, proposal_id, "ui", data_dir))
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.post("/api/assistant/turns/{turn_id}/undo")
    async def assistant_undo_turn(turn_id: str, request: Request):
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant import turns
        from ...domains.canvas.ops_read import CanvasDomain
        reader = lambda c, u, cid: json.dumps(CanvasDomain(c).user_canvas_project(u, cid)).encode()
        try:
            revision = assistant_turns.undo_turn(conn, user_id, canvas_id, turn_id, reader)
            return ok({"revision": revision})
        except assistant_turns.TurnError as e:
            status = {"turn_not_found": 404, "turn_already_undone": 409, "turn_has_no_change": 409,
                      "canvas_changed_since_turn": 409}.get(e.reason, 400)
            return ops_fail(status, e.message, e.reason)

    @app.post("/api/assistant/cancel")
    async def assistant_cancel(request: Request):
        """host /cancel：成对标识校验、画布归属、
        宿主 202 载荷经 ok() 包成 200 信封；无会话的画布级停止回 404 session_not_found。"""
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        from ...domains.assistant_engine import engine_registry
        from ...domains.assistant_engine import assistant_admission as admission
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        if "sessionId" in body or "requestId" in body:
            sid = body.get("sessionId")
            rid = body.get("requestId")
            if not (isinstance(sid, str) and isinstance(rid, str)
                    and _ASSISTANT_SESSION_ID_RE.match(sid) and admission.REQUEST_ID_PATTERN.match(rid)):
                return error_response(AppError(400, "sessionId 与 requestId 无效"))
            if assistant_sessions_domain._owned_row(conn, user_id, canvas_id, sid) is None:
                return ops_fail(404, "内置创作助手宿主拒绝了该请求", "session_not_found")
            turn_id = engine_registry.find_turn(request_id=rid, session_id=sid)
            if turn_id is None:
                from ...domains.assistant import continuation_worker
                engine_registry.remember_stop(canvas_id, sid, rid)
                interrupted = await assistant_continuation_worker.interrupt_parked(
                    conn, data_dir, user_id, canvas_id, sid, rid)
                if interrupted:
                    return ok({"accepted": True, "state": "stopped"})
                # 停止意图：已收尾的轮次直接确认 finished；没见过的 requestId 先记停止意图并回 pending。
                settled = conn.execute(
                    "SELECT 1 FROM assistant_turn_records WHERE session_id = ? AND request_id = ? LIMIT 1",
                    (sid, rid)).fetchone()
                if not settled:
                    engine_registry.remember_stop(canvas_id, sid, rid)
                return ok({"accepted": True, "state": "finished" if settled else "pending"})
            task = engine_registry.task_for(turn_id)
            if task is not None and not task.done():
                task.cancel()
                return ok({"accepted": True, "state": "stopped"})
            engine = engine_registry.get(turn_id)
            if engine is None:
                return ok({"accepted": True, "state": "finished"})
            try:
                await engine.interrupt()
                return ok({"accepted": True, "state": "stopped"})
            except Exception:
                return ok({"accepted": True, "state": "pending"})
        current = assistant_sessions_domain.current_session_id(conn, user_id, canvas_id)
        if not current:
            return ops_fail(404, "内置创作助手宿主拒绝了该请求", "session_not_found")
        turn_id = engine_registry.find_turn(session_id=current)
        if turn_id is not None:
            task = engine_registry.task_for(turn_id)
            if task is not None and not task.done():
                task.cancel()
            else:
                engine = engine_registry.get(turn_id)
                if engine is not None:
                    try:
                        await engine.interrupt()
                    except Exception:
                        pass
        after = engine_registry.find_turn(session_id=current)
        return ok({"accepted": True, "busy": after is not None})

    @app.post("/api/assistant/steer")
    async def assistant_steer(request: Request):
        """host /steer：字段白名单、必填校验、
        画布归属，宿主侧非当前会话/未在跑回 409（hostJSON 固定 msg）。"""
        user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体不是合法 JSON"))
        allowed = {"canvasId", "sessionId", "message", "attachments", "references", "requestId", "skills"}
        if any(key not in allowed for key in body):
            return error_response(AppError(400, "补充消息包含不支持的信息"))
        session_id = (body.get("sessionId") or "").strip()
        message = body.get("message") or ""
        attachments = body.get("attachments") or []
        if not session_id or (not message.strip() and not attachments) or len(message.encode()) > 20000:
            return error_response(AppError(400, "sessionId 与 message 必填，补充消息不能超过 20000 字节"))
        canvas_id = (body.get("canvasId") or "").strip()
        bad = _assistant_canvas_guard(user_id, canvas_id)
        if bad is not None:
            return bad
        from ...domains.assistant_engine import engine_registry
        engine = engine_registry.get_by_session(session_id)
        if engine is None:
            return ops_fail(409, "内置创作助手宿主拒绝了该请求", "session_not_current")
        try:
            await engine.observe(message)
            return ok({"accepted": True})
        except Exception:
            return ops_fail(409, "内置创作助手宿主拒绝了该请求", "session_not_running")

    @app.get("/api/assistant/health")
    async def assistant_health():
        return ok(assistant_provider_domain.assistant_status(data_dir))

    @app.post("/api/assistant/host/restart")
    async def assistant_host_restart(request: Request):
        """没有子进程可重启，重试的实质是重新解析模型/凭据：
        解析不出来必须 503 + reason，界面才不会把「没就绪」显示成「已就绪」。"""
        _user_id, bad = _assistant_guard(request, True)
        if bad is not None:
            return bad
        provider, reason = assistant_provider_domain.resolve_assistant_provider(data_dir)
        if provider is None:
            return ops_fail(503, "助手模型或凭据还没准备好", reason)
        return ok({"restarted": True})


async def stream_chat(ctx, request, *, codex=False):
    """复用回合准入与历史流。仅已通过专用登录路由的请求能进入 Codex 分支。"""
    conn, data_dir = ctx.conn, ctx.data_dir
    from ...domains.assistant import turns
    from ...domains.assistant_engine import agent_registry
    from ...domains.assistant_engine import assistant_admission as admission

    def rejected(response):
        # 只有写快照之前的失败能证明「没有业务回合」，前端据此判定消息未发送。
        response.headers[admission.ADMISSION_HEADER] = admission.REJECTED
        return response

    user_id, bad = ctx._assistant_guard(request, True)
    if bad is not None:
        return rejected(bad)
    try:
        payload = admission.parse(await request.body())
    except admission.AdmissionError as e:
        return rejected(error_response(AppError(e.status, e.message)))
    choice = payload.get("selectedModel", "")
    if codex != (choice.startswith("codex:") and "::" not in choice):
        return rejected(error_response(AppError(400, "模型来源与接口不符")))
    if codex and (payload["attachments"] or payload["skills"] or payload["references"]
                  or not isinstance(payload["message"], str) or len(payload["message"]) > 8000
                  or len(payload["selectedNodeIds"]) > 100):
        return rejected(error_response(AppError(400, "套餐对话仅支持文字和选区类型")))
    bad = ctx._assistant_canvas_guard(user_id, payload["canvasId"])
    if bad is not None:
        return rejected(bad)
    reader = lambda c, u, cid: json.dumps(assistant_chat_domain._read_canvas(c, u, cid)).encode()
    try:
        admission.check_selected_nodes(
            payload, assistant_chat_domain._read_canvas(conn, user_id, payload["canvasId"]))
        admission.validate_attachment_media(conn, user_id, payload["canvasId"], payload["attachments"])
        payload["skills"] = admission.validate_agent_skills(conn, user_id, payload["skills"])
        try:
            agent = agent_registry.require_agent(conn, user_id, payload["agentId"])
        except agent_registry.AgentError as e:
            return rejected(error_response(AppError(400, e.message, reason=e.code)))
        if choice and (agent.team_member_ids or (agent.design_version and agent.model_key)):
            raise admission.AdmissionError(400, "团队和固定模板使用各自的模型配置")
        if choice and not codex:
            provider, reason = assistant_provider_domain.resolve_model_provider(data_dir, choice)
            if provider is None:
                return rejected(error_response(AppError(400, "所选模型不可用，请重新选择", reason=reason)))
        allowed_skills = agent_registry.skill_ids_for_turn(agent)
        if allowed_skills is not None:
            for pin in payload["skills"]:
                if pin.get("skillId") not in allowed_skills:
                    raise admission.AdmissionError(400, "所选技能不在当前助手的技能范围内")
        references = admission.normalize_references(conn, user_id, payload["references"])
        session_id = assistant_sessions_domain.resolve_for_chat(
            conn, user_id, payload["canvasId"], payload["sessionId"])
        turn_id = admission.new_turn_id()
        turn_input = admission.turn_input(payload, references)
        turn_input["permission_mode"] = agent_registry.effective_permission_mode(
            turn_input.get("permission_mode"), agent)
        assistant_turns.begin(conn, user_id, payload["canvasId"], turn_id, turn_input, reader, session_id)
    except admission.AdmissionError as e:
        return rejected(error_response(AppError(e.status, e.message)))
    except assistant_sessions_domain.SessionError as e:
        return rejected(error_response(AppError(e.status, e.message or "内置创作助手宿主拒绝了该请求",
                                                reason=e.reason)))
    except assistant_turns.TurnError as e:
        status = {"turn_id_conflict": 409, "turn_not_found": 404, "session_busy": 409}.get(e.reason, 400)
        return rejected(error_response(AppError(status, e.message, reason=e.reason)))
    chat_kwargs = {"turn_input": turn_input, "request_id": payload["requestId"],
                   "begin_turn": False, "agent_id": agent.agent_id}
    detach = request.headers.get("X-Opendesign-Observer-Mode", "") == "detach"

    async def gen():
        if detach:
            from ...domains.assistant_engine import assistant_detached
            await assistant_detached.start_detached_turn(
                conn, data_dir, user_id, payload["canvasId"], turn_id, payload["message"],
                session_id, **chat_kwargs)
            # detach：缓冲传输立即回 observer_error，
            # 后台 drainer 结算 outputs，UI 轮询 history 进度。
            yield '{"type":"observer_error","reason":"buffered_transport"}\n'
        else:
            async for line in assistant_chat_domain.run_chat(
                    conn, data_dir, user_id, payload["canvasId"], turn_id, payload["message"],
                    session_id=session_id, **chat_kwargs):
                yield line

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                      admission.ADMISSION_HEADER: admission.ADMITTED})
