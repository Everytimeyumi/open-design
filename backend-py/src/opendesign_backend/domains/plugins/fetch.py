"""插件包抓取安装编排（包安装/归档安装/包更新 + npm 抓取器）。npm 子进程安装可注入；测试用 fake fetcher 验证编排，真实 npm 安装环境受限另行标记。

source 支持 npm spec / 精选 ID / 远程 .tgz URL / github:owner/repo / 本地目录 / 本地 .tgz。
下载→解压→解析 manifest→换入 installRoot→commit registry（source=package）。
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ...kernel.errors import AppError
from ..plugins import install as plugins_install

from ..plugins import market as plugins_market

from ..plugins import registry as plugins_registry
_MAX_REMOTE_TARBALL = 64 << 20


def parse_plugin_package_dir(root):
    """解析插件包目录：读 manifest + 校验 + 计算内容 SHA256。"""
    root = Path(root)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise AppError(400, "plugin package must contain manifest.json", reason="plugin_package_invalid")
    raw = manifest_path.read_bytes()
    if len(raw) > plugins_install.PLUGIN_MANIFEST_MAX_BYTES:
        raise AppError(400, "manifest.json exceeds size limit", reason="plugin_package_invalid")
    try:
        manifest = json.loads(raw)
    except ValueError:
        raise AppError(400, "decode plugin manifest", reason="plugin_package_invalid")
    metadata = manifest.get("metadata") or {}
    if not (metadata.get("id") or "").strip() or not (metadata.get("version") or "").strip():
        raise AppError(400, "protocol manifest metadata id/version required", reason="plugin_package_invalid")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = str(path.relative_to(root)).replace(os.sep, "/")
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    skill_dirs = []
    contributes = manifest.get("contributes") or {}
    for skill in contributes.get("skills") or []:
        if (skill.get("dir") or "").strip():
            skill_dirs.append(skill["dir"].strip())
    return {"manifest": manifest, "rootDir": str(root), "sha256": digest.hexdigest(), "skillDirs": skill_dirs}


def npm_package_fetcher(command=None):
    """用 `npm install --prefix` 子进程把包安装到 prefix_dir/node_modules/<name>。"""
    def fetch(spec, registry, prefix_dir):
        invocation = list(command) if command else ["npm"]
        Path(prefix_dir).mkdir(parents=True, exist_ok=True)
        (Path(prefix_dir) / "package.json").write_text('{"private":true}', encoding="utf-8")
        args = invocation[1:] + ["install", "--prefix", str(prefix_dir), "--install-links", "--ignore-scripts",
                                 "--legacy-peer-deps", "--prefer-online", "--no-audit", "--no-fund",
                                 "--omit=dev", "--registry", registry, spec]
        try:
            result = subprocess.run([invocation[0]] + args, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise AppError(502, f'下载插件 "{spec}" 失败：{err}', reason="plugin_download_failed")
        if result.returncode != 0:
            tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-6:])
            raise AppError(502, f'下载插件 "{spec}" 失败：{tail}', reason="plugin_download_failed")
        try:
            installed = json.loads((Path(prefix_dir) / "package.json").read_text(encoding="utf-8"))
            deps = installed.get("dependencies") or {}
            if len(deps) == 1:
                name = next(iter(deps))
                return str(Path(prefix_dir) / "node_modules" / name)
        except (ValueError, OSError):
            pass
        raise AppError(502, f'npm 没有装出插件 "{spec}"', reason="plugin_download_failed")
    return fetch


def _default_download(url):
    import httpx
    plugins_market.validate_market_outbound_url(url)
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        resp = client.get(url, headers={"Accept": "application/octet-stream, application/gzip"})
    if resp.status_code != 200:
        raise AppError(502, f"插件包下载返回 HTTP {resp.status_code}", reason="plugin_download_failed")
    data = resp.content
    if len(data) > _MAX_REMOTE_TARBALL:
        raise AppError(502, "插件安装包超过大小限制（64 MB）", reason="plugin_download_failed")
    return data


def _download_tarball(url, expected_sha, stage_dir, download):
    data = download(url)
    if expected_sha:
        got = hashlib.sha256(data).hexdigest()
        if got != expected_sha.lower().strip():
            raise AppError(502, f"插件包 SHA-256 校验失败（期望 {expected_sha}，实际 {got}）", reason="plugin_download_failed")
    target = Path(stage_dir) / ".downloaded-plugin.tgz"
    target.write_bytes(data)
    return str(target)


def _fetch_staged_root(spec, registry, stage_dir, is_local, fetcher, download):
    if is_local:
        return fetcher(spec, registry, stage_dir)
    if spec.startswith(("https://", "http://")):
        clean_url, _, frag = spec.partition("#")
        expected_sha = frag[len("sha256="):] if frag.lower().startswith("sha256=") else ""
        tgz = _download_tarball(clean_url, expected_sha, stage_dir, download)
        return fetcher(tgz, registry, stage_dir)
    if spec.startswith("github:"):
        parsed = plugins_install.parse_github_source(spec)
        tgz = _download_tarball(parsed["archiveUrl"], parsed["sha256"], stage_dir, download)
        unpacked = plugins_install.unpack_tarball_to_dir(tgz, stage_dir)
        if parsed["subPath"]:
            candidate = Path(unpacked) / parsed["subPath"]
            try:
                candidate.resolve().relative_to(Path(unpacked).resolve())
            except ValueError:
                raise AppError(400, f'插件子目录越界 "{parsed["subPath"]}"', reason="plugin_source_invalid")
            if not (candidate / "package.json").is_file():
                raise AppError(400, f'GitHub 仓库子目录 "{parsed["subPath"]}" 下未找到 package.json', reason="plugin_package_invalid")
            return str(candidate)
        return fetcher(unpacked, registry, stage_dir)
    return fetcher(spec, registry, stage_dir)


def install_package(conn, data_dir, user_id, source, registry, fetcher=None, download=None):
    spec, recorded_spec, is_local = plugins_install.resolve_package_source(source)
    registry = plugins_install.normalize_npm_registry(registry)
    fetcher = fetcher or npm_package_fetcher()
    download = download or _default_download
    plugins_root = Path(data_dir) / "plugins"
    plugins_root.mkdir(parents=True, exist_ok=True)
    stage_dir = tempfile.mkdtemp(prefix=".stage-", dir=str(plugins_root))
    try:
        staged_root = _fetch_staged_root(spec, registry, stage_dir, is_local, fetcher, download)
        staged = parse_plugin_package_dir(staged_root)
        plugin_id = staged["manifest"]["metadata"]["id"].strip()
        if plugin_id in plugins_install._RESERVED_APPLICATIONS:
            raise AppError(409, f'插件 ID "{plugin_id}" 由官方应用保留', reason="plugin_id_reserved")
        if plugin_id in plugins_install._BUILTIN_NAMES:
            raise AppError(409, f'内置插件 "{plugin_id}" 不能通过安装包覆盖', reason="plugin_id_reserved")
        install_root = plugins_root / plugin_id
        if install_root.exists():
            shutil.rmtree(install_root)
        shutil.move(staged_root, str(install_root))
        installed = parse_plugin_package_dir(install_root)
        record = {
            "id": plugin_id, "manifest": installed["manifest"], "source": "package",
            "packageSpec": recorded_spec, "packageDir": str(install_root),
            "packageSha256": installed["sha256"], "skillDirs": installed["skillDirs"],
            "status": "enabled", "installedAt": plugins_registry._db_now(), "updatedAt": plugins_registry._db_now(),
        }
        records, _ = plugins_registry.load_registry(conn)
        records = [r for r in records if r.get("id") != plugin_id] + [record]
        plugins_registry.commit_plugin_registry(
            conn, records, platform={"pluginId": plugin_id, "available": True, "updatedBy": user_id})
        from ..plugins import runtime as plugins_runtime
        view = plugins_runtime._view_from_record(record)
        view["management"] = plugins_catalog_management(view)
        return view
    finally:
        if Path(stage_dir).exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def plugins_catalog_management(view):
    from ..plugins import catalog as plugins_catalog
    return plugins_catalog._management_from_view(view)


def install_package_archive(conn, data_dir, user_id, data, registry, fetcher=None, download=None):
    tmp = tempfile.NamedTemporaryFile(prefix="opendesign-plugin-", suffix=".tgz", delete=False)
    try:
        tmp.write(data)
        tmp.close()
        return install_package(conn, data_dir, user_id, tmp.name, registry, fetcher, download)
    finally:
        os.unlink(tmp.name)


def update_package(conn, data_dir, user_id, plugin_id, registry, fetcher=None, download=None):
    record = plugins_registry.registry_record(conn, plugin_id)
    if record is None:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    if record.get("source") != "package" or not (record.get("packageSpec") or "").strip():
        raise AppError(409, f'插件 "{plugin_id}" 不能在线更新', reason="plugin_update_unsupported")
    name, ok = plugins_market.npm_package_name(record["packageSpec"])
    spec = name if ok else record["packageSpec"]
    return install_package(conn, data_dir, user_id, spec, registry, fetcher, download)