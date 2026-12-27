"""FastAPI 组合根：开库合同 + 鉴权矩阵 + NoRoute 信封。业务域随批挂载。"""
import types
import json
import re
import secrets
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, ORJSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..config import Config
from ..domains import appearance as appearance_domain
from ..domains import assets as assets_domain
from ..domains import deletion as deletion_domain
from ..domains import library as library_domain
from ..domains import modelconfig as modelconfig_domain
from ..domains import modelconfig_external
from ..domains import modelcatalog as modelcatalog_domain
from ..domains import channel_catalog as channel_catalog_domain
from ..domains import modelscope_account as modelscope_account_domain
from ..domains import outbound as outbound_domain
from ..domains.plugins import catalog as plugins_catalog_domain
from ..domains.plugins import runtime as plugins_runtime_domain
from ..domains.plugins import registry as plugins_registry_domain
from ..domains.plugins import install as plugins_install_domain
from ..domains.plugins import market as plugins_market_domain
from ..domains.plugins import fetch as plugins_fetch_domain
from ..domains import eagle_bridge as eagle_bridge_domain
from ..domains import textreplay as textreplay_domain
from ..domains import custom_proxy as custom_proxy_domain
from ..domains.assistant import provider as assistant_provider_domain
from ..domains.task import reads as task_reads_domain
from ..domains.task import admission
from ..domains.task import admission as task_admission
from ..domains.task import lifecycle as task_lifecycle
from ..domains.media import upscale as media_upscale_domain
from ..domains import video_subtitle_erase as video_subtitle_erase_domain
from ..domains.task import list as task_list_domain
from ..domains import prompts as prompts_domain
from ..domains import projects as projects_domain
from ..domains.project import reads as project_reads
from ..domains.project import assets as project_assets
from ..domains.project import characters as project_characters
from ..domains.project import shots as project_shots
from ..domains.project import candidates as project_candidates
from ..domains import chapter_apply
from ..domains.project import workflows as project_workflows
from ..domains.canvas import projects as canvas_projects
from ..domains.canvas import library as canvas_library
from ..domains.canvas import production as canvas_production
from ..domains.canvas import document_commit as canvas_document_commit_domain
from ..domains.ops import factory as ops_factory
from ..domains.ops import external_undo as ops_external_undo
from ..domains.ops import misc as ops_misc
from ..domains.generation import order_store as generation_order_store
from ..domains.generation import submit as generation_submit
from ..domains.assistant_engine import assistant_chat as assistant_chat_domain
from ..domains.assistant_engine import assistant_sessions as assistant_sessions_domain
from ..domains.assistant_engine import assistant_ui_session
from ..domains.canvas.ops_read import CanvasDomain
from ..domains.operations import OperationError
from ..domains.operations.identity import Request as OpsRequest, manual_caller
from ..domains import style_profiles
from ..domains import resources as resources_domain
from ..domains import skills as skills_domain
from ..domains import skillmarket as market_domain
from ..domains.skill import packages as skill_packages
from ..domains.skill import auth as skill_auth
from ..domains.skill import publishing as skill_publishing
from ..domains.skill import github as skill_github
from ..domains.creation import conversations as creation_conversations
from ..domains.creation import runs as creation_runs
from ..domains.creation import submissions as creation_submissions
from ..domains.creation import canvas as creation_canvas
from ..domains.canvas import workflows as canvas_workflows
from ..domains import timeline_render_plan
from ..domains import timeline_tasks
from ..domains import depth_captures
from ..domains import resource_derive
from ..domains import business_catalog as business_catalog_domain
from ..domains import specialized_capabilities
from ..domains.assistant import settings as assistant_settings
from ..domains.assistant import continuation_worker as assistant_continuation_worker
from ..domains.assistant import continuations as assistant_continuations
from ..domains.assistant import turns as assistant_turns
from ..domains import agent_clients
from ..domains import uploads as uploads_domain
from ..domains import workspace as workspace_domain
from ..domains import supporttrace as supporttrace_domain
from ..domains.diagnostics import collect as diagnostics_collect_domain
from ..domains.diagnostics import export as diagnostics_export_domain
from ..domains.diagnostics import environment as diagnostics_environment_domain
from ..domains.assistant import diagnostics as assistant_diagnostics_domain
from ..runtime import credentials, instance_nonce, schema
from .auth import AuthMatrixMiddleware
from ..kernel.errors import AppError, error_response
from ..kernel.json_wire import canonical_json, object_entries
from .serialization import fail, not_found, ok, ops_fail
from .routes import ops as ops_routes
from .routes import canvas as canvas_routes
from .routes import resources as resources_routes
from .routes import tasks as tasks_routes
from .routes import assistant as assistant_routes
from .routes import codex as codex_routes
from .routes import assistant_agents as assistant_agents_routes
from .routes import assistant_memory as assistant_memory_routes
from .routes import creation as creation_routes
from .routes import plugins as plugins_routes
from .routes import skills as skills_routes
from .routes import projects as projects_routes

DDL_PATH = Path(__file__).resolve().parent.parent / "runtime" / "schema_v29.sql"





