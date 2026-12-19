"""app.py 拆分（架构清理 S4）：skills 域路由，逐字移动自 create_app 闭包。"""
from ...domains import skillmarket as market_domain
from ...domains import resources as resources_domain
from ...domains import skills as skills_domain
from ...domains.skill import auth as skill_auth
from ...domains.skill import github as skill_github
from ...domains.skill import packages as skill_packages
from ...domains.skill import publishing as skill_publishing
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import ok
from fastapi import Request
from fastapi import Response
import json
from starlette.datastructures import UploadFile


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    _skill_json_body = ctx._skill_json_body
    conn = ctx.conn
    data_dir = ctx.data_dir


    @app.get("/api/skills")
    async def skills_list(request: Request):
        try:
            return ok(skills_domain.skill_list(conn, dict(request.query_params)))
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/added")
    async def skills_added():
        try:
            return ok({"skills": skills_domain.added_skills(conn)})
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/search")
    async def market_search(request: Request):
        q = dict(request.query_params)
        try:
            skills_domain._require_user(conn)
            return ok(market_domain.market_search(
                conn, data_dir, q.get("q", ""),
                market_domain.parse_market_int(q.get("page"), 1),
                market_domain.parse_market_int(q.get("pageSize"), 20)))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/public")
    async def market_public(request: Request):
        try:
            skills_domain._require_user(conn)
            return ok(market_domain.market_public_search(data_dir, request.query_params.get("q", "")))
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/catalog")
    async def market_catalog(request: Request):
        q = dict(request.query_params)
        try:
            skills_domain._require_user(conn)
            return ok(market_domain.market_catalog(
                conn, data_dir, q.get("q", ""),
                market_domain.parse_market_int(q.get("page"), 1),
                market_domain.parse_market_int(q.get("pageSize"), 20)))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/releases/{skill_id}/{release_id}")
    async def market_release(skill_id: str, release_id: str):
        try:
            skills_domain._require_user(conn)
            return ok(market_domain.market_release(conn, data_dir, skill_id, release_id))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/versions/{skill_id}")
    async def market_versions(skill_id: str):
        try:
            return ok({"versions": market_domain.market_versions(conn, skill_id)})
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/releases/{skill_id}/{release_id}/file")
    async def market_release_file(skill_id: str, release_id: str, request: Request):
        try:
            skills_domain._require_user(conn)
            offset_raw = request.query_params.get("offset", "0")
            try:
                offset = int(offset_raw)
            except ValueError as e:
                raise AppError(400, "文件读取范围无效") from e
            return ok(market_domain.market_file(conn, data_dir, skill_id, release_id,
                                                request.query_params.get("path", ""), offset, 32 << 10))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/public/about")
    async def market_public_about(request: Request):
        try:
            skills_domain._require_user(conn)
            body = await _skill_json_body(request, "请提供技能标识列表")
            ids = body.get("ids")
            if not isinstance(ids, list):
                raise AppError(400, "请提供技能标识列表")
            return ok({"about": market_domain.market_public_about(data_dir, ids)})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/install")
    async def market_install(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "请选择技能版本")
            return ok({"skill": market_domain.install_market(conn, data_dir, user_id,
                                                             body.get("skillId", ""), body.get("releaseId", ""))})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/fork")
    async def market_fork(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "请选择技能")
            return ok({"skill": market_domain.fork_market(conn, data_dir, user_id, body.get("skillId", ""))})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/rollback")
    async def market_rollback(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "请选择要恢复的版本")
            return ok({"skill": market_domain.rollback_market(conn, data_dir, user_id,
                                                              body.get("skillId", ""), body.get("versionId", ""))})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/authorization/start")
    async def market_authorization_start():
        try:
            user_id = skills_domain._require_user(conn)
            return ok(skill_auth.market_authorization(data_dir, user_id, True))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/authorization")
    async def market_authorization_get():
        try:
            user_id = skills_domain._require_user(conn)
            return ok(skill_auth.market_authorization(data_dir, user_id, False))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.delete("/api/skills/market/authorization")
    async def market_authorization_delete():
        try:
            user_id = skills_domain._require_user(conn)
            skill_auth.market_disconnect(data_dir, user_id)
            return ok({"connected": False})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/submissions")
    async def market_submissions():
        try:
            user_id = skills_domain._require_user(conn)
            return ok(skill_publishing.market_submissions(data_dir, user_id))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/publish-plans")
    async def market_publish_plans():
        try:
            user_id = skills_domain._require_user(conn)
            return ok({"items": skill_publishing.publish_plans(data_dir, user_id)})
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/publish-plans")
    async def market_publish_prepare(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "请填写投稿信息")
            target = {"publicationTarget": body.get("publicationTarget", ""),
                      "marketSkillId": body.get("marketSkillId", "")}
            metadata = body.get("metadata") or {}
            if body.get("sourcePlanId"):
                plan = skill_publishing.publish_reprepare(conn, data_dir, user_id,
                                                          body["sourcePlanId"], metadata, target)
            else:
                plan = skill_publishing.publish_prepare(conn, data_dir, user_id,
                                                        body.get("skillId", ""), metadata, target)
            return ok(plan)
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/market/publish-plans/{plan_id}")
    async def market_publish_plan(plan_id: str):
        try:
            user_id = skills_domain._require_user(conn)
            return ok(skill_publishing.publish_plan(data_dir, user_id, plan_id))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/publish-plans/{plan_id}/refresh")
    async def market_publish_refresh(plan_id: str):
        try:
            user_id = skills_domain._require_user(conn)
            return ok(skill_publishing.refresh_publication(conn, data_dir, user_id, plan_id))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/publish-plans/{plan_id}/upload")
    async def market_publish_upload(plan_id: str, request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = _capped_body(await request.body(), 4096)
            try:
                payload = json.loads(body) if body.strip() else {}
            except Exception as e:
                raise AppError(400, "请先确认本次上传的文件") from e
            if not isinstance(payload, dict) or not payload.get("confirmed"):
                raise AppError(400, "请先确认本次上传的文件")
            return ok(skill_publishing.publish_upload(conn, data_dir, user_id, plan_id,
                                                      payload.get("archiveSha256", "")))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/market/publish-plans/{plan_id}/submit")
    async def market_publish_submit(plan_id: str, request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = _capped_body(await request.body(), 4096)
            try:
                payload = json.loads(body) if body.strip() else {}
            except Exception as e:
                raise AppError(400, "请先确认本次公开的内容") from e
            if not isinstance(payload, dict) or not payload.get("confirmed"):
                raise AppError(400, "请先确认本次公开的内容")
            return ok(skill_publishing.publish_submit(conn, data_dir, user_id, plan_id,
                                                      payload.get("revision", 0), payload.get("previewDigest", "")))
        except market_domain.HubError as e:
            return market_domain.hub_error_response(e)
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/{skill_id}/files")
    async def skill_package_files_route(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"files": skill_packages.skill_package_files(conn, user_id, skill_id)})
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/{skill_id}/file")
    async def skill_package_file_route(skill_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"file": skill_packages.skill_package_file(
                conn, data_dir, user_id, skill_id, request.query_params.get("path", ""))})
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/{skill_id}/file/raw")
    async def skill_package_raw_route(skill_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            data, mime_type, file_name = skill_packages.skill_package_raw_file(
                conn, data_dir, user_id, skill_id, request.query_params.get("path", ""))
        except AppError as e:
            return error_response(e)
        import re as _re
        disposition = (f"inline; filename={file_name}"
                       if _re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", file_name)
                       else f'inline; filename="{file_name}"')
        return Response(content=data, media_type=mime_type, headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": disposition,
        })

    @app.get("/api/skills/{skill_id}/bundle")
    async def skill_package_bundle_route(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            resp = ok({"bundle": skill_packages.skill_package_bundle(conn, data_dir, user_id, skill_id)})
            resp.headers["Cache-Control"] = "private, no-store"
            return resp
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/{skill_id}/search")
    async def skill_package_search_route(skill_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"results": skill_packages.search_skill_package(
                conn, data_dir, user_id, skill_id, request.query_params.get("q", ""))})
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/{skill_id}/add")
    async def skill_add(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"skill": skills_domain.set_skill_added(conn, user_id, skill_id, True)})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/skills/{skill_id}/add")
    async def skill_unadd(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"skill": skills_domain.set_skill_added(conn, user_id, skill_id, False)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/{skill_id}/like")
    async def skill_like(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"skill": skills_domain.set_skill_liked(conn, user_id, skill_id, True)})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/skills/{skill_id}/like")
    async def skill_unlike(skill_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"skill": skills_domain.set_skill_liked(conn, user_id, skill_id, False)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills")
    async def skill_create(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "技能数据格式无效")
            return ok({"skill": skills_domain.create_skill(conn, data_dir, user_id, body)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/install")
    async def skill_install(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
        except AppError as e:
            return error_response(e)
        try:
            form = await request.form()
        except Exception as e:
            return error_response(AppError(400, str(e)))
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                return error_response(AppError(400, "请选择 Markdown 或 ZIP 技能文件"))
            data = await file.read()
            is_private_raw = (form.get("isPrivate") or "").strip()
            is_private = is_private_raw.lower() in ("true", "1", "t", "yes") if is_private_raw else False
            source_type = (form.get("sourceType") or "").strip().lower()
            req = {"name": form.get("name") or "", "description": form.get("description") or "",
                   "tag": form.get("tag") or "", "isPrivate": is_private}
            return ok({"skill": skills_domain.install_skill_upload(
                conn, data_dir, user_id, source_type, file.filename or "", data, req)})
        except AppError as e:
            return error_response(e)
        finally:
            await form.close()

    @app.post("/api/skills/install/github")
    async def skill_install_github(request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = _capped_body(await request.body(), 32 << 10)
            try:
                payload = json.loads(body) if body.strip() else {}
            except Exception as e:
                raise AppError(400, "GitHub 技能数据格式无效") from e
            if not isinstance(payload, dict):
                raise AppError(400, "GitHub 技能数据格式无效")
            return ok({"skill": skill_github.install_github_skill(conn, data_dir, user_id, payload)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/skills/{skill_id}/sync")
    async def skill_sync(skill_id: str):
        try:
            user_id = skills_domain._require_user(conn)
            return ok({"skill": skill_github.sync_github_skill(conn, data_dir, user_id, skill_id)})
        except AppError as e:
            return error_response(e)

    @app.put("/api/skills/{skill_id}")
    async def skill_update(skill_id: str, request: Request):
        try:
            user_id = skills_domain._require_user(conn)
            body = await _skill_json_body(request, "技能数据格式无效")
            return ok({"skill": skills_domain.update_skill(conn, data_dir, user_id, skill_id, body)})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/skills/{skill_id}")
    async def skill_delete(skill_id: str):
        try:
            user_id = skills_domain._require_user(conn)
            skills_domain.delete_skill(conn, data_dir, user_id, skill_id)
            return ok({"deleted": True})
        except AppError as e:
            return error_response(e)

    @app.get("/api/skills/{skill_id}")
    async def skill_detail(skill_id: str):
        try:
            return ok({"skill": skills_domain.skill_detail(conn, skill_id)})
        except AppError as e:
            return error_response(e)
