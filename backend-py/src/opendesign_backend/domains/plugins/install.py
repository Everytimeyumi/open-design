"""插件安装/卸载/静态文件交付。

zip/tgz 解压带 zip-slip 防护（路径越界/绝对路径/反斜杠/.. /symlink 拒绝、大小上限）。
npm 源仅 npmmirror/npmjs 白名单。静态文件 jailed 读 + 类型白名单 + node_modules/.git 禁入 + symlink 越界检查。
网络抓取（npm/github/镜像）可注入 fetcher 以便进程内测试；真实 npm 子进程安装随 HTTP 接线后续。
"""
import hashlib
import io
import os
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from ...kernel.errors import AppError
from ..plugins import registry as plugins_registry
NPM_MIRROR_REGISTRY = "https://registry.npmmirror.com"
NPMJS_REGISTRY = "https://registry.npmjs.org"

PLUGIN_PACKAGE_MAX_BYTES = 48 << 20
PLUGIN_MANIFEST_MAX_BYTES = 512 << 10
_PACKAGE_MAX_FILES = 256
_PACKAGE_MAX_ENTRY = 16 << 20
_MAX_TAR_ENTRIES = 2048
_MAX_TAR_SINGLE_FILE = 16 << 20
_MAX_TAR_TOTAL = 64 << 20
_MAX_REMOTE_TARBALL = 64 << 20

_RESERVED_APPLICATIONS = {"portrait-clearance", "editor-shell"}
_BUILTIN_NAMES = {"opendesign-plugin-market", "opendesign-plugin-ll2"}

_FILE_CONTENT_TYPES = {
    ".js": "application/javascript; charset=utf-8", ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8", ".md": "text/markdown; charset=utf-8",
    ".svg": "image/svg+xml",
}
_BINARY_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".woff", ".woff2"}


def normalize_npm_registry(raw):
    """归一化 npm 下载源：仅允许 npmmirror/npmjs 两个白名单源。"""
    value = (raw or "").strip().rstrip("/")
    if value in ("", NPM_MIRROR_REGISTRY):
        return NPM_MIRROR_REGISTRY
    if value == NPMJS_REGISTRY:
        return NPMJS_REGISTRY
    raise AppError(400, "只支持 npmmirror 与 npmjs 两个下载源", reason="plugin_registry_unsupported")


def _validate_package_path(name):
    """校验包内文件路径：只允许白名单根目录 + 干净相对路径，防止路径穿越。"""
    name = (name or "").strip()
    posix = PurePosixPath(name)
    if (not name or "\\" in name or name.startswith("/") or posix.is_absolute()
            or str(posix) != name or name.startswith("../") or name == ".."):
        raise AppError(400, f'invalid plugin package path "{name}"', reason="plugin_package_invalid")
    if name == "manifest.json" or name.startswith("assets/") or name.startswith("docs/") or name in ("README.md", "LICENSE"):
        return name
    raise AppError(400, f'plugin package path "{name}" is outside the allowed package roots', reason="plugin_package_invalid")


