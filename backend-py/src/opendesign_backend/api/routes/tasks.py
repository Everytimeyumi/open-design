"""app.py 拆分（架构清理 S4）：tasks 域路由，逐字移动自 create_app 闭包。"""
from ...domains import resources as resources_domain
from ...domains import textreplay as textreplay_domain
from ...domains import uploads as uploads_domain
from ...domains.task import admission as task_admission
from ...domains.task import lifecycle as task_lifecycle
from ...domains.task import list as task_list_domain
from ...domains.task import reads as task_reads_domain
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import fail
from ..serialization import ok
from fastapi import Request
from fastapi.responses import StreamingResponse
import json
import re


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    conn = ctx.conn
    data_dir = ctx.data_dir
    db_path = ctx.db_path
    uploads = ctx.uploads


    @app.post("/api/tasks/{task_id}/recover")
    async def task_recover_route(task_id: str):
        # currentUser-only。
        try:
            user_id = resources_domain.require_user(conn)
            return ok(await task_lifecycle.recover_task(conn, user_id, task_id, data_dir, manual=True))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/tasks/{task_id}/query-provider")
    async def task_query_provider_route(task_id: str):
        # currentUser-only。
        try:
            user_id = resources_domain.require_user(conn)
            return ok(await task_lifecycle.query_failed_video_task(conn, user_id, task_id, data_dir, manual=True))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/tasks/{task_id}/text-deltas")
    async def task_text_deltas_append(task_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            try:
                body = await request.json()
            except ValueError:
                return fail(400, "invalid request body", reason="invalid_argument")
            content = body.get("content", "") if isinstance(body, dict) else ""
            item = textreplay_domain.append(conn, user_id, task_id, content)
            return ok(textreplay_domain._marshal_delta(item))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/tasks/{task_id}/text-deltas")
    async def task_text_deltas_read(task_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            after = textreplay_domain.parse_cursor(request.query_params.get("after"), request.headers.get("last-event-id"))
            result = textreplay_domain.read(conn, user_id, task_id, after)
            return ok(textreplay_domain.marshal_result(result))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/tasks/{task_id}/text-events")
    async def task_text_events(task_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            after = textreplay_domain.parse_cursor(request.query_params.get("after"), request.headers.get("last-event-id"))
            textreplay_domain.read(conn, user_id, task_id, after)
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
        gen = textreplay_domain.stream_text_events(db_path, user_id, task_id, after)
        return StreamingResponse(gen, media_type="text/event-stream; charset=utf-8",
                                 headers={"Cache-Control": "no-cache, no-transform",
                                          "Connection": "keep-alive", "X-Accel-Buffering": "no"})


    @app.get("/api/tasks")
    async def tasks_list(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            # 解析 pageSize：缺省 50，空白/非正整数一律 400。
            raw = request.query_params.get("pageSize", "")
            page_size = 50
            if raw != "":
                try:
                    if raw.strip() != raw:
                        raise ValueError
                    page_size = int(raw)
                except ValueError:
                    return fail(400, "query parameter must be a positive integer", reason="invalid_argument")
                if page_size < 1:
                    return fail(400, "query parameter must be a positive integer", reason="invalid_argument")
            project_id = request.query_params.get("projectId", "")
            active_only = request.query_params.get("activeOnly") == "true"
            import sqlite3
            c = sqlite3.connect(str(db_path), timeout=30)
            try:
                return ok(task_list_domain.task_summaries(c, user_id, page_size, project_id, active_only))
            finally:
                c.close()
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/tasks/by-operation/{operation_id}")
    async def task_by_operation_route(operation_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(task_reads_domain.task_by_operation(
                conn, user_id, request.query_params.get("projectId", ""), operation_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/tasks/{task_id}")
    async def task_detail_route(task_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(task_reads_domain.task_detail(conn, user_id, task_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/tasks/{task_id}/text-replay-complete")
    async def task_text_replay_complete(task_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return fail(400, "请求体必须是 JSON 对象", reason="invalid_argument")
        try:
            return ok(textreplay_domain.complete(conn, user_id, task_id, body.get("text") or ""))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/tasks")
    async def tasks_create(request: Request):
        # requireTrustedDesktopWritePrincipal：server profile DesktopTrust=nil → 无操作；
        # X-Opendesign-Client 头存在但非有效 business principal → 403（desktop-token 矩阵随 Python 单测）。
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "任务只能由当前桌面界面创建", reason="forbidden"))
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("tasks:" + user_id, 999999)
            body = _capped_body(await request.body(), 16 << 20)
            if not body.strip():
                raise AppError(400, "请求体为空")
            try:
                req = json.loads(body)
            except ValueError:
                raise AppError(400, "请求体不是有效的 JSON")
            if not isinstance(req, dict):
                raise AppError(400, "请求体无法解析为任务创建所需结构")
            create_req = {k: req.get(k) for k in ("projectId", "type", "operation", "prompt",
                                                  "provider", "model", "logicalModelId", "input")}
            import secrets as _secrets
            trace = (request.headers.get("x-canvas-trace-id") or "").strip()
            create_req["traceId"] = trace if re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", trace) else "trace-" + _secrets.token_hex(12)
            create_req["requestId"] = "req-" + _secrets.token_hex(12)
            return ok(task_admission.admit(conn, user_id, create_req, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/tasks/{task_id}/retry")
    async def task_retry_route(task_id: str):
        # requireTrustedDesktopWritePrincipal：server profile 无操作；错误 AppError→failService，其余→400。
        try:
            user_id = resources_domain.require_user(conn)
            return ok(task_lifecycle.retry_task(conn, user_id, task_id, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception as e:  # noqa: BLE001 - retry 对非 AppError 一律 fail(400, err)（reason=invalid_argument）
            return fail(400, str(e), reason="invalid_argument")

    @app.post("/api/tasks/{task_id}/cancel")
    async def task_cancel_route(task_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(task_lifecycle.cancel_task(conn, user_id, task_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/tasks/{task_id}/logs")
    async def task_logs(task_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            import sqlite3
            c = sqlite3.connect(str(db_path), timeout=30)
            try:
                return ok(task_reads_domain.task_logs(c, user_id, task_id))
            finally:
                c.close()
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
