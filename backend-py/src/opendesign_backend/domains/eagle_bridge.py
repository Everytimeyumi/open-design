"""Eagle 本机素材桥接。

只允许 loopback 127.0.0.1:41595（固定端口），原文件/缩略图是素材库内 jailed 本地读，
不是代理字节。symlink/路径穿越一律拒绝。HTTP 传输可注入以便进程内测试。
"""
import mimetypes
import os
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlparse

from ..kernel.errors import AppError

DEFAULT_BASE_URL = "http://127.0.0.1:41595"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_INVALID_ID_CHARS = set('/\\:?*&<>|')
MAX_MEDIA_BYTES = 100 * 1024 * 1024


def validate_base_url(raw):
    """校验 Eagle 服务地址：仅 http + loopback + 41595，无 path/query/userinfo/fragment。"""
    value = (raw or "").strip() or DEFAULT_BASE_URL
    try:
        parsed = urlparse(value)
    except ValueError:
        raise AppError(400, "Eagle 地址必须是 http://127.0.0.1:41595")
    path = parsed.path or ""
    if (parsed.scheme != "http" or parsed.username is not None or parsed.password is not None
            or (path not in ("", "/")) or parsed.query or parsed.fragment):
        raise AppError(400, "Eagle 地址必须是 http://127.0.0.1:41595")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise AppError(400, "为避免内网代理风险，Eagle 插件只允许连接本机地址")
    if parsed.port != 41595:
        raise AppError(400, "当前 Eagle 插件只支持默认端口 41595")
    return f"http://{parsed.hostname}:41595"


def valid_item_id(item_id):
    """校验 Eagle 素材 ID：拒绝空白包裹、路径片段、非法字符与控制字符。"""
    if not item_id or item_id != item_id.strip():
        return False
    if item_id in (".", ".."):
        return False
    if any(ch in _INVALID_ID_CHARS for ch in item_id):
        return False
    if os.path.basename(item_id) != item_id or os.path.normpath(item_id) != item_id:
        return False
    # PurePosixPath 保证一律按正斜杠判定 base/clean，不受宿主路径分隔符差异影响。
    if PurePosixPath(item_id).name != item_id or str(PurePosixPath(item_id)) != item_id:
        return False
    for ch in item_id:
        if ord(ch) < 32 or ord(ch) == 127:
            return False
    return True


def is_media_data_url(value):
    """判定内联媒体数据：仅 image/video/audio 的 data: URL。"""
    trimmed = (value or "").strip()
    if len(trimmed) < len("data:,") or trimmed[:5].lower() != "data:":
        return False
    comma = trimmed.find(",")
    if comma <= len("data:"):
        return False
    media_type = trimmed[len("data:"):comma].strip()
    semicolon = media_type.find(";")
    if semicolon >= 0:
        media_type = media_type[:semicolon]
    media_type = media_type.lower().strip()
    return media_type.startswith(("image/", "video/", "audio/"))


class _OutsideLibrary(Exception):
    pass


def _canonical_library_root(library_path):
    cleaned = os.path.normpath((library_path or "").strip())
    if cleaned in (".", "") or not os.path.isabs(cleaned):
        raise AppError(400, "Eagle 素材库路径无效，无法安全读取原文件")
    try:
        real_root = os.path.realpath(cleaned)
    except OSError:
        raise AppError(400, "Eagle 素材库路径无效，无法安全读取原文件")
    if not os.path.isdir(real_root):
        raise AppError(400, "Eagle 素材库路径无效，无法安全读取原文件")
    return real_root


def _within_root(root, path):
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return False
    if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        return False
    return True


def _resolve_inside(root, candidate):
    cleaned = os.path.normpath(candidate or "")
    if not root or not cleaned or not os.path.isabs(cleaned):
        raise _OutsideLibrary()
    try:
        real_path = os.path.realpath(cleaned)
    except OSError:
        raise _OutsideLibrary()
    if not _within_root(root, real_path) or real_path == root:
        raise _OutsideLibrary()
    return real_path


def _resolve_inside_file(root, candidate):
    resolved = _resolve_inside(root, candidate)
    if not os.path.isfile(resolved):
        raise _OutsideLibrary()
    return resolved


def _canonical_item_dir(real_root, item_id):
    item_dir = os.path.join(real_root, "images", item_id + ".info")
    if os.path.normpath(item_dir) != item_dir or os.path.basename(item_dir) != item_id + ".info":
        raise AppError(400, "Eagle 素材 ID 无效")
    try:
        real_item = os.path.realpath(item_dir)
    except OSError:
        raise AppError(400, "Eagle 原文件目录不存在")
    if not _within_root(real_root, real_item) or real_item == real_root:
        raise _OutsideLibrary()
    if not os.path.isdir(real_item):
        raise AppError(400, "Eagle 原文件目录不存在")
    return real_item


