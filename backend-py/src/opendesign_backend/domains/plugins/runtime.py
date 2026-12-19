"""插件运行时视图 + 管理态（列表视图、用户态查询/启用、平台可用性、加载错误记录、
必需插件检查与门禁）。

bundled 内置插件 + registry 安装记录合并成视图；平台/用户启用态从 v29 持久表叠加。
本地工作区单用户恒为 admin；pluginCenter 特性默认开。门禁规则：
enable/disable/delete/install/update=admin；activation=user；eagle=enabled-plugin。
"""
from ...kernel.errors import AppError
from ..plugins import catalog as plugins_catalog

from ..plugins import registry as plugins_registry
EAGLE_ASSET_CONNECTOR = "eagle-asset-connector"
EAGLE_ASSET_CONNECTOR_LEGACY = "opendesign-plugin-eagle-asset-connector"


def _view_from_record(record):
    manifest = record.get("manifest") or {}
    metadata = manifest.get("metadata") or {}
    return {
        "metadata": {
            "id": metadata.get("id", record.get("id", "")),
            "version": (metadata.get("version") or "").strip(),
            "name": (metadata.get("name") or "").strip(),
            "author": plugins_catalog._extract_author(metadata.get("author")),
            "enabled": metadata.get("enabled", True),
        },
        "contributes": manifest.get("contributes") or {},
        "status": record.get("status") or "enabled",
        "error": record.get("error") or "",
        "retention": record.get("retention"),
        "packageDir": record.get("packageDir") or "",
        "client": manifest.get("client") or "",
        "skillDirs": list(record.get("skillDirs") or []),
        "configuration": manifest.get("configuration") or {},
        "source": record.get("source") or "uploaded",
    }


def _package_error(record, data_dir):
    # 源码/目录安装没有 blob；上传记录或带包引用的记录必须具备规范包。
    if not (record.get("packagePath") or record.get("packageSha256")
            or record.get("source") == "uploaded"):
        return None
    try:
        plugins_registry.validate_package_reference(record)
        if data_dir is not None:
            plugins_registry.package_bytes_from_record(record, data_dir)
    except AppError as err:
        return err
    return None


def load_plugins(conn, data_dir=None):
    """合并 bundled + registry 记录；包引用或内容不可用时记录保持 error。"""
    plugins = plugins_catalog.load_bundled_plugins()
    records, _ = plugins_registry.load_registry(conn)
    by_id = {p["metadata"].get("id", ""): p for p in plugins}
    for record in records:
        view = _view_from_record(record)
        pid = view["metadata"]["id"]
        package_error = _package_error(record, data_dir)
        platform = plugins_registry.platform_state(conn, pid)
        if package_error is not None:
            view["status"] = "error"
            view["error"] = package_error.message
            view["errorStage"] = "package"
        elif platform is not None:
            view["status"] = "enabled" if platform["available"] else "disabled"
        view["management"] = plugins_catalog._management_from_view(view)
        by_id[pid] = view
    for plugin in by_id.values():
        if "management" not in plugin:
            plugin["management"] = plugins_catalog._management_from_view(plugin)
    items = list(by_id.values())
    items.sort(key=lambda p: p["metadata"].get("id", ""))
    return items


def _by_id(items, plugin_id):
    for plugin in items:
        if plugin["metadata"].get("id", "") == plugin_id:
            return plugin
    return None


def state_for_user(conn, user_id, plugin_id, items):
    """计算插件对指定用户的状态，含持久平台/用户态叠加。"""
    runtime_plugin = _by_id(items, plugin_id)
    has_runtime = runtime_plugin is not None
    source = runtime_plugin.get("source") if has_runtime else "bundled"
    if not has_runtime and plugin_id not in plugins_catalog._OFFICIAL_APPLICATION_POLICIES:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    policy = plugins_catalog._management_from_view(runtime_plugin) if has_runtime else plugins_catalog._management(plugin_id, source)
    platform_available = policy["kind"] == "application"
    if has_runtime and policy["activationScope"] == "system":
        platform_available = runtime_plugin.get("status") == "enabled"
    platform = plugins_registry.platform_state(conn, plugin_id)
    if platform is not None and not (has_runtime and runtime_plugin.get("status") == "error"):
        platform_available = platform["available"]
    user_enabled = False
    user_configured = False
    if policy["activationScope"] == "user" and user_id:
        user_state = plugins_registry.user_plugin_state(conn, user_id, plugin_id)
        if user_state is not None:
            user_enabled, user_configured = user_state["enabled"], True
        if not user_configured and has_runtime and (runtime_plugin.get("packageDir") or "").strip():
            user_enabled = runtime_plugin.get("status") == "enabled"
    effective = platform_available
    if policy["activationScope"] == "user":
        effective = platform_available and user_enabled
    state = {"pluginId": plugin_id, "platformAvailable": platform_available, "userEnabled": user_enabled,
             "userConfigured": user_configured, "effectiveEnabled": effective,
             "canToggle": policy["activationScope"] == "user" and platform_available,
             "canConfigure": policy["configurationScope"] == "user" and platform_available}
    if not platform_available:
        state["blockedReason"] = "管理员已停用该插件"
    elif policy["activationScope"] == "system":
        state["blockedReason"] = "系统插件由管理员统一管理"
    return state


