"""app.py 拆分（架构清理 S4）：projects 域路由，逐字移动自 create_app 闭包。"""
from ...domains import chapter_apply
from ...domains import library as library_domain
from ...domains import projects as projects_domain
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...domains.canvas import production as canvas_production
from ...domains.project import assets as project_assets
from ...domains.project import candidates as project_candidates
from ...domains.project import characters as project_characters
from ...domains.project import reads as project_reads
from ...domains.project import shots as project_shots
from ...domains.project import workflows as project_workflows
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import fail
from ..serialization import ok
from fastapi import Request


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    _positive_query_int = ctx._positive_query_int
    _project_fail = ctx._project_fail
    conn = ctx.conn


    @app.get("/api/project-folders")
    async def project_folders_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"folders": projects_domain.list_project_folders(conn, user_id)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/project-folders")
    async def project_folder_create(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"name": "string", "parentId": "string"})
            return ok({"folder": projects_domain.create_project_folder(
                conn, user_id, req["name"], req["parentId"])})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects")
    async def projects_list(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            if "page" not in query and "pageSize" not in query:
                return ok({"projects": projects_domain.list_projects(conn, user_id)})
            page = _positive_query_int(query.get("page"), 1)
            page_size = _positive_query_int(query.get("pageSize"), 50)
            return ok(projects_domain.list_projects_page(conn, user_id, page, page_size))
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects")
    async def project_create(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"name": "string", "type": "string", "aspectRatio": "string", "sourceType": "string",
                 "description": "string", "stylePresetId": "string", "styleProfileJson": "string",
                 "defaultImageModel": "string", "defaultVideoModel": "string"})
            return ok({"project": projects_domain.create_project(conn, user_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/duplicate")
    async def project_duplicate(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"project": projects_domain.duplicate_project(conn, user_id, project_id)})
        except Exception as e:
            return _project_fail(e, True)

    @app.patch("/api/projects/{project_id}/folder")
    async def project_move_folder(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"folderId": "string"})
            projects_domain.move_project_to_folder(conn, user_id, project_id, req["folderId"])
            return ok({"id": project_id, "folderId": req["folderId"]})
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}/core")
    async def project_core(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(projects_domain.project_core(conn, user_id, project_id))
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}")
    async def project_detail(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(project_reads.project_detail(conn, user_id, project_id))
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}/units/{unit_id}/workspace")
    async def project_unit_workspace(project_id: str, unit_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(project_reads.project_unit_workspace(conn, user_id, project_id, unit_id))
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/assets")
    async def project_assets_list(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            if "page" in query or "pageSize" in query:
                page = _positive_query_int(query.get("page"), 1)
                page_size = _positive_query_int(query.get("pageSize"), 40)
                folder_id = query.get("folderId") if "folderId" in query else None
                return ok(project_assets.project.assets_page(
                    conn, user_id, project_id, page, page_size, query.get("category", ""),
                    query.get("mediaType", ""), query.get("status", ""), folder_id, query.get("q", "")))
            return ok({"assets": project_assets.filter_project_assets(
                conn, user_id, project_id, query.get("category", ""), query.get("mediaType", ""),
                query.get("status", ""), query.get("usage", ""))})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/asset-folders")
    async def project_asset_folders_list(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"folders": project_assets.list_asset_folders(conn, user_id, project_id)})
        except Exception as e:
            return _project_fail(e, True)

    @app.post("/api/projects/{project_id}/asset-folders")
    async def project_asset_folder_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 32 << 10),
                {"name": "string", "parentId": "string", "style": "string", "theme": "string"})
            return ok({"folder": project_assets.create_asset_folder(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.patch("/api/projects/{project_id}/asset-folders/{folder_id}")
    async def project_asset_folder_update(project_id: str, folder_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 32 << 10),
                {"name": "*string", "parentId": "*string", "style": "*string", "theme": "*string"})
            return ok({"folder": project_assets.update_asset_folder(conn, user_id, project_id, folder_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/projects/{project_id}/asset-folders/{folder_id}")
    async def project_asset_folder_delete(project_id: str, folder_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            project_assets.delete_asset_folder(conn, user_id, project_id, folder_id)
            return ok({"id": folder_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.post("/api/projects/{project_id}/assets")
    async def project_asset_link(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"assetId": "string", "category": "string", "folderId": "*string",
                 "title": "string", "source": "string"})
            return ok({"asset": project_assets.link_project_asset(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.delete("/api/projects/{project_id}/assets/{asset_id}")
    async def project_asset_unlink(project_id: str, asset_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            project_assets.unlink_project_asset(conn, user_id, project_id, asset_id)
            return ok({"id": asset_id})
        except Exception as e:
            return _project_fail(e, False)

    @app.patch("/api/projects/{project_id}/assets/{asset_id}")
    async def project_asset_update(project_id: str, asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"category": "*string", "folderId": "*string"})
            return ok({"asset": project_assets.update_project_asset(conn, user_id, project_id, asset_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/assets/{asset_id}/versions")
    async def project_asset_version_create(project_id: str, asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 256 << 10),
                {"prompt": "string", "definitionJson": "string", "note": "string"})
            return ok({"version": project_assets.create_project_asset_version(
                conn, user_id, project_id, asset_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/characters")
    async def project_character_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_characters.bind_character_request(
                _capped_body(await request.body(), 256 << 10))
            return ok(project_characters.create_project_character(conn, user_id, project_id, req))
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/characters/{asset_id}")
    async def project_character_get(project_id: str, asset_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(project_characters.get_project_character(conn, user_id, project_id, asset_id))
        except Exception as e:
            return _project_fail(e, False)

    @app.patch("/api/projects/{project_id}/characters/{asset_id}")
    async def project_character_update(project_id: str, asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_characters.bind_character_request(
                _capped_body(await request.body(), 256 << 10))
            return ok(project_characters.update_project_character(conn, user_id, project_id, asset_id, req))
        except Exception as e:
            return _project_fail(e, False)

    @app.put("/api/projects/{project_id}/characters/{asset_id}/representations")
    async def project_character_representations(project_id: str, asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_characters.bind_representations_request(
                _capped_body(await request.body(), 128 << 10))
            return ok(project_characters.replace_character_representations(
                conn, user_id, project_id, asset_id, req))
        except Exception as e:
            return _project_fail(e, False)

    @app.put("/api/projects/{project_id}/characters/{asset_id}/voice")
    async def project_character_voice_bind(project_id: str, asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"voiceProfileId": "string", "sampleResourceId": "string",
                 "voiceName": "string", "instructions": "string"})
            return ok(project_characters.bind_character_voice(conn, user_id, project_id, asset_id, req))
        except Exception as e:
            return _project_fail(e, False)

    @app.delete("/api/projects/{project_id}/characters/{asset_id}/voice")
    async def project_character_voice_unbind(project_id: str, asset_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(project_characters.unbind_character_voice(conn, user_id, project_id, asset_id))
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/shots")
    async def project_shot_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_shots.bind_create_shot(_capped_body(await request.body(), 256 << 10))
            return ok({"shot": project_shots.create_project_shot(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.put("/api/projects/{project_id}/units/{unit_id}/shots")
    async def project_unit_shots_replace(project_id: str, unit_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_shots.bind_replace_shots(_capped_body(await request.body(), 2 << 20))
            return ok({"shots": project_shots.replace_project_unit_shots(
                conn, user_id, project_id, unit_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/shots/{shot_id}/revisions")
    async def project_shot_revision_create(project_id: str, shot_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_shots.bind_shot_revision(_capped_body(await request.body(), 256 << 10))
            shot, revision = project_shots.create_shot_revision(conn, user_id, project_id, shot_id, req)
            return ok({"shot": shot, "revision": revision})
        except Exception as e:
            return _project_fail(e, False)

    @app.delete("/api/projects/{project_id}/shots/{shot_id}")
    async def project_shot_delete(project_id: str, shot_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            project_shots.delete_project_shot(conn, user_id, project_id, shot_id)
            return ok({"deleted": True})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/shots/{shot_id}/assets")
    async def project_shot_asset_link(project_id: str, shot_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"assetVersionId": "string", "role": "string"})
            return ok({"reference": project_shots.link_shot_asset(conn, user_id, project_id, shot_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.delete("/api/projects/{project_id}/shots/{shot_id}/assets/{reference_id}")
    async def project_shot_asset_unlink(project_id: str, shot_id: str, reference_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            project_shots.unlink_shot_asset(conn, user_id, project_id, shot_id, reference_id)
            return ok({"unlinked": True})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/asset-candidates")
    async def project_candidates_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = project_candidates.bind_candidates_request(
                _capped_body(await request.body(), 512 << 10))
            return ok({"candidates": project_candidates.create_project_asset_candidates(
                conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/asset-candidates")
    async def project_candidates_list(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            page = _positive_query_int(query.get("page"), 1)
            page_size = _positive_query_int(query.get("pageSize"), 100)
            return ok(project_candidates.candidates_page(
                conn, user_id, project_id, page, page_size, query.get("unitId", ""),
                query.get("status", ""), query.get("category", ""), query.get("q", "")))
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/asset-candidates/{candidate_id}/confirm")
    async def project_candidate_confirm(project_id: str, candidate_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"assetId": "string"})
            return ok({"asset": project_candidates.confirm_project_asset_candidate(
                conn, user_id, project_id, candidate_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/chapter-apply-receipts")
    async def project_chapter_apply_receipts(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            task_ids = request.query_params.get("taskIds", "").split(",")
            return ok({"receipts": chapter_apply.chapter_apply_receipts(
                conn, user_id, project_id, task_ids)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/workflows")
    async def project_workflow_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10), {"unitId": "string"})
            return ok({"workflow": project_workflows.create_unit_workflow(
                conn, user_id, project_id, req["unitId"])})
        except Exception as e:
            return _project_fail(e, False)

    @app.patch("/api/projects/{project_id}/workflow-steps/{step_id}")
    async def project_workflow_step_update(project_id: str, step_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 256 << 10),
                {"status": "string", "outputJson": "string", "error": "string"})
            return ok({"step": project_workflows.update_workflow_step(
                conn, user_id, project_id, step_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/workflow-steps/{step_id}/task-output")
    async def project_workflow_task_output(project_id: str, step_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 256 << 10),
                {"taskId": "string", "canvasId": "string", "unitId": "string", "shotId": "string",
                 "shotRevisionId": "string", "artifactType": "string", "assetVersionId": "string",
                 "resourceId": "string", "mediaType": "string", "role": "string",
                 "metadataJson": "string", "outputJson": "string"})
            return ok({"step": project_workflows.register_task_output(
                conn, user_id, project_id, step_id, req)})
        except Exception as e:
            return _project_fail(e, False)

    @app.get("/api/projects/{project_id}/canvases/{canvas_id}/production-context")
    async def canvas_production_context_get(project_id: str, canvas_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            return ok({"context": canvas_production.production_context(
                conn, user_id, project_id, canvas_id, query.get("unitId", ""),
                query.get("shotId", ""), query.get("stepKey", ""))})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/projects/{project_id}/canvases/{canvas_id}/production-context")
    async def canvas_production_context_post(project_id: str, canvas_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            body = _capped_body(await request.body(), 16384)
            req = canvas_production.bind_production_task_request(body)
            return ok(canvas_production.register_canvas_production_task(
                conn, user_id, project_id, canvas_id, req))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/projects/{project_id}/overview")
    async def project_overview(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(projects_domain.project_overview(conn, user_id, project_id))
        except Exception as e:
            return _project_fail(e, False)

    @app.patch("/api/projects/{project_id}")
    async def project_update(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"name": "string", "type": "string", "aspectRatio": "string", "sourceType": "string",
                 "description": "*string", "coverResourceId": "*string", "stylePresetId": "*string",
                 "styleProfileJson": "*string", "defaultImageModel": "*string",
                 "defaultVideoModel": "*string", "status": "string"})
            return ok({"project": projects_domain.update_project(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/projects/{project_id}")
    async def project_delete(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            projects_domain.delete_project(conn, user_id, project_id)
            return ok({"id": project_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.post("/api/projects/{project_id}/units")
    async def project_unit_create(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 2 << 20),
                {"kind": "string", "title": "string", "sourceText": "string", "position": "int"})
            return ok({"unit": projects_domain.create_project_unit(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}/units")
    async def project_units_list(project_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(projects_domain.project_unit_summaries(conn, user_id, project_id))
        except Exception as e:
            return _project_fail(e, False)

    @app.post("/api/projects/{project_id}/units/import")
    async def project_units_import(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            units_req = projects_domain.bind_import_units(
                _capped_body(await request.body(), 32 << 20))
            units = projects_domain.import_project_units(conn, user_id, project_id, units_req)
            for unit in units:
                unit["sourceText"] = ""
            return ok({"units": units})
        except Exception as e:
            return _project_fail(e, True)

    @app.patch("/api/projects/{project_id}/units/reorder")
    async def project_units_reorder(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 256 << 10),
                {"unitIds": "[]string"})
            projects_domain.reorder_project_units(conn, user_id, project_id, req["unitIds"])
            return ok({"unitIds": req["unitIds"]})
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}/units/{unit_id}")
    async def project_unit_get(project_id: str, unit_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"unit": projects_domain.get_project_unit(conn, user_id, project_id, unit_id)})
        except Exception as e:
            return _project_fail(e, True)

    @app.patch("/api/projects/{project_id}/units/{unit_id}")
    async def project_unit_update(project_id: str, unit_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 2 << 20),
                {"title": "string", "sourceText": "string", "status": "string"})
            return ok({"unit": projects_domain.update_project_unit(
                conn, user_id, project_id, unit_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/projects/{project_id}/units/{unit_id}")
    async def project_unit_delete(project_id: str, unit_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            projects_domain.delete_project_unit(conn, user_id, project_id, unit_id)
            return ok({"id": unit_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.post("/api/projects/{project_id}/canvas-links")
    async def project_canvas_link(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 64 << 10),
                {"canvasId": "string", "unitId": "string", "role": "string"})
            return ok({"link": projects_domain.link_canvas_unit(conn, user_id, project_id, req)})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/projects/{project_id}/canvas-links/{canvas_id}/units/{unit_id}")
    async def project_canvas_unlink(project_id: str, canvas_id: str, unit_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            projects_domain.unlink_canvas_unit(conn, user_id, project_id, canvas_id, unit_id)
            return ok({"canvasId": canvas_id, "unitId": unit_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/projects/{project_id}/canvases/{canvas_id}")
    async def project_canvas_detach(project_id: str, canvas_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            projects_domain.unlink_canvas_project(conn, user_id, project_id, canvas_id)
            return ok({"canvasId": canvas_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/projects/{project_id}/canvases")
    async def project_canvases_list(project_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            query = request.query_params
            page = _positive_query_int(query.get("page"), 1)
            page_size = _positive_query_int(query.get("pageSize"), 40)
            return ok(projects_domain.project_canvases_page(conn, user_id, project_id, page, page_size))
        except Exception as e:
            return _project_fail(e, False)