def original_path(thumbnail_path, item_id, library_path):
    """由缩略图路径推出原文件路径，限制在素材库内。"""
    real_root = _canonical_library_root(library_path)
    if not valid_item_id(item_id):
        raise AppError(400, "Eagle 素材 ID 无效")
    try:
        real_item_dir = _canonical_item_dir(real_root, item_id)
    except _OutsideLibrary:
        raise AppError(400, "Eagle 素材路径不在当前素材库内")
    except AppError:
        raise AppError(400, "Eagle 原文件目录不存在")
    try:
        _resolve_inside(real_item_dir, thumbnail_path)
    except _OutsideLibrary:
        raise AppError(400, "Eagle 素材路径不在当前素材库内")
    base = os.path.basename(os.path.normpath(thumbnail_path))
    stem, ext = os.path.splitext(base)
    if stem.endswith("_thumbnail"):
        stem = stem[: -len("_thumbnail")]
    if ext:
        try:
            return _resolve_inside_file(real_item_dir, os.path.join(real_item_dir, stem + ext))
        except _OutsideLibrary:
            pass
    try:
        entries = sorted(os.listdir(real_item_dir))
    except OSError:
        raise AppError(400, "Eagle 原文件目录不存在")
    candidates = []
    for name in entries:
        if name.lower() == "metadata.json" or "_thumbnail" in name.lower():
            continue
        try:
            candidates.append(_resolve_inside_file(real_item_dir, os.path.join(real_item_dir, name)))
        except _OutsideLibrary:
            continue
    if not candidates:
        raise AppError(400, "Eagle 原始文件不存在")
    candidates.sort()
    return candidates[0]