def create_app(cfg: Config, data_dir: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    db_path = Path(data_dir) / "open_ai_canvas.db"
    conn = schema.open_workspace_db(db_path, DDL_PATH)
    app.state.db = conn
    app.state.data_dir = data_dir
    projects_domain._ensure_builtin_template(conn)
    workspace_domain.ensure_local_workspace(conn)
    prompts_domain.ensure_default_prompt_templates(conn)
    skills_domain.ensure_builtin_skills(conn)
    skills_domain.retire_external_skills(conn)
    skills_domain.ensure_skill_packages(conn, data_dir)
    conn.commit()
    uploads = uploads_domain.UploadService(conn, data_dir)
    app.state.uploads = uploads
    app.add_middleware(AuthMatrixMiddleware, data_dir=data_dir, launch_token=cfg.launch_token,
                       nonce=cfg.instance_nonce)
    support_recorder = supporttrace_domain.Recorder(data_dir)
    assistant_evidence_reader = assistant_diagnostics_domain.Reader(data_dir)
    app.state.support_trace = support_recorder

    @app.middleware("http")
    async def support_trace_middleware(request: Request, call_next):
        method = request.method
        path = request.url.path
        if method in ("GET", "HEAD", "OPTIONS") or "/diagnostics/" in path:
            return await call_next(request)
        try:
            user_id = resources_domain.require_user(conn)
        except Exception:
            return await call_next(request)
        if not user_id:
            return await call_next(request)
        import secrets as _secrets
        fields = {"UserID": user_id, "RequestID": "req-" + _secrets.token_hex(12)}
        name = "http.request"
        if path.startswith("/api/tasks"):
            fields["TaskID"] = request.path_params.get("id", "")
            name = "generation.request"
        elif path.startswith("/api/canvas-projects"):
            fields["CanvasID"] = request.path_params.get("id", "")
            name = "canvas.request"
        elif path.startswith("/api/assistant"):
            fields["TurnID"] = request.path_params.get("turn_id", "")
            name = "assistant.request"
        trace_id, _span_id, finish = support_recorder.start(name, fields)
        response = await call_next(request)
        finish(f"http_{response.status_code}" if response.status_code >= 400 else "")
        if trace_id:
            response.headers["X-Canvas-Trace-ID"] = trace_id
        return response

    ui_sessions = assistant_ui_session.UiSessionStore()
    assistant_clients = credentials.ClientRegistry(data_dir)

    def _assistant_guard(request: Request, require_write: bool):
        """内置助手请求守卫：本机同源 → 当前用户 → 身份 → 只读客户端写拦截。

        返回 (user_id, None) 或 (None, 拒绝响应)。拒绝信封无 data 键。
        """
        state = request.scope.get("state") or {}
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool(state.get("desktop_authenticated"))):
            return None, ops_fail(403, "内置助手入口只接受本机同源请求", "forbidden")
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return None, error_response(e)
        read_only, _identity, authed, reason = assistant_ui_session.resolve_capability(
            request.headers, user_id, data_dir, assistant_clients, ui_sessions)
        if not authed:
            return None, ops_fail(403, reason, "unauthenticated")
        if require_write and read_only:
            return None, ops_fail(403, "只读客户端不能通过内置助手发起写操作", "read_only_client")
        return user_id, None

    @app.exception_handler(404)
    async def _no_route(_request, _exc):
        return not_found()

    @app.exception_handler(405)
    async def _method_not_allowed(_request, _exc):
        return not_found()

    def _build_info():
        import os
        import platform
        return {"version": os.environ.get("OPENDESIGN_BUILD_VERSION", "dev"),
                "commit": os.environ.get("OPENDESIGN_BUILD_COMMIT", "unknown"),
                "buildTime": os.environ.get("OPENDESIGN_BUILD_TIME", "unknown"),
                "pythonVersion": f"python-{platform.python_version()}"}

    def _system_snapshot():
        # 系统状态快照：local 模式就绪态。
        # build/schema/activeWorkerTasks 属实现元数据；结构态供就绪探针判定。
        try:
            conn.execute("SELECT 1")
            database_ok = True
        except Exception:
            database_ok = False
        checks = {"database": database_ok, "runtime": True, "schema": True}
        ready = database_ok and checks["runtime"] and checks["schema"]
        return {"status": "ok" if ready else "unhealthy", "ready": ready, "started": True,
                "draining": False, "activeWorkerTasks": 0, "build": _build_info(),
                "schema": {"current": 1, "expected": 1, "ready": True}, "checks": checks}

    @app.get("/api/health/live")
    async def health_live():
        # 信封 + build 元数据。pythonVersion 键名与 status 接口保持一致，
        # 值回真实运行时标识（Python）；build 块属实现元数据。
        return ok({"status": "ok", "build": _build_info()})

    @app.get("/api/health/startup")
    async def health_startup():
        snap = _system_snapshot()
        if not snap["started"]:
            return ORJSONResponse({"code": 503, "data": snap, "msg": "服务仍在启动"}, status_code=503)
        return ok(snap)

    @app.get("/api/health/ready")
    async def health_ready():
        snap = _system_snapshot()
        if not snap["ready"]:
            return ORJSONResponse({"code": 503, "data": snap, "msg": "服务暂未就绪"}, status_code=503)
        return ok(snap)

    @app.get("/api/health")
    async def health_ready_alias():
        return await health_ready()

    @app.get("/api/system/version")
    async def system_version():
        snap = _system_snapshot()
        return ok({"build": snap["build"], "schema": snap["schema"]})

    @app.get("/health")
    async def sidecar_health():
        """父进程就绪探针。

        只回 nonce 的公开证明，**绝不回 nonce 本身**；父进程据此确认拉起的是自己的子进程。
        """
        return ORJSONResponse({"ok": True, "busy": False,
                               "instance": instance_nonce.instance_proof(cfg.instance_nonce)})

    @app.post("/__desktop/bridge")
    async def desktop_bridge(request: Request):
        """业务桥（Electron IPC 方法调用）：{method,args}→{ok,result,error}。

        鉴权由 AuthMatrixMiddleware protected() 承担（桌面 launch token + nonce）；
        不在 /api 命名空间，前端 JS 够不到，只有持 OS 对话框的壳经 sidecar.bridge 调用。
        """
        from ..domains import desktop_bridge as bridge_domain
        try:
            body = await request.json()
        except ValueError:
            return ORJSONResponse({"ok": False, "error": "请求体无效"})
        if not isinstance(body, dict):
            return ORJSONResponse({"ok": False, "error": "请求体无效"})
        # 下载/安装/检查是阻塞网络动作，必须在工作线程里跑；留在事件循环会冻结整台 sidecar。
        return ORJSONResponse(await run_in_threadpool(
            bridge_domain.dispatch, conn, data_dir, body.get("method") or "", body.get("args") or []))

    @app.get("/api/public/appearance")
    async def public_appearance():
        resp = ok({"appearance": appearance_domain.public(conn, data_dir)})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/public/appearance/assets/{slot}")
    async def public_appearance_asset(slot: str, request: Request):
        try:
            resource = appearance_domain.configured_resource(conn, slot)
            return resources_domain.serve_appearance_asset(
                conn, data_dir, resource, request.method,
                {k.lower(): v for k, v in request.headers.items()}, request.query_params)
        except AppError as e:
            return error_response(e)

    @app.get("/api/features")
    async def features_get():
        try:
            resources_domain.require_user(conn)
        except AppError as e:
            return error_response(e)
        return ok({"features": {**workspace_domain.FEATURE_DEFAULTS,
                                "configured": False, "updatedAt": workspace_domain.ZERO_TIME}})

    @app.get("/api/openapi.yaml")
    async def openapi_yaml():
        spec = (Path(__file__).resolve().parent / "openapi.yaml").read_bytes()
        return Response(content=spec, media_type="application/yaml; charset=utf-8")

    @app.get("/api/business/tools")
    async def business_tools(request: Request):
        # 业务工具发现：external principal（中间件已置 external_read_only）或本机 owner 凭据。
        state = request.scope.get("state") or {}
        if "external_read_only" in state:
            read_only = state["external_read_only"]
        else:
            if not assistant_ui_session.is_loopback_request(
                    request.headers.get("host", ""),
                    request.client.host if request.client else "",
                    request.headers.get("origin", ""),
                    bool(state.get("desktop_authenticated"))):
                return error_response(AppError(403, "只接受本机同源请求"))
            if not credentials.owner_token_matches(
                    data_dir, (request.headers.get("x-opendesign-owner") or "").strip()):
                return error_response(AppError(403, "该操作需要 owner 凭据"))
            read_only = False
        return ok({"tools": business_catalog_domain.CATALOG, "readOnly": read_only,
                   "authentication": "registered-client", "approval": "external-client"})

    @app.get("/api/media-upscale/capabilities")
    async def media_upscale_capabilities():
        try:
            resources_domain.require_user(conn)
            return ok(specialized_capabilities.media_upscale_capabilities(data_dir))
        except AppError as e:
            return error_response(e)

    @app.get("/api/video-subtitle-erase/capabilities")
    async def video_subtitle_erase_capabilities():
        try:
            resources_domain.require_user(conn)
            return ok(specialized_capabilities.video_subtitle_erase_capabilities(data_dir))
        except AppError as e:
            return error_response(e)

    async def _media_request_body(request):
        body = _capped_body(await request.body(), 1 << 20)
        if not body.strip():
            raise AppError(400, "请求体为空")
        try:
            req = json.loads(body)
        except ValueError:
            raise AppError(400, "请求体不是有效的 JSON")
        if not isinstance(req, dict):
            raise AppError(400, "请求体必须是 JSON 对象")
        return req

    def _desktop_write_gate(request, message):
        # requireTrustedDesktopWritePrincipal：X-Opendesign-Client 头存在但非有效 business principal → 403。
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, message, reason="forbidden"))
        return None

    @app.post("/api/media-upscale/estimate")
    async def media_upscale_estimate(request: Request):
        gated = _desktop_write_gate(request, "超分只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            req = await _media_request_body(request)
            return ok(await media_upscale_domain.estimate(conn, user_id, req, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/media-upscale/tasks")
    async def media_upscale_tasks(request: Request):
        gated = _desktop_write_gate(request, "超分只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            req = await _media_request_body(request)
            return ok(await media_upscale_domain.create(conn, user_id, req, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/media-upscale/tasks/{task_id}/recover")
    async def media_upscale_recover(task_id: str, request: Request):
        gated = _desktop_write_gate(request, "原任务恢复只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            return ok(await media_upscale_domain.recover(conn, user_id, task_id, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/video-subtitle-erase/estimate")
    async def video_subtitle_erase_estimate(request: Request):
        gated = _desktop_write_gate(request, "视频智能擦除只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            req = await _media_request_body(request)
            return ok(await video_subtitle_erase_domain.estimate(conn, user_id, req, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/video-subtitle-erase/tasks")
    async def video_subtitle_erase_tasks(request: Request):
        gated = _desktop_write_gate(request, "视频智能擦除只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            req = await _media_request_body(request)
            return ok(await video_subtitle_erase_domain.create(conn, user_id, req, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/video-subtitle-erase/tasks/{task_id}/recover")
    async def video_subtitle_erase_recover(task_id: str, request: Request):
        gated = _desktop_write_gate(request, "原任务恢复只能由当前桌面界面发起")
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            return ok(await video_subtitle_erase_domain.recover(conn, user_id, task_id, data_dir))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/workspace/bootstrap")
    async def workspace_bootstrap():
        try:
            return ok(workspace_domain.bootstrap(conn))
        except AppError as e:
            return error_response(e)

    @app.get("/api/workspace/model-config")
    async def model_config_get(request: Request):
        try:
            provider = modelconfig_domain.ProviderConfig(data_dir)
            effective, health = provider.load_effective()
            config = effective["config"]
            if "external_read_only" in request.scope.get("state", {}):
                config = modelconfig_external.mark_external_credential_state(
                    modelconfig_external.redact_external_config(config), config)
            return ok({"config": modelconfig_domain.redact_opendesign_config(config, False),
                       "revision": effective["revision"], "health": health, "source": "builtin+local"})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.put("/api/workspace/model-config")
    async def model_config_put(request: Request):
        try:
            body = await request.body()
            if len(body) > 2 << 20:
                return fail(400, "本地模型配置读取失败", reason="invalid_argument")
            try:
                envelope = json.loads(body)
            except ValueError:
                return fail(400, "本地模型配置格式错误", reason="invalid_argument")
            if not isinstance(envelope, dict):
                return fail(400, "本地模型配置格式错误", reason="invalid_argument")
            config = envelope.get("config")
            if "config" not in envelope or config is None:
                padded = re.search(rb'"config"\s*:\s*(null\s*)', body)
                if not (config is None and "config" in envelope and padded and padded.group(1) != b"null"):
                    return fail(400, "本地模型配置格式错误", reason="invalid_argument")
            expected = envelope.get("expectedRevision")
            if "expectedRevision" in envelope and expected is not None \
                    and (isinstance(expected, bool) or not isinstance(expected, int)):
                return fail(400, "本地模型配置格式错误", reason="invalid_argument")
            external = "external_read_only" in request.scope.get("state", {})
            if external and expected is None:
                return fail(400, "修改模型配置需要 expectedRevision", reason="invalid_argument")
            provider = modelconfig_domain.ProviderConfig(data_dir)
            preserved = modelconfig_domain.preserve_managed_model_config(config, provider, external)
            payload = canonical_json(preserved)
            if expected is not None:
                try:
                    revision = provider.save_revision(payload, expected)
                except modelconfig_domain.RevisionConflict as e:
                    return fail(409, str(e), reason="conflict")
                return ok({"saved": True, "revision": revision})
            provider.save(payload)
            return ok({"saved": True})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/workspace/model-config/capability")
    async def model_config_capability(request: Request):
        try:
            body = await request.body()
            if len(body) > 512 << 10:
                return fail(400, "模型能力草稿读取失败", reason="invalid_argument")
            try:
                draft = json.loads(body)
            except ValueError:
                return fail(400, "模型能力草稿格式错误", reason="invalid_argument")
            if not isinstance(draft, dict):
                return fail(400, "模型能力草稿格式错误", reason="invalid_argument")
            result = modelcatalog_domain.normalize_model_capability_draft(draft)
            return ok(modelcatalog_domain.capability_response(result))
        except modelcatalog_domain.CapabilityError as e:
            return fail(400, str(e), reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _curated_items(raw):
        if not raw:
            return []
        try:
            payload = json.loads(raw)
        except ValueError:
            return []
        items = []
        for entry in payload.get("plugins") or []:
            items.append({"id": entry.get("id") or plugins_catalog_domain.package_id_from_name(entry.get("packageName", "")),
                          "name": entry.get("name", ""), "packageName": entry.get("packageName", ""),
                          "version": entry.get("version", ""), "description": entry.get("description", ""),
                          "official": True})
        return items


    async def _eagle_gate(request: Request):
        user_id = resources_domain.require_user(conn)
        plugins_runtime_domain.require_enabled_any_plugin(
            conn, user_id, [plugins_runtime_domain.EAGLE_ASSET_CONNECTOR, plugins_runtime_domain.EAGLE_ASSET_CONNECTOR_LEGACY], data_dir)
        return user_id

    async def eagle_library(request: Request):
        try:
            await _eagle_gate(request)
            library = eagle_bridge_domain.EagleClient().library(request.query_params.get("baseUrl", ""))
            library["libraryPath"] = ""
            return ok({"library": library})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    async def eagle_items(request: Request):
        try:
            await _eagle_gate(request)
            q = request.query_params
            query = {"limit": _safe_int(q.get("limit"), 60), "offset": _safe_int(q.get("offset"), 0),
                     "folderId": q.get("folderId", ""), "keyword": q.get("keyword", "")}
            items = eagle_bridge_domain.EagleClient().items(q.get("baseUrl", ""), query)
            return ok({"items": items})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    async def eagle_item_file(request: Request, itemId: str):
        try:
            await _eagle_gate(request)
            file = eagle_bridge_domain.EagleClient().open_file(request.query_params.get("baseUrl", ""), itemId)
            return FileResponse(file["path"], media_type=file["mimeType"], filename=file["name"],
                                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    async def eagle_item_thumbnail(request: Request, itemId: str):
        try:
            await _eagle_gate(request)
            file = eagle_bridge_domain.EagleClient().open_thumbnail(request.query_params.get("baseUrl", ""), itemId)
            return FileResponse(file["path"], media_type=file["mimeType"],
                                headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff"})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    async def eagle_add_item(request: Request):
        try:
            await _eagle_gate(request)
            data = await request.body()
            if len(data) > 160 << 20:
                return fail(400, "request body too large", reason="invalid_argument")
            body = json.loads(data) if data else {}
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            item = eagle_bridge_domain.EagleClient().add_item(request.query_params.get("baseUrl", ""), body)
            return ok({"item": item})
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    async def eagle_create_folder(request: Request):
        try:
            await _eagle_gate(request)
            data = await request.body()
            if len(data) > 16 << 10:
                return fail(400, "request body too large", reason="invalid_argument")
            body = json.loads(data) if data else {}
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            result = eagle_bridge_domain.EagleClient().create_folder(
                request.query_params.get("baseUrl", ""), body.get("name", ""), body.get("parentId", ""))
            return ok(result)
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _safe_int(value, fallback):
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    for _prefix in ("eagle", "eagle-asset-connector", "opendesign-plugin-eagle-asset-connector"):
        app.add_api_route(f"/api/plugins/{_prefix}/library", eagle_library, methods=["GET"])
        app.add_api_route(f"/api/plugins/{_prefix}/items", eagle_items, methods=["GET"])
        app.add_api_route(f"/api/plugins/{_prefix}/items/{{itemId}}/file", eagle_item_file, methods=["GET"])
        app.add_api_route(f"/api/plugins/{_prefix}/items/{{itemId}}/thumbnail", eagle_item_thumbnail, methods=["GET"])
        app.add_api_route(f"/api/plugins/{_prefix}/items", eagle_add_item, methods=["POST"])
        app.add_api_route(f"/api/plugins/{_prefix}/folders", eagle_create_folder, methods=["POST"])

    @app.api_route("/api/ai/custom", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT", "TRACE"])
    async def ai_custom(request: Request):
        import httpx
        try:
            user_id = resources_domain.require_user(conn)
            body = await request.body()
            headers = {k.lower(): v for k, v in request.headers.items()}
            resp, client, api_key, response_limit, allow_binary = await custom_proxy_domain.proxy_custom_relay(
                request.method, headers, body, user_id)
        except AppError as e:
            return error_response(e)
        except httpx.ConnectError:
            return fail(502, "自定义渠道上游连接失败", reason="bad_gateway")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
        media_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if media_type == "text/event-stream" and 200 <= resp.status_code < 300:
            async def relay_stream():
                redactor = custom_proxy_domain.RelayStreamRedactor(api_key)
                try:
                    async for chunk in resp.aiter_bytes():
                        out = redactor.push(chunk, False)
                        if out:
                            yield out
                    tail = redactor.push(b"", True)
                    if tail:
                        yield tail
                finally:
                    await resp.aclose()
                    await client.aclose()
            return StreamingResponse(relay_stream(), media_type="text/event-stream; charset=utf-8",
                                     headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                              "X-Accel-Buffering": "no"})
        try:
            await resp.aread()
            status, hdrs, body_out = custom_proxy_domain.project_relay_response(resp, api_key, response_limit, allow_binary)
            return Response(content=body_out, status_code=status, headers=hdrs)
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(502, "自定义渠道上游连接失败", reason="bad_gateway")
        finally:
            await resp.aclose()
            await client.aclose()

    def _read_local_model_config():
        try:
            document = modelconfig_domain.ProviderConfig(data_dir)._load_primary_document()
        except Exception:
            return None
        return document.get("config")

    @app.post("/api/ai/request-urls")
    async def ai_request_urls(request: Request):
        try:
            resources_domain.require_user(conn)
            try:
                payload = json.loads(await request.body())
            except Exception:
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            if not isinstance(payload, dict):
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            protocols = payload.get("protocols") or []
            if not isinstance(protocols, list) or len(protocols) > 32:
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            return ok(channel_catalog_domain.channel_request_urls(
                payload.get("baseUrl") or "", payload.get("apiFormat") or "", protocols))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/ai/models")
    async def ai_models(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("channel-models:" + user_id, 30)
            try:
                payload = json.loads(await request.body())
            except Exception:
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            if not isinstance(payload, dict):
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            headers = payload.get("headers") or []
            if not isinstance(headers, list):
                raise AppError(400, "模型渠道参数格式错误", reason="invalid_argument")
            channel_catalog_domain.resolve_channel_models_request(payload, _read_local_model_config)
            normalized = outbound_domain.normalize_outbound_headers(headers)
            base_url, api_key, api_format = channel_catalog_domain.validate_catalog_request(
                payload.get("baseUrl"), payload.get("apiKey"), payload.get("apiFormat"))
            data = await channel_catalog_domain.fetch_channel_model_catalog_bytes(
                base_url, api_format, api_key, normalized)
            models = channel_catalog_domain.load_channel_model_catalog(data, api_format)
            return ok({"models": models})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/ai/modelscope/verify")
    async def ai_modelscope_verify(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("modelscope-verify:" + user_id, 20)
            try:
                payload = json.loads(await request.body())
            except Exception:
                raise AppError(400, "访问令牌参数格式错误", reason="invalid_argument")
            if not isinstance(payload, dict):
                raise AppError(400, "访问令牌参数格式错误", reason="invalid_argument")
            token = modelscope_account_domain.normalize_token(payload.get("token"))
            account = await modelscope_account_domain.verify_modelscope_token(token)
            return ok({"username": account["username"], "avatarUrl": account["avatarUrl"]})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _assistant_canvas_guard(user_id, canvas_id):
        """校验画布归属：canvasId 为空返回 400，不属于当前用户返回 404。"""
        if not (canvas_id or "").strip():
            return error_response(AppError(400, "canvasId 必填"))
        try:
            if canvas_projects._canvas_row(conn, user_id, canvas_id) is None:
                return error_response(AppError(404, "画布不存在或不属于当前工作区"))
        except projects_domain.NotFound:
            return error_response(AppError(404, "画布不存在或不属于当前工作区"))
        return None

    def _assistant_host_rejected(err):
        """宿主侧拒绝经代理改写为 {code,reason,msg}。"""
        return error_response(AppError(err.status, err.message or "内置创作助手宿主拒绝了该请求",
                                       reason=err.reason))

    def _assistant_host_json_rejected(err):
        """sessions/history 族经 hostJSON 转发：非 2xx 一律固定 msg、无 data 键。"""
        return ops_fail(err.status, "内置创作助手宿主拒绝了该请求", err.reason)


    async def _skill_json_body(request, message):
        try:
            body = await request.json()
        except Exception as e:
            raise AppError(400, message) from e
        if not isinstance(body, dict):
            raise AppError(400, message)
        return body

    def _creation_command(body):
        if not body.strip():
            raise AppError(400, "请求体为空")
        try:
            cmd = json.loads(body)
        except ValueError:
            raise AppError(400, "请求体不是有效的 JSON")
        if not isinstance(cmd, dict):
            raise AppError(400, "请求体无法解析为生成命令所需结构")
        # proposal/document 是 json.RawMessage：哈希须用原始字节紧凑化（保留键序），不能用解析后重排。
        try:
            raw = object_entries(body.decode("utf-8"))
        except ValueError:
            raw = {}
        cmd["_raw_proposal"] = raw.get("proposal")
        cmd["_raw_document"] = raw.get("document")
        return cmd

    def _creation_write_gate(request):
        # requireTrustedDesktopWritePrincipal：server profile DesktopTrust=nil → 无操作；
        # X-Opendesign-Client 头存在但非有效 business principal → 403（desktop-token 矩阵随 Python 单测）。
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "创作操作只能由当前桌面界面完成", reason="forbidden"))
        return None

    async def _creation_change(run_id, request, action):
        gated = _creation_write_gate(request)
        if gated is not None:
            return gated
        try:
            user_id = resources_domain.require_user(conn)
            cmd = _creation_command(_capped_body(await request.body(), 68 << 20))
            return ok(creation_runs.change_run(conn, user_id, run_id, action, cmd))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _workflow_write_gate(request):
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "工作流只能由当前桌面界面创建和运行", reason="forbidden"))
        return None

    @app.post("/api/timeline/render-plan")
    async def timeline_render_plan_route(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("timeline-plan:" + user_id, 999999)
            body = _capped_body(await request.body(), 64 << 20)
            if not body.strip():
                raise AppError(400, "请求体为空")
            try:
                req = json.loads(body)
            except ValueError:
                raise AppError(400, "请求体不是有效的 JSON")
            if not isinstance(req, dict):
                raise AppError(400, "请求体无法解析为时间线渲染计划所需结构")
            return ok(timeline_render_plan.compile_plan(req.get("timeline"), req.get("sources"), req.get("options")))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/timeline/renders")
    async def timeline_renders_create(request: Request):
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "时间线渲染只能由当前桌面界面创建", reason="forbidden"))
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("timeline-render:" + user_id, 999999)
            body = _capped_body(await request.body(), 64 << 20)
            req = json.loads(body) if body.strip() else {}
            if not isinstance(req, dict):
                raise AppError(400, "请求体无法解析为时间线渲染任务所需结构")
            trace = (request.headers.get("x-canvas-trace-id") or "").strip()
            return ok(timeline_tasks.create_render_task(conn, user_id, req, trace, "req-" + secrets.token_hex(12)))
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "请求体不是有效的 JSON", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/timeline/transcriptions")
    async def timeline_transcriptions_create(request: Request):
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "字幕转写只能由当前桌面界面创建", reason="forbidden"))
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("timeline-ts:" + user_id, 999999)
            body = _capped_body(await request.body(), 1 << 20)
            req = json.loads(body) if body.strip() else {}
            if not isinstance(req, dict):
                raise AppError(400, "请求体无法解析为转写任务所需结构")
            trace = (request.headers.get("x-canvas-trace-id") or "").strip()
            return ok(timeline_tasks.create_transcription_task(conn, user_id, req, trace, "req-" + secrets.token_hex(12)))
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "请求体不是有效的 JSON", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/depth-captures")
    async def depth_captures_create(request: Request):
        if (request.headers.get("x-opendesign-client") or "").strip():
            return error_response(AppError(403, "深度捕捉只能由当前桌面界面创建", reason="forbidden"))
        try:
            user_id = resources_domain.require_user(conn)
            uploads.check_rate("depth-capture:" + user_id, 999999)
            body = _capped_body(await request.body(), 1 << 20)
            req = json.loads(body) if body.strip() else {}
            if not isinstance(req, dict):
                raise AppError(400, "请求体无法解析为深度采集任务所需结构")
            trace = (request.headers.get("x-canvas-trace-id") or "").strip()
            return ok(depth_captures.create_depth_capture_task(conn, user_id, req, trace, "req-" + secrets.token_hex(12)))
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "请求体不是有效的 JSON", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/settings/prompt-templates")
    async def prompt_preferences():
        return ok({"preferences": prompts_domain.preferences(conn)})

    @app.patch("/api/settings/prompt-templates/{operation}")
    async def patch_prompt(operation: str, request: Request):
        body = await request.body()
        if len(body) > 64 << 10:
            return error_response(AppError(400, "http: request body too large"))
        try:
            req = json.loads(body)
        except json.JSONDecodeError:
            return error_response(AppError(400, "请求体不是有效的 JSON"))
        try:
            customization = prompts_domain.update_customization(
                conn, operation, req.get("mode"), req.get("content"))
        except AppError as e:
            return error_response(e)
        return ok({"customization": customization})

    @app.delete("/api/settings/prompt-templates/{operation}")
    async def delete_prompt(operation: str):
        try:
            prompts_domain.reset_customization(conn, operation)
        except AppError as e:
            return error_response(e)
        return ok({"ok": True})

    # ---- 项目身份域（B4c-2）：NotFound 按路由投影为 404/500 ----

    def _project_fail(exc, not_found_404):
        if isinstance(exc, projects_domain.NotFound):
            if not_found_404:
                return fail(404, "record not found", reason="not_found")
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
        if isinstance(exc, AppError):
            return error_response(exc)
        return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _positive_query_int(value, fallback):
        if value is None or value == "":
            return fallback
        parsed = uploads_domain._atoi(value)
        if parsed is None or parsed < 1:
            raise AppError(400, "query parameter must be a positive integer")
        return parsed

    def _capped_body(body, limit):
        if len(body) > limit:
            raise AppError(400, "http: request body too large")
        return body






    @app.get("/api/voice-profiles")
    async def voice_profiles_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"profiles": projects_domain.list_voice_profiles(conn, user_id)})
        except Exception as e:
            return _project_fail(e, False)

    def _ops_auth(request: Request):
        """操作层鉴权：本机门 → 用户 → 解析调用者身份 → 助手作用域。
        返回 (user_id, caller, client_label, turn_id, None) 或 (None, None, "", "", 拒绝响应)。"""
        if not assistant_ui_session.is_loopback_request(
                request.headers.get("host", ""),
                request.client.host if request.client else "",
                request.headers.get("origin", ""),
                bool((request.scope.get("state") or {}).get("desktop_authenticated"))):
            return None, None, "", "", error_response(AppError(403, "操作层只接受本机请求"))
        try:
            user_id = resources_domain.require_user(conn)
        except AppError as e:
            return None, None, "", "", error_response(e)
        headers = request.headers
        host_call = credentials.host_token_matches(data_dir, headers.get("x-opendesign-agent-token") or "")
        client_id = (headers.get("x-opendesign-client") or "").strip()
        from ..domains.operations.identity import assistant_caller, external_caller
        if host_call:
            caller = assistant_caller(None)
            caller.client_label = "assistant-host"
            client_label = "assistant-host"
        elif client_id:
            bearer = (headers.get("authorization") or "").removeprefix("Bearer ").strip()
            reg = assistant_clients.lookup(client_id, bearer)
            if not reg:
                return None, None, "", "", error_response(AppError(403, "未登记或凭据无效的 Agent 客户端"))
            caller = external_caller(reg.get("mode") == "read-only")
            caller.client_id = reg.get("id") or ""
            caller.client_label = reg.get("label") or ""
            caller.approval_mode = reg.get("approvalMode") or "caller"
            client_label = reg.get("label") or ""
        elif credentials.owner_token_matches(data_dir, (headers.get("x-opendesign-owner") or "").strip()):
            caller = manual_caller()
            caller.client_label = "owner"
            client_label = "owner"
        elif (request.scope.get("state") or {}).get("desktop_authenticated"):
            caller = manual_caller()
            caller.client_label = "desktop-ui"
            client_label = "desktop-ui"
        else:
            return None, None, "", "", error_response(AppError(
                403, "缺少可信身份：需要已登记的客户端凭据、owner 凭据或受信任的桌面界面"))
        turn_header = (headers.get("x-opendesign-agent-turn") or "").strip()
        turn_id = ""
        if not host_call:
            if turn_header:
                return None, None, "", "", error_response(AppError(403, "回合归属只能由内置助手宿主出示"))
        elif not turn_header:
            caller.scope = {"permissionMode": "full-access"}
        else:
            from ..domains.assistant import turns
            if not assistant_turns.normalize_turn_id(turn_header):
                return None, None, "", "", error_response(AppError(403, "回合标识非法"))
            scope = assistant_turns.scope_for_host(conn, user_id, turn_header)
            if scope is None:
                return None, None, "", "", error_response(AppError(403, "这一轮对话不存在、不属于当前工作区或已经结束"))
            caller.scope = scope
            turn_id = turn_header
        if caller.scope and caller.scope.get("permissionMode") == "read-only":
            caller.read_only = True
        return user_id, caller, client_label, turn_id, None


    @app.get("/api/agent-clients")
    async def agent_clients_list(request: Request):
        bad = agent_clients.desktop_ui_trust(request, data_dir)
        if bad is not None:
            return bad
        cli_path, cli_available = agent_clients.bundled_cli_path()
        return ok({"clients": agent_clients.client_views(assistant_clients.list_live()),
                   "cli": {"path": cli_path, "available": cli_available,
                           "installCommand": "" if not cli_available else f"ln -sf '{cli_path}' /usr/local/bin/opendesign"}})

    @app.post("/api/agent-clients")
    async def agent_clients_register(request: Request):
        bad = agent_clients.desktop_ui_trust(request, data_dir)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            return error_response(AppError(400, "请求体无效"))
        if not isinstance(body, dict):
            return error_response(AppError(400, "请求体无效"))
        _cli_path, cli_available = agent_clients.bundled_cli_path()
        if not cli_available:
            return ops_fail(412, "安装文件不完整，无法连接外部工具。请重新下载并完整解压 OpenDesign。", "cli_unavailable")
        try:
            reg, token = assistant_clients.register(
                body.get("kind") or "", body.get("label") or "",
                (body.get("mode") or "").strip(), body.get("approvalMode") or "")
        except credentials.ClientRegisterError as e:
            return ops_fail(e.status, e.message, e.reason)
        return ok({"client": agent_clients.client_view(reg), "token": token})

    @app.delete("/api/agent-clients/{client_id}")
    async def agent_clients_revoke(client_id: str, request: Request):
        bad = agent_clients.desktop_ui_trust(request, data_dir)
        if bad is not None:
            return bad
        try:
            assistant_clients.revoke(client_id)
        except credentials.ClientRegisterError as e:
            return ops_fail(e.status, e.message, e.reason)
        return ok({"revoked": True})

    @app.get("/api/style-profiles")
    async def style_profiles_list():
        try:
            user_id = resources_domain.require_user(conn)
            return ok({"profiles": style_profiles.list_style_profiles(conn, user_id)})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/style-profiles")
    async def style_profile_create(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 320 << 10),
                {"profileJson": "string"})
            return ok({"profile": style_profiles.create_style_profile(conn, user_id, req["profileJson"])})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.patch("/api/style-profiles/{profile_id}")
    async def style_profile_update(profile_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                _capped_body(await request.body(), 320 << 10),
                {"profileJson": "string"})
            return ok({"profile": style_profiles.update_style_profile(
                conn, user_id, profile_id, req["profileJson"])})
        except Exception as e:
            return _project_fail(e, True)

    @app.patch("/api/style-profiles/{profile_id}/favorite")
    async def style_profile_favorite(profile_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = library_domain.bind_struct(
                await request.body(), {"favorite": "bool"})
            style_profiles.set_style_profile_favorite(conn, user_id, profile_id, req["favorite"])
            return ok({"id": profile_id, "favorite": req["favorite"]})
        except Exception as e:
            return _project_fail(e, True)

    @app.post("/api/style-profiles/{profile_id}/use")
    async def style_profile_use(profile_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            style_profiles.touch_style_profile(conn, user_id, profile_id)
            return ok({"id": profile_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.delete("/api/style-profiles/{profile_id}")
    async def style_profile_delete(profile_id: str):
        try:
            user_id = resources_domain.require_user(conn)
            style_profiles.delete_style_profile(conn, user_id, profile_id)
            return ok({"id": profile_id})
        except Exception as e:
            return _project_fail(e, True)

    @app.get("/api/user-data/snapshot")
    async def user_data_snapshot():
        try:
            user_id = resources_domain.require_user(conn)
            return ok(library_domain.user_data_snapshot(conn, user_id))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    def _diagnostics_request(body):
        try:
            req = json.loads(body) if body.strip() else {}
        except ValueError:
            raise AppError(400, "请求体不是有效的 JSON")
        if not isinstance(req, dict):
            raise AppError(400, "请求体无法解析为诊断导出所需结构")
        return req

    def _diagnostics_brand():
        try:
            appearance = appearance_domain.public(conn, data_dir)
            return appearance.get("brandName") or "openDesign", appearance.get("brandSlug") or "opendesign"
        except Exception:
            return "openDesign", "opendesign"

    def _collect_diagnostics(user_id, req):
        return diagnostics_collect_domain.collect(
            conn, user_id, req, data_dir,
            read_local_config=_read_local_model_config,
            trace_source=support_recorder, assistant_evidence=assistant_evidence_reader)

    @app.post("/api/diagnostics/environment")
    async def diagnostics_environment(request: Request):
        try:
            resources_domain.require_user(conn)
            req = _diagnostics_request(_capped_body(await request.body(), 1024))
            report = diagnostics_environment_domain.inspect(data_dir, bool(req.get("repair")))
            resp = ok(report)
            resp.headers["Cache-Control"] = "private, no-store"
            return resp
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/diagnostics/preview")
    async def diagnostics_preview(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = _diagnostics_request(_capped_body(await request.body(), 4 << 20))
            collected = _collect_diagnostics(user_id, req)
            return ok(diagnostics_export_domain.preview(collected))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/diagnostics/export")
    async def diagnostics_export(request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            req = _diagnostics_request(_capped_body(await request.body(), 4 << 20))
            collected = _collect_diagnostics(user_id, req)
            brand_name, brand_slug = _diagnostics_brand()
            bundle = diagnostics_export_domain.export_bundle(collected, brand_name=brand_name, brand_slug=brand_slug)
            return Response(content=bundle["data"], media_type="application/zip",
                            headers=diagnostics_export_domain.export_headers(bundle))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    ctx = types.SimpleNamespace(_curated_items=_curated_items, conn=conn, data_dir=data_dir)
    plugins_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_assistant_canvas_guard=_assistant_canvas_guard, _assistant_guard=_assistant_guard, _assistant_host_json_rejected=_assistant_host_json_rejected, conn=conn, data_dir=data_dir, ui_sessions=ui_sessions)
    assistant_routes.register(app, ctx)
    codex_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_assistant_guard=_assistant_guard, conn=conn, data_dir=data_dir)
    assistant_agents_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_assistant_guard=_assistant_guard, _assistant_canvas_guard=_assistant_canvas_guard, conn=conn, data_dir=data_dir)
    assistant_memory_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, _skill_json_body=_skill_json_body, conn=conn, data_dir=data_dir)
    skills_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, _creation_command=_creation_command, _positive_query_int=_positive_query_int, _project_fail=_project_fail, _workflow_write_gate=_workflow_write_gate, conn=conn, data_dir=data_dir, db_path=db_path, uploads=uploads)
    canvas_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, conn=conn, data_dir=data_dir, uploads=uploads)
    resources_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, conn=conn, data_dir=data_dir, db_path=db_path, uploads=uploads)
    tasks_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, _creation_change=_creation_change, _creation_command=_creation_command, _creation_write_gate=_creation_write_gate, conn=conn, data_dir=data_dir)
    creation_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, _positive_query_int=_positive_query_int, _project_fail=_project_fail, conn=conn)
    projects_routes.register(app, ctx)
    ctx = types.SimpleNamespace(_capped_body=_capped_body, _ops_auth=_ops_auth, assistant_clients=assistant_clients, conn=conn, data_dir=data_dir, uploads=uploads)
    ops_routes.register(app, ctx)
    return app