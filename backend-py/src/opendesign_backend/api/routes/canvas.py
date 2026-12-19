"""app.py 拆分（架构清理 S4）：canvas 域路由，逐字移动自 create_app 闭包。"""
from ...domains import library as library_domain
from ...domains import projects as projects_domain
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...domains.canvas import library as canvas_library
from ...domains.canvas import projects as canvas_projects
from ...domains.canvas import workflows as canvas_workflows
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import fail
from ..serialization import ok
from fastapi import Request
from fastapi.responses import StreamingResponse
import json


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    _creation_command = ctx._creation_command
    _positive_query_int = ctx._positive_query_int
    _project_fail = ctx._project_fail
    _workflow_write_gate = ctx._workflow_write_gate
    conn = ctx.conn
    data_dir = ctx.data_dir
    db_path = ctx.db_path
    uploads = ctx.uploads


    @app.get("/api/canvas-projects/{canvas_id}/events")
    async def canvas_events(canvas_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            payload = canvas_projects.get_canvas_project(conn, user_id, canvas_id)
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
        revision = payload.get("revision", 0)

        def canvas_stream():
            import sqlite3
            import time
            c = sqlite3.connect(str(db_path), timeout=30)
            try:
                yield f'event: ready\ndata: {{"revision":{revision}}}\n\n'
                last = revision
                while True:
                    time.sleep(0.25)
                    try:
                        latest = canvas_projects.get_canvas_project(c, user_id, canvas_id)
                    except Exception:
                        return
                    rev = latest.get("revision", 0)
                    if rev > last:
                        last = rev
                        yield f'event: canvas.updated\ndata: {{"revision":{rev}}}\n\n'
            finally:
                c.close()

        return StreamingResponse(canvas_stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                                          "X-Accel-Buffering": "no"})

    @app.get("/api/canvas-workflows")
    async def canvas_workflows_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.list_workflows(conn, user_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-workflows/{workflow_id}")
    async def canvas_workflows_get(workflow_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.get_workflow(conn, user_id, workflow_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-workflow-operations")
    async def canvas_workflow_operations():
        try:
            resources_domain.require_user(conn)
            return ok({"operations": canvas_workflows.operations()})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-workflows/{workflow_id}/runs")
    async def canvas_workflows_runs_list(workflow_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.list_runs(conn, user_id, workflow_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-workflow-runs/{run_id}")
    async def canvas_workflow_runs_get(run_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.get_run(conn, user_id, run_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.delete("/api/canvas-workflows/{workflow_id}")
    async def canvas_workflows_delete(workflow_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.delete_workflow(conn, user_id, workflow_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflow-runs/{run_id}/select-image")
    async def canvas_workflow_runs_select(run_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            body = await request.json()
            if not isinstance(body, dict):
                raise AppError(400, "请选择图片")
            return ok(canvas_workflows.select_image(conn, user_id, run_id,
                                                    body.get("nodeId") or "", body.get("resourceId") or ""))
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "请选择图片", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflow-runs/{run_id}/cancel")
    async def canvas_workflow_runs_cancel(run_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.cancel_run(conn, user_id, run_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflows/validate")
    async def canvas_workflows_validate(request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 2 << 20))
            return ok(canvas_workflows.validate_workflow(conn, user_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflows")
    async def canvas_workflows_create(request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 2 << 20))
            return ok(canvas_workflows.create_workflow(conn, user_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.put("/api/canvas-workflows/{workflow_id}")
    async def canvas_workflows_update(workflow_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 2 << 20))
            return ok(canvas_workflows.update_workflow(conn, user_id, workflow_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-workflows/{workflow_id}/editor")
    async def canvas_workflows_editor(workflow_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            raw = (request.query_params.get("revision") or "").strip()
            revision = 0
            if raw:
                if not raw.isdigit() or int(raw) < 1:
                    return fail(400, "工作流版本必须为正整数", reason="invalid_argument")
                revision = int(raw)
            return ok(canvas_workflows.editor_workflow(conn, user_id, workflow_id, revision, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflows/{workflow_id}/runs")
    async def canvas_workflows_start_run(workflow_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 2 << 20))
            return ok(canvas_workflows.start_run(conn, user_id, workflow_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-workflow-runs/{run_id}/retry")
    async def canvas_workflow_runs_retry(run_id: str, request: Request):
        gated = _workflow_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_workflows.retry_run(conn, user_id, run_id, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-projects")
    async def canvas_projects_list(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            if query.get("page", "") != "":
                try:
                    page = _positive_query_int(query.get("page"), 1)
                except AppError as e:
                    return fail(400, "page: " + e.message, reason="invalid_argument")
                try:
                    page_size = _positive_query_int(query.get("pageSize"), 40)
                except AppError as e:
                    return fail(400, "pageSize: " + e.message, reason="invalid_argument")
                return ok(canvas_projects.canvas_projects_page(
                    conn, user_id, page, page_size, query.get("projectId", ""),
                    query.get("q", ""), query.get("sort", "")))
            return ok({"projects": canvas_projects.list_canvas_summaries(conn, user_id)})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/canvas-projects/{canvas_id}")
    async def canvas_project_get(canvas_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"project": canvas_projects.get_canvas_project(conn, user_id, canvas_id)})
        except projects_domain.NotFound:
            return fail(404, "record not found", reason="not_found")
        except AppError as e:
            return fail(404, e.message, reason="not_found")
        except Exception:
            return fail(404, uploads_domain.INTERNAL_MSG, reason="not_found")

    @app.put("/api/canvas-projects/{canvas_id}")
    async def canvas_project_put(canvas_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_canvas_write_rate(user_id)
            body = _capped_body(await request.body(), 68 << 20)
            req = library_domain.bind_struct(
                body, {"project": "raw"})
            raw = req["project"]
            identity_ok = False
            if raw is not None:
                try:
                    identity = json.loads(raw)
                    identity_ok = isinstance(identity, dict) and identity.get("id") == canvas_id
                except ValueError:
                    identity_ok = False
            if not identity_ok:
                return fail(400, "画布 ID 与请求路径不一致", reason="invalid_argument")
            return ok({"project": canvas_projects.upsert_canvas_project(conn, user_id, raw)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.delete("/api/canvas-projects/{canvas_id}")
    async def canvas_project_delete(canvas_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            canvas_projects.delete_canvas_project(conn, user_id, canvas_id)
            return ok({"id": canvas_id})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-projects/{canvas_id}/history")
    async def canvas_project_history(canvas_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_projects.canvas_history(conn, user_id, canvas_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-projects/{canvas_id}/history/{snapshot_id}")
    async def canvas_project_history_snapshot(canvas_id: str, snapshot_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(canvas_projects.canvas_history_snapshot(conn, user_id, canvas_id, snapshot_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/canvas-projects/{canvas_id}/history/{snapshot_id}/restore")
    async def canvas_project_history_restore(canvas_id: str, snapshot_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_canvas_write_rate(user_id)
            body = _capped_body(await request.body(), 1024)
            try:
                req = library_domain.bind_struct(body, {"revision": "*int64"})
            except AppError:
                return fail(400, "恢复请求格式错误", reason="invalid_argument")
            return ok({"project": canvas_projects.restore_canvas_history(
                conn, user_id, canvas_id, snapshot_id, req["revision"])})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-folders")
    async def canvas_folders_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"folders": canvas_library.list_canvas_folders(conn, user_id)})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.put("/api/canvas-folders/{folder_id}")
    async def canvas_folder_put(folder_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_canvas_write_rate(user_id)
            body = _capped_body(await request.body(), 8 << 10)
            req = library_domain.bind_struct(
                body, {"folder": "raw"})
            raw = req["folder"]
            if raw is None:
                return fail(400, "文件夹数据格式错误", reason="invalid_argument")
            try:
                identity = json.loads(raw)
                if not isinstance(identity, dict):
                    raise ValueError()
            except ValueError:
                return fail(400, "文件夹数据格式错误", reason="invalid_argument")
            ident_id = identity.get("id")
            if isinstance(ident_id, str) and ident_id != "" and ident_id != folder_id:
                return fail(400, "文件夹 ID 与请求路径不一致", reason="invalid_argument")
            return ok({"folder": canvas_library.upsert_canvas_folder(conn, user_id, folder_id, raw)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.delete("/api/canvas-folders/{folder_id}")
    async def canvas_folder_delete(folder_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            canvas_library.delete_canvas_folder(conn, user_id, folder_id)
            return ok({"id": folder_id})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-projects/{canvas_id}/drawings")
    async def canvas_drawings_list(canvas_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"drawings": canvas_library.list_canvas_drawings(conn, user_id, canvas_id)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/canvas-projects/{canvas_id}/drawings/{drawing_id}")
    async def canvas_drawing_get(canvas_id: str, drawing_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"drawing": canvas_library.get_canvas_drawing(conn, user_id, canvas_id, drawing_id)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.put("/api/canvas-projects/{canvas_id}/drawings/{drawing_id}")
    async def canvas_drawing_put(canvas_id: str, drawing_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_canvas_write_rate(user_id)
            body = await request.body()
            if len(body) > (999999 << 20) + (64 << 10):
                return fail(403, "账号画布和素材数据已达到 999999MB 上限，请先删除不需要的内容",
                            code=40301, reason="quota_exceeded")
            req = library_domain.bind_struct(
                body, {"drawing": "raw"})
            raw = req["drawing"]
            if raw is None:
                return fail(400, "画板数据格式错误", reason="invalid_argument")
            return ok({"drawing": canvas_library.upsert_canvas_drawing(
                conn, user_id, canvas_id, drawing_id, raw)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.delete("/api/canvas-projects/{canvas_id}/drawings/{drawing_id}")
    async def canvas_drawing_delete(canvas_id: str, drawing_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            canvas_library.delete_canvas_drawing(conn, user_id, canvas_id, drawing_id)
            return ok({"id": drawing_id})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