def read_media_bytes(base_url, item_id, thumbnail_path, library_path):
    """读取 jailed Eagle 原文件；base_url 仅接受本机插件地址，不发起网络请求。"""
    validate_base_url(base_url)
    resolved = original_path(thumbnail_path, item_id, library_path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(resolved, flags)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_MEDIA_BYTES + 1)
    except FileNotFoundError:
        raise AppError(400, "Eagle 原始文件不存在")
    except OSError:
        raise AppError(502, "无法读取 Eagle 原始文件，请确认素材库仍处于可用状态")
    if len(data) > MAX_MEDIA_BYTES:
        limit_mb = max(1, MAX_MEDIA_BYTES // (1024 * 1024))
        raise AppError(413, f"Eagle 原始文件超过 {limit_mb} MB 限制，无法导出")
    return data


def thumbnail_inside_library(thumbnail_path, item_id, library_path):
    """判定缩略图是否落在该素材 ID 对应的库内目录中。"""
    real_root = _canonical_library_root(library_path)
    if not valid_item_id(item_id):
        raise AppError(400, "Eagle 素材 ID 无效")
    try:
        real_item_dir = _canonical_item_dir(real_root, item_id)
    except (_OutsideLibrary, AppError):
        raise AppError(400, "Eagle 缩略图路径不在当前素材库内")
    try:
        return _resolve_inside_file(real_item_dir, thumbnail_path)
    except _OutsideLibrary:
        raise AppError(400, "Eagle 缩略图路径不在当前素材库内")


def _flatten_folders(folders, parent_id=""):
    result = []
    for folder in folders or []:
        children = _flatten_folders(folder.get("children"), folder.get("id", ""))
        result.append({"id": folder.get("id", ""), "name": folder.get("name", ""),
                       "parentId": parent_id})
        result.extend(children)
    return result


def _normalize_item(raw):
    ext = (raw.get("ext") or raw.get("extension") or "").strip().lower().lstrip(".")
    return {
        "id": raw.get("id", ""), "name": raw.get("name", ""), "size": raw.get("size", 0),
        "extension": ext, "tags": list(raw.get("tags") or []),
        "folderIds": list(raw.get("folders") or raw.get("folderIds") or []),
        "url": raw.get("url", ""), "annotation": raw.get("annotation", ""),
        "modificationTime": raw.get("modificationTime", 0),
        "width": raw.get("width", 0), "height": raw.get("height", 0),
        "deleted": bool(raw.get("isDeleted") or raw.get("deleted")),
    }


def _default_request_json(method, base_url, endpoint, payload):
    import httpx
    url = base_url.rstrip("/") + endpoint
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    with httpx.Client(timeout=120, trust_env=False, follow_redirects=False) as client:
        resp = client.request(method, url, json=payload, headers=headers)
    if resp.status_code == 404:
        raise AppError(502, "Eagle 未找到当前接口或素材，请确认 Eagle 已打开素材库并使用默认 API 地址")
    if resp.status_code < 200 or resp.status_code >= 300:
        raise AppError(502, f"Eagle API 返回 HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise AppError(502, "Eagle API 返回了无法解析的数据")


class EagleClient:
    """request_json(method, base_url, endpoint, payload)->dict 可注入（默认 loopback httpx）。"""

    def __init__(self, request_json=None):
        self._request_json = request_json or _default_request_json

    def library(self, raw_base_url):
        base = validate_base_url(raw_base_url)
        response = self._request_json("GET", base, "/api/library/info", None)
        if response.get("status") != "success":
            raise AppError(502, "Eagle 未返回成功状态，请确认 Eagle 已启动并打开素材库")
        data = response.get("data") or {}
        library = data.get("library") or {}
        return {
            "applicationVersion": data.get("applicationVersion", ""),
            "libraryName": library.get("name", ""),
            "libraryPath": library.get("path", ""),
            "folders": _flatten_folders(data.get("folders")),
        }

    def items(self, raw_base_url, query=None):
        base = validate_base_url(raw_base_url)
        query = query or {}
        limit = query.get("limit") or 0
        if limit <= 0 or limit > 200:
            limit = 60
        offset = max(query.get("offset") or 0, 0)
        params = f"limit={limit}&offset={offset}"
        folder_id = query.get("folderId") or ""
        if folder_id:
            params += "&folders=" + quote(str(folder_id), safe="")
        keyword = (query.get("keyword") or "").strip()
        if keyword:
            params += "&keyword=" + quote(keyword, safe="")
        response = self._request_json("GET", base, "/api/item/list?" + params, None)
        if response.get("status") != "success":
            raise AppError(502, "Eagle 未返回素材列表")
        return [_normalize_item(item) for item in response.get("data") or []]

    def _thumbnail_path(self, base, item_id, missing_message, encoding_message):
        response = self._request_json("GET", base, "/api/item/thumbnail?id=" + quote(item_id, safe=""), None)
        data = response.get("data")
        if response.get("status") != "success" or not (data or "").strip():
            raise AppError(502, missing_message)
        try:
            return unquote(data)
        except (ValueError, UnicodeError):
            raise AppError(502, encoding_message)

    def open_file(self, raw_base_url, item_id):
        if not valid_item_id(item_id):
            raise AppError(400, "Eagle 素材 ID 无效")
        base = validate_base_url(raw_base_url)
        library = self.library(raw_base_url)
        thumb = self._thumbnail_path(base, item_id, "Eagle 未返回素材路径", "Eagle 素材路径编码无效")
        resolved = original_path(thumb, item_id, library["libraryPath"])
        return _open_local_file(resolved, "无法读取 Eagle 原始文件，请确认素材库仍处于可用状态")

    def media_bytes(self, raw_base_url, item_id):
        if not valid_item_id(item_id):
            raise AppError(400, "Eagle 素材 ID 无效")
        base = validate_base_url(raw_base_url)
        library = self.library(raw_base_url)
        thumb = self._thumbnail_path(base, item_id, "Eagle 未返回素材路径", "Eagle 素材路径编码无效")
        return read_media_bytes(base, item_id, thumb, library["libraryPath"])

    def open_thumbnail(self, raw_base_url, item_id):
        if not valid_item_id(item_id):
            raise AppError(400, "Eagle 素材 ID 无效")
        base = validate_base_url(raw_base_url)
        library = self.library(raw_base_url)
        thumb = self._thumbnail_path(base, item_id, "Eagle 未返回缩略图路径", "Eagle 缩略图路径编码无效")
        jailed = thumbnail_inside_library(thumb, item_id, library["libraryPath"])
        return _open_local_file(jailed, "无法读取 Eagle 缩略图")

    def add_item(self, raw_base_url, request):
        if not is_media_data_url(request.get("url", "")):
            raise AppError(400, "写入 Eagle 只接受图片、视频或音频数据")
        if not (request.get("name") or "").strip():
            raise AppError(400, "写入 Eagle 时必须提供素材名称")
        base = validate_base_url(raw_base_url)
        response = self._request_json("POST", base, "/api/item/addFromURL", request)
        if response.get("status") != "success":
            raise AppError(502, "Eagle 拒绝写入素材")
        return response.get("data") or {}

    def create_folder(self, raw_base_url, name, parent_id=""):
        if not (name or "").strip():
            raise AppError(400, "Eagle 文件夹名称不能为空")
        base = validate_base_url(raw_base_url)
        payload = {"folderName": name.strip()}
        if (parent_id or "").strip():
            payload["parent"] = parent_id.strip()
        response = self._request_json("POST", base, "/api/folder/create", payload)
        if response.get("status") != "success":
            raise AppError(502, "Eagle 文件夹创建失败")
        return {"created": True}


def _open_local_file(path, missing_message):
    if not os.path.isfile(path):
        raise AppError(502, missing_message)
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return {"path": path, "name": os.path.basename(path),
            "size": os.path.getsize(path), "mimeType": mime}