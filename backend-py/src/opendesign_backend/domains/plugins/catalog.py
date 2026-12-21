"""plugins catalog 的读取视图。

加载 bundled 内置插件（opendesign-plugin-market/ll2/modelscope）+ official-dir 构建包
按 ID 升序
投影 provider catalog。registry overlay 用内置协议
适配器（protocol_builtin）；非内置 provider 用 manifest operationSummary。完整插件管理
（install/uninstall/market/retention）随 P2-B4 后续。
"""
import json
import os
import zipfile
from pathlib import Path

from ..protocol import builtin as protocol_builtin
BUNDLED_PLUGIN_NAMES = [
    "opendesign-plugin-market",
    "opendesign-plugin-ll2",
    "opendesign-plugin-modelscope",
]


def _repo_root():
    return Path(__file__).resolve().parents[5]


def package_id_from_name(raw):
    trimmed = (raw or "").strip()
    if trimmed.startswith("@"):
        return trimmed[1:].replace("/", "-", 1)
    return trimmed


def _extract_author(raw):
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        return (raw.get("name") or "").strip()
    return ""


def operation_summary(operation):
    if not operation:
        return ""
    path = (operation.get("path") or "").replace("{{model}}", "{model}").replace("{{taskId}}", "{task_id}")
    return (operation.get("method") or "").upper() + " " + path


def _load_bundled_manifest(pkg_root):
    pkg = json.loads((pkg_root / "package.json").read_text(encoding="utf-8"))
    opendesign = pkg.get("opendesign") or {}
    if not isinstance(opendesign, dict):
        opendesign = {}
    author = _extract_author(opendesign.get("author")) or _extract_author(pkg.get("author"))
    metadata = {
        "id": package_id_from_name(pkg.get("name", "")),
        "version": (opendesign.get("version") or pkg.get("version") or "").strip(),
        "name": (opendesign.get("name") or pkg.get("name") or "").strip(),
        "author": author,
        "enabled": True,
    }
    return {"metadata": metadata, "contributes": opendesign.get("contributes") or {},
            "status": "enabled", "error": "", "retention": None,
            "packageDir": str(pkg_root), "client": opendesign.get("client", ""), "skillDirs": [],
            "configuration": opendesign.get("configuration") or {}, "source": "official"}