def parse_plugin_package(data):
    """解析插件包 zip：解压 + zip-slip 防护（拒绝越界路径与 symlink）+ manifest 必需 + 大小上限。"""
    import json
    if not data or len(data) > PLUGIN_PACKAGE_MAX_BYTES:
        raise AppError(400, f"plugin package must be between 1 and {PLUGIN_PACKAGE_MAX_BYTES} bytes", reason="plugin_package_invalid")
    try:
        reader = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise AppError(400, "decode plugin package", reason="plugin_package_invalid")
    infos = reader.infolist()
    if not infos or len(infos) > _PACKAGE_MAX_FILES:
        raise AppError(400, f"plugin package must contain between 1 and {_PACKAGE_MAX_FILES} files", reason="plugin_package_invalid")
    files = {}
    manifest_raw = None
    for info in infos:
        name = _validate_package_path(info.filename)
        if name in files:
            raise AppError(400, f'duplicate plugin package file "{name}"', reason="plugin_package_invalid")
        if info.is_dir():
            continue
        # zipfile external_attr 高 16 位是 unix mode；symlink 位 0xA000。
        unix_mode = info.external_attr >> 16
        if unix_mode & 0o170000 == 0o120000:
            raise AppError(400, f'plugin package cannot contain symlink "{name}"', reason="plugin_package_invalid")
        if info.file_size > _PACKAGE_MAX_ENTRY:
            raise AppError(400, f'plugin package file "{name}" exceeds {_PACKAGE_MAX_ENTRY} bytes', reason="plugin_package_invalid")
        content = reader.read(info)
        if len(content) > _PACKAGE_MAX_ENTRY:
            raise AppError(400, f'plugin package file "{name}" exceeds {_PACKAGE_MAX_ENTRY} bytes', reason="plugin_package_invalid")
        files[name] = content
        if name == "manifest.json":
            manifest_raw = content
    if not manifest_raw:
        raise AppError(400, "plugin package must contain manifest.json", reason="plugin_package_invalid")
    if len(manifest_raw) > PLUGIN_MANIFEST_MAX_BYTES:
        raise AppError(400, f"manifest.json exceeds {PLUGIN_MANIFEST_MAX_BYTES} bytes", reason="plugin_package_invalid")
    try:
        manifest = json.loads(manifest_raw)
    except ValueError:
        raise AppError(400, "decode plugin manifest", reason="plugin_package_invalid")
    metadata = manifest.get("metadata") or {}
    if not (metadata.get("id") or "").strip() or not (metadata.get("version") or "").strip():
        raise AppError(400, "protocol manifest metadata id/version required", reason="plugin_package_invalid")
    return {"manifest": manifest, "manifestRaw": manifest_raw, "files": files,
            "sha256": hashlib.sha256(data).hexdigest()}


