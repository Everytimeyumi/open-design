"""app.py 拆分（架构清理 S4）：creation 域路由，逐字移动自 create_app 闭包。"""
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...domains.creation import canvas as creation_canvas
from ...domains.creation import conversations as creation_conversations
from ...domains.creation import runs as creation_runs
from ...domains.creation import submissions as creation_submissions
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ...kernel.json_wire import canonical_json
from ..serialization import fail
from ..serialization import ok
from fastapi import Request


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    _creation_change = ctx._creation_change
    _creation_command = ctx._creation_command
    _creation_write_gate = ctx._creation_write_gate
    conn = ctx.conn
    data_dir = ctx.data_dir


    @app.get("/api/creation-conversations")
    async def creation_conversations_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok(creation_conversations.list_conversations(conn, user_id))
        except AppError as e:
            return error_response(e)

    @app.post("/api/creation-conversations/import")
    async def creation_conversations_import(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        try:
            body = await request.json()
        except ValueError:
            return fail(400, "请求体无效", reason="invalid_argument")
        if not isinstance(body, dict):
            return fail(400, "请求体无效", reason="invalid_argument")
        try:
            document = canonical_json(body.get("document")).encode("utf-8") \
                if body.get("document") is not None else b""
            return ok(creation_conversations.import_conversation(
                conn, user_id, body.get("operationId") or "", body.get("hash") or "", document))
        except AppError as e:
            return error_response(e)

    @app.get("/api/creation-conversations/{conversation_id}")
    async def creation_conversations_get(conversation_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(creation_conversations.get_conversation(conn, user_id, conversation_id))
        except AppError as e:
            return error_response(e)

    @app.put("/api/creation-conversations/{conversation_id}")
    async def creation_conversations_put(conversation_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        try:
            body = await request.json()
        except ValueError:
            return fail(400, "请求体无效", reason="invalid_argument")
        if not isinstance(body, dict):
            return fail(400, "请求体无效", reason="invalid_argument")
        try:
            document = canonical_json(body.get("document")).encode("utf-8") \
                if body.get("document") is not None else b""
            return ok(creation_conversations.put_conversation(
                conn, user_id, conversation_id, int(body.get("expectedRevision") or 0), document))
        except AppError as e:
            return error_response(e)

    @app.delete("/api/creation-conversations/{conversation_id}")
    async def creation_conversations_delete(conversation_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        raw = (request.query_params.get("expectedRevision") or "").strip()
        try:
            expected = int(raw) if raw else 0
        except ValueError:
            return fail(400, "对话版本无效", reason="invalid_argument")
        try:
            return ok(creation_conversations.delete_conversation(conn, user_id, conversation_id, expected))
        except AppError as e:
            return error_response(e)

    @app.get("/api/creation-runs")
    async def creation_runs_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok(creation_runs.list_runs(conn, user_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/creation-runs/{run_id}")
    async def creation_runs_get(run_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(creation_runs.get_run(conn, user_id, run_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/creation-runs/{run_id}/canvas-snapshot")
    async def creation_runs_snapshot(run_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(creation_runs.canvas_snapshot(conn, user_id, run_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/creation-runs")
    async def creation_runs_create(request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_runs.create_run(conn, user_id, cmd))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.patch("/api/creation-runs/{run_id}")
    async def creation_runs_save(run_id: str, request: Request):
        return await _creation_change(run_id, request, "save")

    @app.post("/api/creation-runs/{run_id}/claim")
    async def creation_runs_claim(run_id: str, request: Request):
        return await _creation_change(run_id, request, "claim")

    @app.post("/api/creation-runs/{run_id}/heartbeat")
    async def creation_runs_heartbeat(run_id: str, request: Request):
        return await _creation_change(run_id, request, "heartbeat")

    @app.post("/api/creation-runs/{run_id}/release")
    async def creation_runs_release(run_id: str, request: Request):
        return await _creation_change(run_id, request, "release")

    @app.post("/api/creation-runs/{run_id}/canvas")
    async def creation_runs_canvas(run_id: str, request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_runs.create_canvas(conn, user_id, run_id, cmd))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/creation-runs/{run_id}/proposal-approve")
    async def creation_runs_proposal_approve(run_id: str, request: Request):
        return await _creation_change(run_id, request, "proposal-approve")

    @app.post("/api/creation-runs/{run_id}/proposal-invalidate")
    async def creation_runs_proposal_invalidate(run_id: str, request: Request):
        return await _creation_change(run_id, request, "proposal-invalidate")

    @app.post("/api/creation-runs/{run_id}/submissions/prepare")
    async def creation_runs_submissions_prepare(run_id: str, request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_submissions.prepare_submission(conn, user_id, run_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/creation-runs/{run_id}/submissions/approve")
    async def creation_runs_submissions_approve(run_id: str, request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_submissions.approve_submissions(conn, user_id, run_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/creation-runs/{run_id}/execute")
    async def creation_runs_execute(run_id: str, request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_submissions.execute_submission(conn, user_id, run_id, cmd, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/creation-runs/{run_id}/canvas-commit")
    async def creation_runs_canvas_commit(run_id: str, request: Request):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_canvas.commit_canvas(conn, user_id, run_id, cmd))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