def _load_official_package(zip_path):
    with zipfile.ZipFile(zip_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    metadata = {"id": manifest.get("id", ""), "version": (manifest.get("version") or "").strip(),
                "name": (manifest.get("name") or "").strip(),
                "author": _extract_author(manifest.get("author")), "enabled": True}
    return {"metadata": metadata, "contributes": manifest.get("contributes") or {},
            "status": "enabled", "error": "", "retention": None,
            "packageDir": str(zip_path), "client": "", "skillDirs": [],
            "configuration": manifest.get("configuration") or {}, "source": "official"}


def _load_official_packages(official_dir):
    plugins = []
    if not official_dir.is_dir():
        return plugins
    for entry in sorted(official_dir.iterdir()):
        if entry.is_dir() or entry.suffix.lower() != ".opendesign-plugin":
            continue
        plugins.append(_load_official_package(entry))
    return plugins


def load_bundled_plugins(plugin_packages_dir=None):
    root = Path(plugin_packages_dir) if plugin_packages_dir else _repo_root() / "plugin-packages"
    plugins = []
    for name in BUNDLED_PLUGIN_NAMES:
        pkg_root = root / name
        if not (pkg_root / "package.json").exists():
            continue
        plugins.append(_load_bundled_manifest(pkg_root))
    configured = (os.environ.get("CANVAS_OFFICIAL_PLUGIN_DIR") or "").strip()
    official_dir = Path(configured) if configured else root
    plugins.extend(_load_official_packages(official_dir))
    plugins.sort(key=lambda p: p["metadata"].get("id", ""))
    return plugins


def enabled_packages(plugins):
    items = []
    for plugin in plugins:
        package_dir = (plugin.get("packageDir") or "").strip()
        # 只纳入 packageDir 非空的启用包：官方构建包从 zip blob 加载、
        # 无解压目录（PackageDir 空），不进 dir-based 启用包列表。
        if plugin.get("status") != "enabled" or not package_dir or package_dir.endswith(".opendesign-plugin"):
            continue
        metadata = plugin["metadata"]
        item = {"id": metadata.get("id", ""), "name": metadata.get("name", ""),
                "version": metadata.get("version", ""), "packageDir": plugin["packageDir"],
                "client": plugin.get("client", "")}
        if plugin.get("skillDirs"):
            item["skillDirs"] = list(plugin["skillDirs"])
        items.append(item)
    items.sort(key=lambda x: x["id"])
    return items


_OFFICIAL_APPLICATION_POLICIES = {
    "portrait-clearance": {"origin": "official", "kind": "application", "activationScope": "user", "configurationScope": "none"},
    "editor-shell": {"origin": "official", "kind": "application", "activationScope": "user", "configurationScope": "none"},
}


def _management(plugin_id, source):
    source = (source or "").strip()
    if source == "uploaded":
        return {"origin": "uploaded", "kind": "protocol", "activationScope": "system", "configurationScope": "system"}
    if source == "package":
        return {"origin": "package", "kind": "application", "activationScope": "system", "configurationScope": "system"}
    policy = _OFFICIAL_APPLICATION_POLICIES.get((plugin_id or "").strip())
    if policy:
        return dict(policy)
    return {"origin": "official", "kind": "protocol", "activationScope": "system", "configurationScope": "system"}


def _management_from_view(plugin):
    source = (plugin.get("source") or "").strip()
    contributes = plugin.get("contributes") or {}
    providers = contributes.get("providers") or []
    client = (plugin.get("client") or "").strip()
    fields = (plugin.get("configuration") or {}).get("fields") or []
    package_dir = (plugin.get("packageDir") or "").strip()
    if source == "package":
        kind = "protocol" if providers else "application"
        cfg = "user" if client and fields else "system"
        return {"origin": "package", "kind": kind, "activationScope": "system", "configurationScope": cfg}
    if package_dir and client and fields:
        if providers:
            return {"origin": "official", "kind": "protocol", "activationScope": "system", "configurationScope": "user"}
        return {"origin": "official", "kind": "application", "activationScope": "user", "configurationScope": "user"}
    if package_dir and not providers:
        return {"origin": "official", "kind": "application", "activationScope": "system", "configurationScope": "system"}
    return _management(plugin["metadata"].get("id", ""), plugin.get("source"))


def _known_ids(plugins):
    ids = list(_OFFICIAL_APPLICATION_POLICIES.keys())
    seen = set(ids)
    for plugin in plugins:
        pid = plugin["metadata"].get("id", "")
        if pid not in seen:
            seen.add(pid)
            ids.append(pid)
    return ids


def _by_id(plugins, plugin_id):
    for plugin in plugins:
        if plugin["metadata"].get("id", "") == plugin_id:
            return plugin
    return None


def _state_for_user(plugin_id, plugins, actor_present):
    runtime_plugin = _by_id(plugins, plugin_id)
    has_runtime = runtime_plugin is not None
    source = runtime_plugin.get("source") if has_runtime else "bundled"
    if not has_runtime and plugin_id not in _OFFICIAL_APPLICATION_POLICIES:
        raise KeyError(f'插件 "{plugin_id}" 不存在')
    policy = _management_from_view(runtime_plugin) if has_runtime else _management(plugin_id, source)
    platform_available = policy["kind"] == "application"
    if has_runtime and policy["activationScope"] == "system":
        platform_available = runtime_plugin.get("status") == "enabled"
    user_enabled = False
    user_configured = False
    if policy["activationScope"] == "user" and actor_present:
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


def states_for_user(plugins, actor_present=True):
    result = {}
    for plugin_id in _known_ids(plugins):
        result[plugin_id] = _state_for_user(plugin_id, plugins, actor_present)
    return result


def _workflows_for_provider(items, provider_id, provider_capabilities, want_capability):
    result = []
    for item in items or []:
        if item.get("providerId") != provider_id or not item.get("capability"):
            continue
        if provider_capabilities and item["capability"] not in provider_capabilities:
            continue
        if want_capability and item["capability"] != want_capability:
            continue
        wf = dict(item)
        if not wf.get("defaults"):
            wf.pop("defaults", None)
        result.append(wf)
    return result


def _retention_reason(note):
    if not note:
        return ""
    return "；".join(note.get("reasons") or [])


def provider_catalog(plugins, scope, capability, include_unavailable=False, registry=None):
    want_scope = (scope or "").strip()
    want_capability = (capability or "").strip()
    if registry is None:
        registry = protocol_builtin.builtins()
    items = []
    for plugin in plugins:
        manifest = plugin["metadata"]
        contributes = plugin.get("contributes") or {}
        for provider in contributes.get("providers") or []:
            scopes = provider.get("scopes") or []
            capabilities = provider.get("capabilities") or []
            if want_scope not in scopes:
                continue
            if want_capability and want_capability not in capabilities:
                continue
            create = operation_summary(provider.get("create"))
            poll = operation_summary(provider.get("poll"))
            content_type = (provider.get("create") or {}).get("contentType", "")
            module = False
            # 官方构建包（*.opendesign-plugin）的 provider 用 manifest operation（由
            # registry.Resolve 命中插件适配器、metadata 即 manifest 投影）；builtin overlay
            # 仅用于非包来源，避免内置 info 覆盖插件自身声明。
            from_package = (plugin.get("packageDir") or "").endswith(".opendesign-plugin")
            adapter = None if from_package else protocol_builtin.resolve(registry, provider.get("id", ""))
            if adapter is not None:
                info = adapter["info"]
                create, poll, content_type = info.get("create", ""), info.get("poll", ""), info.get("contentType", "")
            enabled = plugin.get("status") == "enabled"
            retention = plugin.get("retention")
            item = {
                "id": provider.get("id", ""), "version": manifest.get("version", ""),
                "name": provider.get("label", ""), "vendor": manifest.get("author", ""),
                "categories": capabilities, "scopes": scopes,
                "baseUrl": provider.get("baseUrl", ""), "authType": (provider.get("auth") or {}).get("type", ""),
                "enabled": enabled, "create": create, "poll": poll, "contentType": content_type,
                "workflows": _workflows_for_provider(contributes.get("workflows"), provider.get("id", ""), capabilities, want_capability),
                "retired": bool(retention and retention.get("retired")),
                "retiredReason": _retention_reason(retention), "module": module,
            }
            if provider.get("legacyAliases"):
                item["aliases"] = provider["legacyAliases"]
            if provider.get("presets"):
                item["presets"] = provider["presets"]
            if provider.get("operations"):
                item["operations"] = list(provider["operations"])
            if provider.get("recommendedModels"):
                item["recommendedModels"] = list(provider["recommendedModels"])
            if plugin.get("error"):
                item["unavailableReason"] = plugin["error"]
            if include_unavailable or enabled:
                items.append(_marshal_item(item))
    return items


def _marshal_item(item):
    out = {"id": item["id"]}
    if item.get("aliases"):
        out["aliases"] = item["aliases"]
    if item.get("presets"):
        out["presets"] = item["presets"]
    if item.get("operations"):
        out["operations"] = list(item["operations"])
    if item.get("recommendedModels"):
        out["recommendedModels"] = list(item["recommendedModels"])
    out["version"] = item["version"]
    out["name"] = item["name"]
    out["vendor"] = item["vendor"]
    out["categories"] = item["categories"]
    out["scopes"] = item["scopes"]
    for key in ("create", "poll", "contentType", "baseUrl", "authType"):
        if item.get(key):
            out[key] = item[key]
    out["enabled"] = item["enabled"]
    if item.get("unavailableReason"):
        out["unavailableReason"] = item["unavailableReason"]
    if item.get("workflows"):
        out["workflows"] = item["workflows"]
    if item.get("retired"):
        out["retired"] = True
    if item.get("retiredReason"):
        out["retiredReason"] = item["retiredReason"]
    if item.get("module"):
        out["module"] = True
    return out