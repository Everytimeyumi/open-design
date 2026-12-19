"""app.py 拆分（架构清理 S4）：plugins 域路由，逐字移动自 create_app 闭包。"""
from ...domains import resources as resources_domain
from ...domains import uploads as uploads_domain
from ...domains.plugins import catalog as plugins_catalog_domain
from ...domains.plugins import fetch as plugins_fetch_domain
from ...domains.plugins import install as plugins_install_domain
from ...domains.plugins import market as plugins_market_domain
from ...domains.plugins import registry as plugins_registry_domain
from ...domains.plugins import runtime as plugins_runtime_domain
from ...kernel.errors import AppError
from ...kernel.errors import error_response
from ..serialization import fail
from ..serialization import ok
from fastapi import Request
from fastapi import Response
from fastapi.responses import FileResponse


def register(app, ctx):
    # 闭包状态与 create_app helper 经 ctx 解包，路由体保持逐字。
    _curated_items = ctx._curated_items
    conn = ctx.conn
    data_dir = ctx.data_dir


    @app.get("/api/plugins/catalog")
    async def plugins_catalog(request: Request):
        try:
            scope = request.query_params.get("scope", "user.custom-channel").strip()
            capability = request.query_params.get("capability", "").strip()
            plugins = plugins_catalog_domain.load_bundled_plugins()
            return ok({"providers": plugins_catalog_domain.provider_catalog(plugins, scope, capability, False)})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/packages/enabled")
    async def plugins_packages_enabled():
        try:
            plugins = plugins_catalog_domain.load_bundled_plugins()
            return ok({"packages": plugins_catalog_domain.enabled_packages(plugins)})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/status")
    async def plugins_status():
        try:
            plugins = plugins_catalog_domain.load_bundled_plugins()
            return ok({"states": plugins_catalog_domain.states_for_user(plugins, True)})
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    # ---- Batch D：插件管理/市场/eagle 桥接（Python 权威，功能+mock 验证）----
    @app.get("/api/plugins/{plugin_id}/files/{file_path:path}")
    async def plugins_package_file(plugin_id: str, file_path: str):
        try:
            items = plugins_runtime_domain.load_plugins(conn, data_dir)
            plugin = next((p for p in items if p["metadata"].get("id") == plugin_id), None)
            if plugin is None or plugin.get("status") == "error":
                return fail(403, "插件包不可用，拒绝访问")
            record = plugins_registry_domain.registry_record(conn, plugin_id)
            pkg_dir = (record or {}).get("packageDir") or ""
            abs_path, content_type = plugins_install_domain.resolve_package_file(pkg_dir, plugin_id, file_path)
            return FileResponse(abs_path, media_type=content_type,
                                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins/{plugin_id}/load-error")
    async def plugins_load_error(plugin_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            plugin = plugins_runtime_domain.set_load_error(conn, plugin_id, body.get("error", ""), body.get("stage", ""))
            return ok({"plugin": plugin})
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins")
    async def plugins_list(request: Request):
        try:
            user_id = plugins_runtime_domain.require_plugin_center_access(conn)
            items = plugins_runtime_domain.load_plugins(conn, data_dir)
            states = plugins_runtime_domain.states_for_user(conn, user_id, items)
            return ok({"plugins": items, "states": states})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/market/search")
    async def plugins_market_search(request: Request):
        try:
            plugins_runtime_domain.require_plugin_center_access(conn)
            registry = request.query_params.get("registry", "")
            client = plugins_market_domain.MarketClient()
            installed = {p["metadata"]["id"]: p.get("status", "enabled") for p in plugins_runtime_domain.load_plugins(conn, data_dir)}
            items = client.search_npm(request.query_params.get("q", ""), registry, installed)
            return ok({"items": items})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/market/curated")
    async def plugins_market_curated(request: Request):
        try:
            plugins_runtime_domain.require_plugin_center_access(conn)
            registry = request.query_params.get("registry", "")
            client = plugins_market_domain.MarketClient()
            raw = client.curated_raw(registry)
            items = _curated_items(raw)
            return ok({"items": items})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/updates")
    async def plugins_updates(request: Request):
        try:
            plugins_runtime_domain.require_plugin_center_access(conn)
            registry = request.query_params.get("registry", "")
            client = plugins_market_domain.MarketClient()
            records, _ = plugins_registry_domain.load_registry(conn)
            installed = [{"id": r.get("id"), "version": (r.get("manifest") or {}).get("metadata", {}).get("version", ""),
                          "packageSpec": r.get("packageSpec", ""), "source": r.get("source", "")} for r in records]
            raw = client.curated_raw(registry)
            return ok(client.check_updates(installed, registry, raw))
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/market/readme")
    async def plugins_market_readme(request: Request):
        try:
            plugins_runtime_domain.require_plugin_center_access(conn)
            registry = request.query_params.get("registry", "")
            plugin_id = request.query_params.get("id", "")
            client = plugins_market_domain.MarketClient()
            summary = client.npm_summary(plugin_id, registry)
            readme = None
            if summary:
                for url in plugins_market_domain.expand_readme_mirror_urls("", summary.get("repository", ""), registry):
                    readme = client.readme_text(url)
                    if readme:
                        break
            return ok({"readme": readme or ""})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins/install")
    async def plugins_install_package(request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            body = await request.json()
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            plugin = plugins_fetch_domain.install_package(conn, data_dir, user_id, body.get("source", ""), body.get("registry", ""))
            return ok({"plugin": plugin})
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins/{plugin_id}/update")
    async def plugins_update_package(plugin_id: str, request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            body = await request.json()
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            plugin = plugins_fetch_domain.update_package(conn, data_dir, user_id, plugin_id, body.get("registry", ""))
            return ok({"plugin": plugin})
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins")
    async def plugins_upload(request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            content_type = (request.headers.get("content-type") or "").lower()
            file_name = ""
            if content_type.startswith("multipart/form-data"):
                form = await request.form()
                upload = form.get("file")
                if upload is None or not hasattr(upload, "read"):
                    return fail(400, "missing file", reason="invalid_argument")
                file_name = getattr(upload, "filename", "") or ""
                data = await upload.read()
                registry = form.get("registry", "")
            else:
                data = await request.body()
                registry = request.query_params.get("registry", "")
            if len(data) > plugins_install_domain.PLUGIN_PACKAGE_MAX_BYTES:
                return fail(400, "plugin package exceeds size limit", reason="plugin_package_invalid")
            if file_name.lower().strip().endswith(".tgz"):
                plugin = plugins_fetch_domain.install_package_archive(conn, data_dir, user_id, data, registry)
            else:
                installed = plugins_install_domain.install_plugin(conn, data_dir, user_id, data, file_name)
                manifest = installed.get("manifest") or {}
                plugin = {"metadata": manifest.get("metadata") or {}, "contributes": manifest.get("contributes") or {},
                          "status": installed.get("status", "enabled"), "error": "", "retention": None,
                          "packageDir": installed.get("packageDir", ""), "client": manifest.get("client", ""),
                          "skillDirs": [], "configuration": manifest.get("configuration") or {},
                          "source": installed.get("source", "uploaded")}
                plugin["management"] = plugins_catalog_domain._management(plugin["metadata"].get("id", ""), "uploaded")
            return ok({"plugin": plugin})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.get("/api/plugins/{plugin_id}/package")
    async def plugins_package(plugin_id: str, request: Request):
        try:
            user_id = plugins_runtime_domain.require_plugin_center_access(conn)
            items = plugins_runtime_domain.load_plugins(conn, data_dir)
            if not any(p["metadata"].get("id") == plugin_id for p in items):
                return fail(403, "无权访问该插件包")
            data = plugins_registry_domain.package_bytes(conn, data_dir, plugin_id)
            record = plugins_registry_domain.registry_record(conn, plugin_id)
            file_name = (record or {}).get("fileName") or (plugin_id + ".zip")
            return Response(content=data, media_type="application/zip", headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="{file_name.replace(chr(34), "")}"'})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins/{plugin_id}/enable")
    async def plugins_enable(plugin_id: str, request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            state = plugins_runtime_domain.set_platform_availability(conn, user_id, plugin_id, True, data_dir)
            return ok({"state": state})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.post("/api/plugins/{plugin_id}/disable")
    async def plugins_disable(plugin_id: str, request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            state = plugins_runtime_domain.set_platform_availability(conn, user_id, plugin_id, False, data_dir)
            return ok({"state": state})
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.put("/api/plugins/{plugin_id}/activation")
    async def plugins_activation(plugin_id: str, request: Request):
        try:
            user_id = resources_domain.require_user(conn)
            body = await request.json()
            if not isinstance(body, dict):
                return fail(400, "invalid request body", reason="invalid_argument")
            state = plugins_runtime_domain.set_user_enabled(conn, user_id, plugin_id, bool(body.get("enabled")), data_dir)
            return ok({"state": state})
        except AppError as e:
            return error_response(e)
        except ValueError:
            return fail(400, "invalid request body", reason="invalid_argument")
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")

    @app.delete("/api/plugins/{plugin_id}")
    async def plugins_delete(plugin_id: str, request: Request):
        try:
            user_id = plugins_runtime_domain.require_admin(conn)
            record = plugins_registry_domain.registry_record(conn, plugin_id)
            if record is not None and (record.get("packagePath") or "").strip():
                plugins_registry_domain.validate_package_reference(record)
            result = plugins_install_domain.uninstall(conn, data_dir, user_id, plugin_id)
            return ok(result)
        except AppError as e:
            return error_response(e)
        except Exception:
            return fail(500, uploads_domain.INTERNAL_MSG, reason="internal")