def unpack_tarball_to_dir(tgz_path, stage_dir):
    """把 tar.gz 解压到暂存目录：zip-slip 防护（拒绝越界路径）+ 条目数/大小上限 + 单层目录解包。"""
    data = Path(tgz_path).read_bytes()
    try:
        gz = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except tarfile.TarError:
        raise AppError(502, "解压插件源码包失败", reason="plugin_download_failed")
    dest_dir = Path(stage_dir) / (".unpacked-" + os.urandom(6).hex())
    dest_dir.mkdir(parents=True)
    entry_count = 0
    total_bytes = 0
    with gz:
        for member in gz:
            entry_count += 1
            if entry_count > _MAX_TAR_ENTRIES:
                raise AppError(502, f"压缩包条目数超过上限（{_MAX_TAR_ENTRIES}）", reason="plugin_download_failed")
            if member.isdir() or member.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                continue
            if not member.isfile():
                raise AppError(502, f'压缩包包含不支持的条目类型 ({member.name})', reason="plugin_download_failed")
            raw_name = (member.name or "").strip().removeprefix("./")
            posix = PurePosixPath(raw_name)
            if not raw_name or "\\" in raw_name or posix.is_absolute():
                raise AppError(502, f'压缩包包含非法路径 "{member.name}"', reason="plugin_download_failed")
            clean_rel = str(posix)
            if clean_rel in (".", "..") or clean_rel.startswith("../") or ".." in clean_rel:
                raise AppError(502, f'压缩包路径越界 "{member.name}"', reason="plugin_download_failed")
            if member.size < 0 or member.size > _MAX_TAR_SINGLE_FILE:
                raise AppError(502, f'压缩包单文件 "{member.name}" 超过大小上限', reason="plugin_download_failed")
            stream = gz.extractfile(member)
            content = stream.read(_MAX_TAR_SINGLE_FILE + 1) if stream else b""
            if len(content) > _MAX_TAR_SINGLE_FILE:
                raise AppError(502, f'压缩包单文件 "{member.name}" 超过大小上限', reason="plugin_download_failed")
            total_bytes += len(content)
            if total_bytes > _MAX_TAR_TOTAL:
                raise AppError(502, f"压缩包解压总大小超过上限（{_MAX_TAR_TOTAL >> 20} MB）", reason="plugin_download_failed")
            target = dest_dir / clean_rel
            try:
                target.resolve().relative_to(dest_dir.resolve())
            except ValueError:
                raise AppError(502, f'压缩包路径越界 "{member.name}"', reason="plugin_download_failed")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
    if (dest_dir / "package.json").is_file():
        return str(dest_dir)
    entries = list(dest_dir.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return str(entries[0])
    return str(dest_dir)


def resolve_package_source(source):
    """解析插件来源（npm spec / 本地路径 / 内置名 / http(s) URL），返回 (spec, recorded_spec, is_local)。"""
    source = (source or "").strip().removeprefix("npm:").strip()
    if not source:
        raise AppError(400, "插件来源不能为空", reason="plugin_source_required")
    if os.path.exists(source):
        abs_path = os.path.abspath(source)
        return abs_path, (abs_path if os.path.isdir(source) else ""), True
    if source in _BUILTIN_NAMES:
        return source, source, True
    if source.startswith(("https://", "http://")):
        if any(ch in source for ch in " \t\r\n"):
            raise AppError(400, f'无效的插件地址 "{source}"', reason="plugin_source_invalid")
        parsed = urlparse(source)
        if not parsed.hostname or parsed.username is not None:
            raise AppError(400, f'无效的插件地址 "{source}"', reason="plugin_source_invalid")
        return source, source, False
    if source.startswith("-") or any(ch in source for ch in " \t\r\n;|&$`<>"):
        raise AppError(400, f'无效的插件来源 "{source}"', reason="plugin_source_invalid")
    return source, source, False


def parse_github_source(spec):
    """解析 GitHub 来源语法：github:owner/repo[@ref][#path:sub][#sha256=hex]。"""
    trimmed = (spec or "").strip().removeprefix("github:").strip()
    expected_sha = ""
    if "#sha256=" in trimmed:
        idx = trimmed.index("#sha256=")
        expected_sha = trimmed[idx + len("#sha256="):].strip()
        trimmed = trimmed[:idx]
    sub_path = ""
    if "#path:" in trimmed:
        idx = trimmed.index("#path:")
        sub_path = trimmed[idx + len("#path:"):].strip().strip("/")
        trimmed = trimmed[:idx]
    ref = "main"
    if "@" in trimmed and trimmed.index("@") > 0:
        idx = trimmed.index("@")
        ref = trimmed[idx + 1:].strip()
        trimmed = trimmed[:idx]
    parts = trimmed.strip("/").split("/")
    if len(parts) != 2 or not parts[0] or not parts[1] or any(ch in ref for ch in "/\\"):
        raise AppError(400, f'无效的 GitHub 插件来源 "{spec}"', reason="plugin_source_invalid")
    archive_url = f"https://github.com/{parts[0]}/{parts[1]}/archive/{ref}.tar.gz"
    if sub_path:
        clean = str(PurePosixPath(sub_path))
        if clean in (".", "..") or clean.startswith("../") or PurePosixPath(sub_path).is_absolute():
            raise AppError(400, f'无效的插件子目录 "{sub_path}"', reason="plugin_source_invalid")
    return {"owner": parts[0], "repo": parts[1], "ref": ref, "subPath": sub_path,
            "archiveUrl": archive_url, "sha256": expected_sha}


def resolve_package_file(pkg_dir, plugin_id, file_path):
    """受限根目录内的静态文件读取 + 类型白名单，返回 (abs_path, content_type)。"""
    import mimetypes
    pkg_dir = (pkg_dir or "").strip()
    if not pkg_dir:
        raise AppError(404, f'插件 "{plugin_id}" 不包含静态文件目录', reason="plugin_file_not_found")
    trimmed = (file_path or "").strip().removeprefix("/").removeprefix("./")
    posix = PurePosixPath(trimmed)
    if not trimmed or "\\" in trimmed or posix.is_absolute():
        raise AppError(400, f'无效的插件文件路径 "{file_path}"', reason="plugin_file_path_invalid")
    clean_rel = str(posix)
    if clean_rel in (".", "..") or clean_rel.startswith("../") or ".." in clean_rel:
        raise AppError(400, f'插件文件路径越界 "{file_path}"', reason="plugin_file_path_invalid")
    for seg in clean_rel.split("/"):
        if seg in ("node_modules", ".git"):
            raise AppError(400, f"禁止访问插件目录 {seg}", reason="plugin_file_path_invalid")
    ext = posix.suffix.lower()
    if ext in _FILE_CONTENT_TYPES:
        content_type = _FILE_CONTENT_TYPES[ext]
    elif ext in _BINARY_EXTS:
        content_type = mimetypes.guess_type("x" + ext)[0] or "application/octet-stream"
    else:
        raise AppError(400, f'不支持的插件静态资源类型 "{ext}"', reason="plugin_file_type_unsupported")
    abs_root = Path(pkg_dir).resolve()
    abs_target = (abs_root / clean_rel).resolve()
    try:
        abs_target.relative_to(abs_root)
    except ValueError:
        raise AppError(400, f'插件文件路径越界 "{file_path}"', reason="plugin_file_path_invalid")
    if not abs_target.is_file():
        raise AppError(404, f'插件文件 "{clean_rel}" 不存在', reason="plugin_file_not_found")
    real_root = Path(os.path.realpath(abs_root))
    real_target = Path(os.path.realpath(abs_target))
    try:
        real_target.relative_to(real_root)
    except ValueError:
        raise AppError(400, f'插件文件软链接越界 "{file_path}"', reason="plugin_file_path_invalid")
    return str(abs_target), content_type


def _plugins_root(data_dir):
    root = Path(data_dir) / "plugins"
    root.mkdir(parents=True, exist_ok=True)
    return root


def install_plugin(conn, data_dir, user_id, data, file_name):
    """zip 上传安装：解析→暂存→写包目录+blob→commit registry（source uploaded）。"""
    parsed = parse_plugin_package(data)
    manifest = parsed["manifest"]
    plugin_id = manifest["metadata"]["id"].strip()
    if plugin_id in _RESERVED_APPLICATIONS:
        raise AppError(409, f'插件 ID "{plugin_id}" 由官方应用保留', reason="plugin_id_reserved")
    if plugin_id in _BUILTIN_NAMES:
        raise AppError(409, f'内置插件 "{plugin_id}" 不能通过安装包覆盖', reason="plugin_id_reserved")
    root = _plugins_root(data_dir)
    install_root = root / plugin_id
    if install_root.exists():
        shutil.rmtree(install_root)
    install_root.mkdir(parents=True)
    for name, content in parsed["files"].items():
        target = install_root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    blob_name = plugin_id + ".zip"
    (plugins_registry.package_dir(data_dir)).mkdir(parents=True, exist_ok=True)
    (plugins_registry.package_dir(data_dir) / blob_name).write_bytes(data)
    record = {
        "id": plugin_id, "manifest": manifest, "source": "uploaded", "fileName": file_name or "",
        "packagePath": blob_name, "packageSha256": parsed["sha256"], "packageDir": str(install_root),
        "skillDirs": [], "installedAt": plugins_registry._db_now(), "updatedAt": plugins_registry._db_now(),
    }
    records, _ = plugins_registry.load_registry(conn)
    records = [r for r in records if r.get("id") != plugin_id] + [record]
    plugins_registry.commit_plugin_registry(
        conn, records, platform={"pluginId": plugin_id, "available": True, "updatedBy": user_id})
    return {"id": plugin_id, "manifest": manifest, "source": "uploaded", "status": "enabled",
            "packageDir": str(install_root), "packageSha256": parsed["sha256"]}


def uninstall(conn, data_dir, user_id, plugin_id):
    """卸载：从 registry 删除记录 + 删状态 + 清理包目录（仅 dataDir/plugins 下）。"""
    records, found = plugins_registry.load_registry(conn)
    record = next((r for r in records if r.get("id") == plugin_id), None)
    if record is None:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    if record.get("source") in ("official", "bundled") or plugin_id in _BUILTIN_NAMES:
        raise AppError(409, f'内置插件 "{plugin_id}" 不能卸载', reason="plugin_id_reserved")
    remaining = [r for r in records if r.get("id") != plugin_id]
    plugins_registry.commit_plugin_registry(conn, remaining, delete_id=plugin_id)
    root = _plugins_root(data_dir).resolve()
    install_root = (root / plugin_id).resolve()
    try:
        install_root.relative_to(root)
        if install_root.is_dir():
            shutil.rmtree(install_root)
    except ValueError:
        pass
    blob = plugins_registry.package_dir(data_dir) / (record.get("packagePath") or "")
    if record.get("packagePath") and blob.is_file():
        blob.unlink()
    return {"deleted": True}