def states_for_user(conn, user_id, items):
    result = {}
    for plugin_id in plugins_catalog._known_ids(items):
        result[plugin_id] = state_for_user(conn, user_id, plugin_id, items)
    return result


def admin_states(conn, user_id, items):
    states = states_for_user(conn, user_id, items)
    counts = plugins_registry.enabled_plugin_user_counts(conn)
    return {pid: {**state, "enabledUserCount": counts.get(pid, 0)} for pid, state in states.items()}


def set_user_enabled(conn, user_id, plugin_id, enabled, data_dir=None):
    if not (user_id or "").strip():
        raise AppError(403, "请先登录")
    items = load_plugins(conn, data_dir)
    current = state_for_user(conn, user_id, plugin_id, items)
    runtime_plugin = _by_id(items, plugin_id)
    source = runtime_plugin.get("source") if runtime_plugin else "bundled"
    policy = plugins_catalog._management_from_view(runtime_plugin) if runtime_plugin else plugins_catalog._management(plugin_id, source)
    if policy["activationScope"] != "user":
        raise AppError(403, "系统插件只能由管理员统一管理")
    if not current["platformAvailable"]:
        raise AppError(403, "管理员已停用该插件")
    plugins_registry.save_user_plugin_state(conn, user_id, plugin_id, enabled)
    return state_for_user(conn, user_id, plugin_id, items)


def set_platform_availability(conn, user_id, plugin_id, available, data_dir=None):
    if not (user_id or "").strip():
        raise AppError(403, "请先登录")
    items = load_plugins(conn, data_dir)
    runtime_plugin = _by_id(items, plugin_id)
    if runtime_plugin is None and plugin_id not in plugins_catalog._OFFICIAL_APPLICATION_POLICIES:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    if available and runtime_plugin is not None and runtime_plugin.get("status") == "error":
        raise AppError(409, "插件包不可用，拒绝启用", reason="plugin_package_unavailable")
    plugins_registry.save_plugin_platform_state(conn, plugin_id, available, user_id)
    if runtime_plugin is not None:
        records, _ = plugins_registry.load_registry(conn)
        for record in records:
            if record.get("id") == plugin_id:
                record["status"] = "enabled" if available else "disabled"
        plugins_registry.commit_plugin_registry(conn, records)
    return admin_states(conn, user_id, load_plugins(conn, data_dir))[plugin_id]


def set_load_error(conn, plugin_id, err_text, stage=""):
    records, _ = plugins_registry.load_registry(conn)
    record = next((r for r in records if r.get("id") == plugin_id), None)
    if record is None:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    record["error"] = (err_text or "").strip()
    record["errorStage"] = stage or ""
    record["status"] = "error"
    plugins_registry.commit_plugin_registry(conn, records)
    view = _view_from_record(record)
    view["management"] = plugins_catalog._management_from_view(view)
    return view


def require_for_user(conn, user_id, plugin_id, data_dir=None):
    state = state_for_user(conn, user_id, plugin_id, load_plugins(conn, data_dir))
    if not state["effectiveEnabled"]:
        raise AppError(403, state.get("blockedReason") or "插件未启用")


def require_admin(conn):
    """本地工作区单用户恒为 admin（workspace.bootstrap role=admin）。"""
    from .. import resources
    return resources.require_user(conn)


def require_feature(conn, feature):
    from .. import workspace
    defaults = workspace.FEATURE_DEFAULTS
    key = {"pluginCenter": "pluginCenterEnabled"}.get(feature, feature)
    if not defaults.get(key, True):
        raise AppError(403, "当前工作区未开启该功能")


def require_plugin_center_access(conn):
    user_id = require_admin(conn)
    require_feature(conn, "pluginCenter")
    return user_id


def require_enabled_any_plugin(conn, user_id, plugin_ids, data_dir=None):
    first_err = None
    for plugin_id in plugin_ids:
        try:
            require_for_user(conn, user_id, plugin_id, data_dir)
            return user_id
        except AppError as err:
            if first_err is None:
                first_err = err
    raise first_err or AppError(403, "插件未启用")