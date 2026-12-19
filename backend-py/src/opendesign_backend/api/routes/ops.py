"""app.py 拆分（架构清理 S4）：ops 域路由，逐字移动自 create_app 闭包。"""
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...domains.assistant_engine import assistant_ui_session
from ...domains.canvas.ops_read import CanvasDomain
from ...domains.generation import order_store as generation_order_store
from ...domains.generation import submit as generation_submit
from ...domains.operations import OperationError
from ...domains.operations.identity import Request as OpsRequest
from ...domains.ops import external_undo as ops_external_undo
from ...domains.ops import factory as ops_factory
from ...domains.ops import misc as ops_misc
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ...runtime import credentials
from ..serialization import fail
from ..serialization import ok
from ..serialization import ops_fail
from fastapi import Request
from fastapi.responses import ORJSONResponse
import json


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    _ops_auth = ctx._ops_auth
    assistant_clients = ctx.assistant_clients
    conn = ctx.conn
    data_dir = ctx.data_dir
    uploads = ctx.uploads


    @app.post("/api/ops/clients")
    async def ops_clients_register(request: Request):
        """登记外部客户端：本机 + owner 凭据才登记；token 只回一次。"""
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool((request.scope.get("state") or {}).get("desktop_authenticated"))):
            return error_response(AppError(403, "客户端登记只接受本机请求"))
        try:
            resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        if not credentials.owner_token_matches(
                data_dir, (request.headers.get("x-opendesign-owner") or "").strip()):
            return error_response(AppError(403, "该操作需要 owner 凭据"))
        try:
            body = await request.json()
        except ValueError:
            return error_response(AppError(400, "请求体无效"))
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体无效"))
        try:
            reg, token = assistant_clients.register(
                body.get("kind") or "", body.get("label") or "",
                body.get("mode") or "", body.get("approvalMode") or "")
        except credentials.ClientRegisterError as e:
            return ops_fail(400, e.message, e.reason)
        return ok({"client": {"id": reg["id"], "label": reg["label"], "kind": reg["kind"],
                              "mode": reg["mode"], "approvalMode": reg["approvalMode"]},
                   "token": token})

    @app.get("/api/ops/clients")
    async def ops_clients_list(request: Request):
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool((request.scope.get("state") or {}).get("desktop_authenticated"))):
            return error_response(AppError(403, "客户端登记只接受本机请求"))
        if not credentials.owner_token_matches(
                data_dir, (request.headers.get("x-opendesign-owner") or "").strip()):
            return error_response(AppError(403, "该操作需要 owner 凭据"))
        return ok({"clients": assistant_clients.list_live()})

    @app.get("/api/ops")
    async def ops_catalog(request: Request):
        user_id, caller, client_label, _turn_id, bad = _ops_auth(request)
        if bad is not None:
            return bad
        registry = ops_factory.build_ops_registry(data_dir)
        resolved = caller.resolved()
        return ok({"ops": registry.list(caller), "readOnly": caller.read_only,
                   "client": client_label, "caller": resolved.kind,
                   "approvalMode": resolved.effective_approval_mode()})

    @app.get("/api/ops/orders")
    async def ops_orders_list(request: Request):
        user_id, _caller, _client_label, _turn_id, bad = _ops_auth(request)
        if bad is not None:
            return bad
        from ...domains.generation import order_store
        return ok({"orders": generation_order_store.list_generation_orders(
            conn, user_id, request.query_params.get("canvasId", ""))})

    @app.post("/api/ops/orders/{proposal_id}/approve")
    async def ops_order_approve(proposal_id: str, request: Request):
        # 批准生成单：本机门 → Agent 凭据拒批 → owner-cli/ui → 执行批准。
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool((request.scope.get("state") or {}).get("desktop_authenticated"))):
            return error_response(AppError(403, "操作层只接受本机请求"))
        if (request.headers.get("x-opendesign-client") or "").strip() or credentials.host_token_matches(
                data_dir, request.headers.get("x-opendesign-agent-token") or ""):
            return ops_fail(403, "Agent 自身的凭据不能批准生成单，请使用工作区 owner 凭据或在 OpenDesign 界面确认",
                            "agent_token_cannot_approve")
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        if credentials.owner_token_matches(data_dir, (request.headers.get("x-opendesign-owner") or "").strip()):
            approved_by = "owner-cli"
        elif (request.scope.get("state") or {}).get("desktop_authenticated"):
            approved_by = "ui"
        else:
            return ops_fail(403, "批准生成单需要工作区 owner 凭据或受信任的桌面界面", "owner_required")
        from ...domains.generation import submit
        try:
            return ok(generation_submit.approve_order(conn, user_id, proposal_id, approved_by, data_dir))
        except OperationError as e:
            return ops_fail(e.http_status(), e.message, e.reason, e.details)

    @app.get("/api/ops/external-writes")
    async def ops_external_writes_list(request: Request):
        user_id, _caller, _client_label, _turn_id, bad = _ops_auth(request)
        if bad is not None:
            return bad
        from ...domains.ops import misc
        return ok({"writes": ops_misc.list_external_canvas_writes(
            conn, user_id, request.query_params.get("canvasId", ""))})

    @app.post("/api/ops/external-writes/{op_id}/undo")
    async def ops_external_write_undo(op_id: str, request: Request):
        user_id, caller, _client_label, _turn_id, bad = _ops_auth(request)
        if bad is not None:
            return bad
        if caller.read_only or caller.kind == "assistant":
            return ops_fail(403, "撤销外部写入需要工作区读写权限或桌面界面", "permission_denied")
        canvas_id = ""
        try:
            body = await request.body()
            if body.strip():
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    canvas_id = parsed.get("canvasId") or ""
        except ValueError:
            canvas_id = ""
        if not canvas_id:
            canvas_id = request.query_params.get("canvasId", "")
        restrict = caller.client_id if caller.kind == "external" else ""
        from ...domains.ops import external_undo
        try:
            result = ops_external_undo.undo_external_canvas_write(conn, user_id, canvas_id, op_id, restrict)
        except OperationError as e:
            # undo 的错误响应恒带 details 键（值可为 null），区别于 ops_fail 的空值省略。
            return ORJSONResponse({"code": e.http_status(), "reason": e.reason,
                                   "msg": e.message, "details": e.details or None}, status_code=e.http_status())
        return ok(result)

    @app.post("/api/ops/{op}")
    async def ops_execute(op: str, request: Request):
        """操作层执行：本机门 → 用户 → 请求体 → 解析调用者身份 →
        回合归属（仅宿主可出示 turn 头）→ 执行。执行错误信封恒带 details 键。"""
        user_id, caller, _client_label, turn_id, bad = _ops_auth(request)
        if bad is not None:
            return bad
        try:
            body = _capped_body(await request.body(), 68 << 20)
            try:
                req = json.loads(body) if body.strip() else {}
            except ValueError:
                return error_response(AppError(400, "请求体不是合法 JSON"))
            if not isinstance(req, dict):
                return error_response(AppError(400, "请求体不是合法 JSON"))
            op_id = (req.get("opId") or "").strip()
            params = req.get("params") or {}
            if not isinstance(params, dict):
                return ORJSONResponse({"code": 400, "reason": "invalid_params",
                                       "msg": "params 必须是 JSON 对象", "details": None},
                                      status_code=400)
            registry = ops_factory.build_ops_registry(data_dir)
            descriptor, found = registry.descriptor(op)
            if found and not descriptor.get("readOnly"):
                uploads.check_canvas_write_rate(user_id)
            ops_req = OpsRequest(user_id=user_id, op=op, op_id=op_id,
                                 params=json.dumps(params).encode(), caller=caller, turn_id=turn_id)
            result = registry.execute(ops_req, conn, lambda c: CanvasDomain(c))
            return ok(result.to_dict())
        except OperationError as e:
            return ORJSONResponse({"code": e.http_status(), "reason": e.reason,
                                   "msg": e.message, "details": e.details or None},
                                  status_code=e.http_status())
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
