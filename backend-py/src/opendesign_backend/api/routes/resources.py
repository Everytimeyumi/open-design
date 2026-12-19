"""app.py 拆分（架构清理 S4）：resources 域路由，逐字移动自 create_app 闭包。"""
class _UploadBodyTooLarge(Exception):
    pass

from ...domains import assets as assets_domain
from ...domains import deletion as deletion_domain
from ...domains import library as library_domain
from ...domains import resource_derive
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import fail
from ..serialization import ok
from fastapi import Request
import json
from starlette.datastructures import UploadFile


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _capped_body = ctx._capped_body
    conn = ctx.conn
    data_dir = ctx.data_dir
    uploads = ctx.uploads


    @app.post("/api/resources/{resource_id}/frames")
    async def resources_frames(resource_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("resources-upload:" + user_id, 999999)
            body = _capped_body(await request.body(), 8 << 10)
            try:
                req = json.loads(body) if body.strip() else {}
            except ValueError:
                raise AppError(400, "请填写有效的截帧参数")
            if not isinstance(req, dict):
                raise AppError(400, "请填写有效的截帧参数")
            return ok(resource_derive.extract_frames(conn, data_dir, user_id, resource_id, req,
                                                     request.headers.get("x-idempotency-key") or ""))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/resources/{resource_id}/separate-audio")
    async def resources_separate_audio(resource_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("resources-upload:" + user_id, 999999)
            return ok(resource_derive.separate_audio(conn, data_dir, user_id, resource_id,
                                                     request.headers.get("x-idempotency-key") or ""))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/resources/{resource_id}/playback")
    async def resources_playback(resource_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            return ok(resource_derive.prepare_playback(conn, data_dir, user_id, resource_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/resources/storage-usage")
    async def resources_storage_usage():
        try:
            user_id = resources_domain.require_user(conn)
            return ok(resources_domain.storage_usage(conn, user_id))
        except AppError as e:
            return error_response(e)

    @app.get("/api/resources")
    async def resources_list(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"resources": resources_domain.list_resources(
                conn, data_dir, user_id, request.query_params.get("pageSize"))})
        except AppError as e:
            return error_response(e)

    @app.get("/api/resources/{resource_id}")
    async def resource_detail(resource_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            resource = resources_domain.resource_detail(conn, user_id, resource_id)
            if request.query_params.get("metadata") == "ensure":
                try:
                    repaired = uploads.ensure_media_metadata(user_id, resource_id)
                    resource = uploads_domain._resource_response(repaired)
                except uploads_domain.ProbeTimeout:
                    return fail(408, "检查素材超时，请重试", reason="timeout")
                except AppError as e:
                    return error_response(e)
                except Exception:
                    return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
            return ok({"resource": resource})
        except AppError as e:
            return error_response(e)

    @app.get("/api/resources/{resource_id}/file")
    async def resource_file(resource_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            headers = {k.lower(): v for k, v in request.headers.items()}
            return resources_domain.serve_resource_file(
                conn, data_dir, user_id, resource_id, request.method, headers,
                dict(request.query_params))
        except AppError as e:
            return error_response(e)

    @app.post("/api/resources")
    async def resources_upload(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_upload_rate(user_id)
        except AppError as e:
            return error_response(e)
        content_type = request.headers.get("content-type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            return error_response(AppError(400, "request Content-Type isn't multipart/form-data"))
        cap = (uploads_domain.RESOURCE_UPLOAD_MB << 20) + (1 << 20)
        received = 0
        original_receive = request._receive

        async def limited_receive():
            nonlocal received
            message = await original_receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > cap:
                    raise _UploadBodyTooLarge()
            return message

        request._receive = limited_receive
        try:
            form = await request.form()
        except _UploadBodyTooLarge:
            return error_response(AppError(
                400, f"单个上传文件必须小于 {uploads_domain.RESOURCE_UPLOAD_MB}MB"))
        except Exception as e:
            return error_response(AppError(400, str(e)))
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                return error_response(AppError(400, "http: no such file"))

            def form_int(name):
                value = form.get(name)
                if not isinstance(value, str):
                    return 0
                return uploads_domain._atoi(value) or 0

            try:
                resource = uploads.upload_multipart(
                    user_id, file.file, file.filename or "", file.size or 0,
                    file.headers.get("content-type", ""), form.get("kind")
                    if isinstance(form.get("kind"), str) else "",
                    form_int("width"), form_int("height"), form_int("durationMs"),
                    request.headers.get("x-idempotency-key", ""))
                return ok({"resource": uploads_domain._resource_response(resource)})
            except AppError as e:
                return error_response(e)
            except Exception:
                return error_response(AppError(500, uploads_domain.INTERNAL_MSG))
        finally:
            await form.close()

    @app.post("/api/resources/uploads")
    async def resources_upload_start(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_upload_rate(user_id)
            body = await request.body()
            if len(body) > 16 << 10:
                return error_response(AppError(400, "http: request body too large"))
            req = uploads_domain.bind_chunk_start(body)
            if not req["idempotencyKey"].strip():
                req["idempotencyKey"] = request.headers.get("x-idempotency-key", "")
            return ok(uploads.start_chunked(user_id, req))
        except AppError as e:
            return error_response(e)
        except Exception:
            return error_response(AppError(500, uploads_domain.INTERNAL_MSG))

    @app.put("/api/resources/uploads/{upload_id}/chunks/{index}")
    async def resources_upload_chunk(upload_id: str, index: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            parsed = uploads_domain._atoi(index)
            if parsed is None:
                return error_response(AppError(400, "非法的分片序号"))
            cap = uploads_domain.CHUNK_SIZE + uploads_domain.CHUNK_SLACK + 1
            pieces = []
            total = 0
            async for piece in request.stream():
                pieces.append(piece)
                total += len(piece)
                if total >= cap:
                    break
            uploads.put_chunked(user_id, upload_id, parsed, b"".join(pieces)[:cap])
            return ok({"index": parsed})
        except AppError as e:
            return error_response(e)
        except Exception:
            return error_response(AppError(500, uploads_domain.INTERNAL_MSG))

    @app.post("/api/resources/uploads/{upload_id}/complete")
    async def resources_upload_complete(upload_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            resource = uploads.complete_chunked(user_id, upload_id)
            return ok({"resource": uploads_domain._resource_response(resource)})
        except AppError as e:
            return error_response(e)
        except Exception:
            return error_response(AppError(500, uploads_domain.INTERNAL_MSG))

    @app.get("/api/assets")
    async def assets_list(request: Request):
        query = dict(request.query_params)
        try:
            user_id = resources_domain.require_user(conn)
            if assets_domain.is_paged_request(query):
                return ok(assets_domain.assets_page(conn, user_id, query))
            return ok({"assets": assets_domain.asset_summaries(conn, user_id)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/assets/batch")
    async def assets_batch(request: Request):
        body = await request.body()
        if len(body) > 16 << 10:
            return error_response(AppError(400, "http: request body too large"))
        try:
            req = json.loads(body)
        except json.JSONDecodeError:
            return error_response(AppError(400, "请求体不是有效的 JSON"))
        try:
            user_id = resources_domain.require_user(conn)
            ids = req.get("ids") if isinstance(req, dict) else None
            return ok({"assets": assets_domain.assets_batch(conn, user_id, ids)})
        except AppError as e:
            return error_response(e)

    @app.get("/api/assets/{asset_id}")
    async def asset_detail(asset_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"asset": assets_domain.asset_detail(conn, user_id, asset_id)})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/assets/{asset_id}")
    async def asset_delete(asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            deletion_domain.delete_user_asset(
                conn, data_dir, user_id, asset_id,
                request.query_params.get("expectedStatus", ""))
            return ok({"id": asset_id})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/asset-folders")
    async def asset_folders_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"folders": library_domain.asset_folders(conn, user_id)})
        except AppError as e:
            return error_response(e)

    @app.post("/api/asset-folders")
    async def asset_folder_create(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"name": "string"})
            return ok({"folder": library_domain.create_asset_folder(conn, user_id, req["name"])})
        except AppError as e:
            return error_response(e)

    @app.patch("/api/asset-folders/{folder_id}")
    async def asset_folder_update(folder_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"name": "string"})
            return ok({"folder": library_domain.update_asset_folder(
                conn, user_id, folder_id, req["name"])})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/asset-folders/{folder_id}")
    async def asset_folder_delete(folder_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            library_domain.delete_asset_folder(conn, user_id, folder_id)
            return ok({"id": folder_id})
        except AppError as e:
            return error_response(e)

    @app.patch("/api/assets/folder")
    async def assets_move_folder(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"assetIds": "[]string", "folderId": "string"})
            library_domain.move_user_assets(conn, user_id, req["assetIds"], req["folderId"])
            return ok({"assetIds": req["assetIds"], "folderId": req["folderId"]})
        except AppError as e:
            return error_response(e)

    @app.put("/api/assets/{asset_id}")
    async def asset_upsert(asset_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_assets_write_rate(user_id)
        except AppError as e:
            return error_response(e)
        body = await request.body()
        if len(body) > 5 << 20:
            return error_response(AppError(400, "http: request body too large"))
        try:
            req = library_domain.bind_struct(
                body, {"asset": "raw"})
        except AppError as e:
            return error_response(e)
        mismatch = AppError(400, "素材 ID 与请求路径不一致")
        raw = req["asset"]
        if raw is None:
            return error_response(mismatch)
        try:
            identity = json.loads(raw)
        except json.JSONDecodeError:
            return error_response(mismatch)
        if not isinstance(identity, dict):
            return error_response(mismatch)
        identity_id = identity.get("id")
        if identity_id is None:
            identity_id = ""
        if not isinstance(identity_id, str) or identity_id != asset_id:
            return error_response(mismatch)
        try:
            summary = library_domain.upsert_user_asset(conn, user_id, raw.encode("utf-8"))
            return ok({"asset": summary})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.patch("/api/resources/storage-usage")
    async def resources_storage_usage_patch(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            limit_mb = library_domain.update_canvas_document_limit(
                conn, user_id, await request.body())
            return ok({"canvasDocumentMB": limit_mb})
        except AppError as e:
            return error_response(e)

    @app.delete("/api/resources/playback-cache")
    async def resources_playback_cache_delete():
        try:
            user_id = resources_domain.require_user(conn)
            cleared = uploads.clear_playback_cache(user_id)
            return ok({"cleared": cleared})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
