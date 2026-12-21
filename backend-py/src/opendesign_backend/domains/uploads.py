"""上传：multipart 单次上传与分片三段会话，含配额、频控、写锁与媒体元数据补全。"""
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ..kernel.json_wire import object_entries
from ..kernel.errors import AppError, type_label
from ..kernel.timestamps import format_ts
from ..runtime.dbutil import _db_now, _new_id, _tx
from . import resources
from .resources import _blob_path, _resource_json

# 本地工作区的运行时配额：单文件/日量/存储总量与请求频控上限。
RESOURCE_UPLOAD_MB = 999
DAILY_UPLOAD_MB = 999_999
STORED_FILE_GB = 999
UPLOAD_PER_MINUTE = 999_999
ASSET_WRITE_PER_MINUTE = 999_999

CHUNK_SIZE = 8 << 20
CHUNK_SLACK = 64 << 10
CHUNK_TTL_SECONDS = 90 * 60
CHUNK_MAX_PER_USER = 32
INTERNAL_MSG = "系统处理失败，请稍后重试"
UNATTRIBUTED_DAY = "unattributed"


class ProbeTimeout(Exception):
    pass

_RESOURCE_COLUMNS = (
    "id", "user_id", "kind", "status", "provider", "endpoint", "bucket",
    "storage_setting_id", "object_key", "public_url", "mime_type", "size",
    "width", "height", "duration_ms", "e_tag", "playback_status",
    "playback_object_key", "playback_error", "upload_key", "error",
    "created_at", "updated_at",
)
_RESOURCE_SELECT = "SELECT " + ", ".join(_RESOURCE_COLUMNS) + " FROM resources"
_INT64_MAX = (1 << 63) - 1
_DECIMAL = re.compile(r"^[+-]?[0-9]+$")


def _utc_day():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _atoi(value):
    if value is None or not _DECIMAL.match(value):
        return None
    parsed = int(value)
    if parsed > _INT64_MAX or parsed < -(1 << 63):
        return None
    return parsed


def _quota_error(message):
    return AppError(403, message, code=40301, reason="quota_exceeded")


def _upload_in_progress():
    return AppError(409, "相同素材正在上传，请稍后重试")


def _format_storage_limit(value):
    if value % (1 << 30) == 0:
        return f"{value >> 30}GB"
    return f"{value >> 20}MB"


# ---- MIME 嗅探与扩展名 ----

_HTML_SIGS = (b"<!DOCTYPE HTML", b"<HTML", b"<HEAD", b"<SCRIPT", b"<IFRAME", b"<H1",
              b"<DIV", b"<FONT", b"<TABLE", b"<A", b"<STYLE", b"<TITLE", b"<B",
              b"<BODY", b"<BR", b"<P", b"<!--")
_EXACT_SIGS = (
    (b"%PDF-", "application/pdf"), (b"%!PS-Adobe-", "application/postscript"),
    (b"\x00\x00\x01\x00", "image/x-icon"), (b"\x00\x00\x02\x00", "image/x-icon"),
    (b"BM", "image/bmp"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
    (b"\x89PNG\x0d\x0a\x1a\x0a", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x1a\x45\xdf\xa3", "video/webm"),
    (b"\x00\x01\x00\x00", "font/ttf"), (b"OTTO", "font/otf"),
    (b"ttcf", "font/collection"), (b"wOFF", "font/woff"), (b"wOF2", "font/woff2"),
    (b"\x1f\x8b\x08", "application/x-gzip"), (b"PK\x03\x04", "application/zip"),
    (b"Rar!\x1a\x07\x00", "application/x-rar-compressed"),
    (b"Rar!\x1a\x07\x01\x00", "application/x-rar-compressed"),
    (b"\x00asm", "application/wasm"),
)
_MASKED_SIGS = (
    (b"\xff\xff\xff\xff\xff", b"<?xml", True, "text/xml; charset=utf-8"),
    (b"\xff\xff\x00\x00", b"\xfe\xff\x00\x00", False, "text/plain; charset=utf-16be"),
    (b"\xff\xff\x00\x00", b"\xff\xfe\x00\x00", False, "text/plain; charset=utf-16le"),
    (b"\xff\xff\xff\x00", b"\xef\xbb\xbf\x00", False, "text/plain; charset=utf-8"),
    (b"\xff\xff\xff\xff\x00\x00\x00\x00\xff\xff\xff\xff\xff\xff", b"RIFF\x00\x00\x00\x00WEBPVP", False, "image/webp"),
    (b"\xff\xff\xff\xff\x00\x00\x00\x00\xff\xff\xff\xff", b"FORM\x00\x00\x00\x00AIFF", False, "audio/aiff"),
    (b"\xff\xff\xff", b"ID3", False, "audio/mpeg"),
    (b"\xff\xff\xff\xff\xff", b"OggS\x00", False, "application/ogg"),
    (b"\xff\xff\xff\xff\xff\xff\xff\xff", b"MThd\x00\x00\x00\x06", False, "audio/midi"),
    (b"\xff\xff\xff\xff\x00\x00\x00\x00\xff\xff\xff\xff", b"RIFF\x00\x00\x00\x00AVI ", False, "video/avi"),
    (b"\xff\xff\xff\xff\x00\x00\x00\x00\xff\xff\xff\xff", b"RIFF\x00\x00\x00\x00WAVE", False, "audio/wave"),
    (b"\x00" * 34 + b"\xff\xff", b"\x00" * 34 + b"LP", False, "application/vnd.ms-fontobject"),
)
_WS = b"\t\n\x0c\r "


def _detect_content_type(data):
    data = data[:512]
    first_non_ws = 0
    while first_non_ws < len(data) and data[first_non_ws] in _WS:
        first_non_ws += 1
    for sig in _HTML_SIGS:
        chunk = data[first_non_ws:]
        if len(chunk) < len(sig) + 1:
            continue
        matched = True
        for i, b in enumerate(sig):
            db = chunk[i]
            if 65 <= b <= 90:
                db &= 0xDF
            if b != db:
                matched = False
                break
        if matched and chunk[len(sig)] in (0x20, 0x3E):
            return "text/html; charset=utf-8"
    for mask, pat, skip_ws, ct in _MASKED_SIGS:
        chunk = data[first_non_ws:] if skip_ws else data
        if len(chunk) < len(pat):
            continue
        if all(chunk[i] & mask[i] == pat[i] for i in range(len(pat))):
            return ct
    for sig, ct in _EXACT_SIGS:
        if data.startswith(sig):
            return ct
    if len(data) >= 12:
        box_size = int.from_bytes(data[:4], "big")
        if len(data) >= box_size and box_size % 4 == 0 and data[4:8] == b"ftyp":
            for st in range(8, box_size, 4):
                if st == 12:
                    continue
                if data[st:st + 3] == b"mp4":
                    return "video/mp4"
    for b in data[first_non_ws:]:
        if b <= 0x08 or b == 0x0B or 0x0E <= b <= 0x1A or 0x1C <= b <= 0x1F:
            return "application/octet-stream"
    return "text/plain; charset=utf-8"


_BUILTIN_TYPES = {
    ".ai": "application/postscript", ".apk": "application/vnd.android.package-archive",
    ".apng": "image/apng", ".avif": "image/avif", ".bin": "application/octet-stream",
    ".bmp": "image/bmp", ".com": "application/octet-stream", ".css": "text/css; charset=utf-8",
    ".csv": "text/csv; charset=utf-8", ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ehtml": "text/html; charset=utf-8", ".eml": "message/rfc822",
    ".eps": "application/postscript", ".exe": "application/octet-stream",
    ".flac": "audio/flac", ".gif": "image/gif", ".gz": "application/gzip",
    ".htm": "text/html; charset=utf-8", ".html": "text/html; charset=utf-8",
    ".ico": "image/vnd.microsoft.icon", ".ics": "text/calendar; charset=utf-8",
    ".jfif": "image/jpeg", ".jpeg": "image/jpeg", ".jpg": "image/jpeg",
    ".js": "text/javascript; charset=utf-8", ".json": "application/json",
    ".m4a": "audio/mp4", ".mjs": "text/javascript; charset=utf-8", ".mp3": "audio/mpeg",
    ".mp4": "video/mp4", ".oga": "audio/ogg", ".ogg": "audio/ogg", ".ogv": "video/ogg",
    ".opus": "audio/ogg", ".pdf": "application/pdf", ".pjp": "image/jpeg",
    ".pjpeg": "image/jpeg", ".png": "image/png", ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ps": "application/postscript", ".rdf": "application/rdf+xml", ".rtf": "application/rtf",
    ".shtml": "text/html; charset=utf-8", ".svg": "image/svg+xml",
    ".text": "text/plain; charset=utf-8", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".txt": "text/plain; charset=utf-8", ".vtt": "text/vtt; charset=utf-8",
    ".wasm": "application/wasm", ".wav": "audio/wav", ".weba": "audio/webm",
    ".webm": "video/webm", ".webp": "image/webp", ".xbl": "text/xml; charset=utf-8",
    ".xbm": "image/x-xbitmap", ".xht": "application/xhtml+xml", ".xhtml": "application/xhtml+xml",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xml": "text/xml; charset=utf-8", ".xsl": "text/xml; charset=utf-8",
    ".zip": "application/zip",
}
_MIME_TYPES = {}
_MIME_EXTENSIONS = {}


def _set_extension_type(extension, mime_type):
    just_type = mime_type.split(";")[0].strip().lower()
    if mime_type.startswith("text/") and "charset=" not in mime_type:
        mime_type = just_type + "; charset=utf-8"
    _MIME_TYPES[extension] = mime_type
    _MIME_TYPES[extension.lower()] = mime_type
    exts = _MIME_EXTENSIONS.setdefault(just_type, [])
    lower = extension.lower()
    if lower not in exts:
        exts.append(lower)


def _load_mime_file(filename):
    try:
        lines = Path(filename).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        fields = line.split()
        if len(fields) <= 1 or fields[0][0] == "#":
            continue
        for ext in fields[1:]:
            if ext[0] == "#":
                break
            _set_extension_type("." + ext, fields[0])


def _load_mime_globs(filename):
    try:
        lines = Path(filename).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        fields = line.split(":")
        if len(fields) < 3 or len(fields[0]) < 1 or len(fields[2]) < 3:
            continue
        if fields[0][0] == "#" or fields[2][0] != "*" or fields[2][1] != ".":
            continue
        extension = fields[2][1:]
        if any(ch in extension for ch in "?*["):
            continue
        if extension in _MIME_TYPES:
            continue
        _set_extension_type(extension, fields[1])
    return True


def _init_mime():
    for ext, typ in _BUILTIN_TYPES.items():
        _set_extension_type(ext, typ)
    for globs in ("/usr/local/share/mime/globs2", "/usr/share/mime/globs2"):
        if _load_mime_globs(globs):
            return
    for filename in ("/etc/mime.types", "/etc/apache2/mime.types",
                     "/etc/apache/mime.types", "/etc/httpd/conf/mime.types"):
        _load_mime_file(filename)


_init_mime()


def _type_by_extension(ext):
    if ext in _MIME_TYPES:
        return _MIME_TYPES[ext]
    return _MIME_TYPES.get(ext.lower(), "")


def _extensions_by_type(typ):
    just_type = typ.split(";")[0].strip().lower()
    return sorted(_MIME_EXTENSIONS.get(just_type, []))


def _normalized_upload_key(value):
    value = (value or "").strip()
    if value == "":
        return None
    return hashlib.sha256(value.encode()).hexdigest()


def _detect_uploaded_mime(body, file_name, declared):
    declared = (declared or "").split(";")[0].strip()
    if declared != "" and declared != "application/octet-stream":
        return declared
    if body is not None:
        buffer = body.read(512)
        body.seek(0)
        detected = _detect_content_type(buffer)
        if detected != "" and detected != "application/octet-stream":
            return detected.split(";")[0].strip()
    from_ext = _type_by_extension(os.path.splitext(file_name)[1])
    if from_ext != "":
        return from_ext.split(";")[0].strip()
    return "application/octet-stream"


def _extension_from_mime(mime_type):
    if "png" in mime_type:
        return "png"
    if "jpeg" in mime_type:
        return "jpg"
    if "webp" in mime_type:
        return "webp"
    if "gif" in mime_type:
        return "gif"
    if mime_type.startswith("audio/") and ("mp4" in mime_type or "m4a" in mime_type):
        return "m4a"
    if "mp4" in mime_type:
        return "mp4"
    if "quicktime" in mime_type:
        return "mov"
    if "webm" in mime_type:
        return "webm"
    if "mpeg" in mime_type:
        return "mp3"
    if "wav" in mime_type:
        return "wav"
    return "bin"


def _file_extension(file_name, mime_type, kind):
    ext = os.path.splitext((file_name or "").strip())[1].lower()
    if ext != "" and ext != ".":
        return ext
    clean = (mime_type or "").split(";")[0].strip()
    extensions = _extensions_by_type(clean)
    if extensions:
        return extensions[0].lower()
    mapped = _extension_from_mime(clean)
    if mapped != "bin":
        return "." + mapped
    return {"image": ".png", "video": ".mp4", "audio": ".mp3"}.get(kind, ".bin")


def _normalize_kind(kind, mime_type):
    kind = (kind or "").strip().lower()
    if kind in ("image", "video", "audio", "file"):
        return kind
    mime_type = mime_type or ""
    if mime_type.startswith("image/"):
        return "image"
    if mime_type.startswith("video/"):
        return "video"
    if mime_type.startswith("audio/"):
        return "audio"
    return "file"


def _safe_object_segment(value):
    value = (value or "").strip()
    mapped = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "-" for ch in value)
    return mapped.strip("-")


def _object_key(user_id, kind, file_name, mime_type, now):
    ext = _file_extension(file_name, mime_type, kind)
    return "/".join(("users", _safe_object_segment(user_id), kind,
                     now.strftime("%Y/%m/%d"), _new_id() + ext))


def _quota_identity(upload_key, resource_id):
    if upload_key and upload_key.strip():
        return upload_key.strip()
    return (resource_id or "").strip()


def _resource_response(res):
    row = tuple(res.get(col) for col in (
        "id", "user_id", "kind", "status", "provider", "endpoint", "bucket",
        "object_key", "mime_type", "size", "width", "height", "duration_ms",
        "e_tag", "playback_status", "playback_object_key", "playback_error",
        "error", "created_at", "updated_at"))
    return _resource_json(row)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_file_atomic(directory, name, payload):
    if not (directory or "").strip() or not (name or "").strip():
        raise AppError(400, "上传会话无法创建")
    fd, temp = tempfile.mkstemp(prefix="." + name + "-", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, os.path.join(directory, name))
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    _sync_directory(directory)


def _resolve_ffprobe():
    configured = (os.environ.get("CANVAS_FFPROBE_PATH") or "").strip()
    if configured:
        return configured
    executable = Path(sys.executable).resolve()
    directory = executable.parent
    if directory.name == "cli":
        directory = directory.parent
    media_dirs = [directory / "media-runtime"]
    if directory.name == "MacOS" and directory.parent.name == "Contents":
        media_dirs.insert(0, directory.parent / "Resources" / "media-runtime")
    for media in media_dirs:
        for name in ("ffprobe.exe", "ffprobe"):
            candidate = media / name
            if candidate.is_file():
                return str(candidate)
    found = shutil.which("ffprobe")
    if found:
        return found
    raise RuntimeError("media tool unavailable：视频处理工具不可用，请重新安装应用")


def _probe_duration(raw):
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return 0
    if seconds <= 0 or math.isnan(seconds) or math.isinf(seconds) or seconds >= _INT64_MAX / 1000:
        return 0
    return int(math.floor(seconds * 1000 + 0.5))


def _probe_local(path):
    if not Path(path).is_file():
        raise RuntimeError("媒体文件无法读取")
    binary = _resolve_ffprobe()
    try:
        result = subprocess.run(
            [binary, "-v", "error", "-protocol_whitelist", "file,pipe",
             "-show_entries",
             "stream=codec_type,codec_name,width,height,avg_frame_rate,duration:format=duration,format_name",
             "-of", "json", str(path)],
            capture_output=True, timeout=12)
    except subprocess.TimeoutExpired:
        raise ProbeTimeout()
    if result.returncode != 0:
        raise RuntimeError("invalid or unsupported media：无法检查媒体，请确认素材完整且格式受支持")
    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("media processing failed：无法解析媒体检查结果")
    facts = {"duration_ms": _probe_duration(parsed.get("format", {}).get("duration", "")),
             "width": 0, "height": 0, "has_audio": False, "has_video": False}
    for stream in parsed.get("streams", []):
        if stream.get("codec_type") == "audio":
            facts["has_audio"] = True
        if stream.get("codec_type") == "video":
            facts["has_video"] = True
            if facts["width"] == 0:
                facts["width"] = stream.get("width", 0) or 0
                facts["height"] = stream.get("height", 0) or 0
        if facts["duration_ms"] == 0:
            facts["duration_ms"] = _probe_duration(stream.get("duration", ""))
    return facts


def _missing_media_metadata(res):
    duration = res.get("duration_ms") or 0
    if res.get("kind") == "audio":
        return duration <= 0
    if res.get("kind") == "video":
        return duration <= 0 or (res.get("width") or 0) <= 0 or (res.get("height") or 0) <= 0
    return False


def _localized_object_key(object_key):
    trimmed = (object_key or "").strip()
    if not trimmed:
        return None
    clean = os.path.normpath(trimmed)
    if clean in (".", "..") or os.path.isabs(clean) or clean.startswith(".." + os.sep):
        return None
    return clean


def _playback_copy_key(resource_id):
    rid = (resource_id or "").strip()
    if rid == "":
        return None
    return _localized_object_key(rid + ".mp4")


def _playback_copy_path(data_dir, object_key):
    clean = _localized_object_key(object_key)
    if clean is None:
        return None
    root = Path(data_dir) / "playback"
    path = root / clean
    try:
        resolved_root = root.resolve(strict=True)
        resolved = path.resolve(strict=True)
    except OSError:
        return path
    if not resolved.is_relative_to(resolved_root):
        raise RuntimeError("playback path escapes its root")
    return path


_CHUNK_FIELD_TYPES = {
    "fileName": "string", "kind": "string", "size": "int64", "width": "int",
    "height": "int", "durationMs": "int64", "idempotencyKey": "string",
}


def _quote_char(ch):
    if ch == "'":
        return "'\\''"
    if ch == "\\":
        return "'\\\\'"
    if 0x20 <= ord(ch) < 0x7F:
        return f"'{ch}'"
    return f"'\\x{ord(ch):02x}'"


def _json_syntax_error(text, exc):
    """把 json 解析异常改写成带定位信息的中文提示。"""
    pos = exc.pos
    end = len(text.rstrip(" \t\r\n"))
    if pos >= end:
        return "请求体在解析完成前就结束了，不是完整的 JSON"
    hint = _quote_char(text[pos])
    msg = exc.msg
    if msg.startswith("Expecting value"):
        return f"请求体不是有效的 JSON：{hint} 处本应是一个值"
    if msg.startswith("Expecting property name"):
        return f"请求体不是有效的 JSON：{hint} 处本应是对象的键名"
    if msg.startswith("Expecting ':'"):
        return f"请求体不是有效的 JSON：键名后面缺少冒号（{hint} 处）"
    if msg.startswith("Expecting ','"):
        return f"请求体不是有效的 JSON：键值对后面缺少逗号（{hint} 处）"
    if msg.startswith("Unterminated string"):
        return "请求体不是有效的 JSON：字符串没有闭合"
    return f"请求体不是有效的 JSON：{hint} 处无法解析"


def _field_type_error(value, field, typ):
    return AppError(400, f"字段 {field} 期望{type_label(typ)}，实际是{value_type_name(value)}")


def bind_chunk_start(body):
    """分片上传起始请求体：16KB 上限内解析，越界或字段类型不符即报错。"""
    text = body.decode("utf-8", errors="replace")
    start = 0
    while start < len(text) and text[start] in " \t\r\n":
        start += 1
    if start >= len(text):
        raise AppError(400, "请求体为空")
    try:
        value, _end = json.JSONDecoder().raw_decode(text, start)
    except json.JSONDecodeError as e:
        raise AppError(400, _json_syntax_error(text, e))
    req = {"fileName": "", "kind": "", "size": 0, "width": 0, "height": 0,
           "durationMs": 0, "idempotencyKey": ""}
    if isinstance(value, dict):
        entries = object_entries(text)
        for key, item in value.items():
            typ = _CHUNK_FIELD_TYPES.get(key)
            if typ is None or item is None:
                continue
            if typ == "string":
                if not isinstance(item, str):
                    raise _field_type_error(item, key, typ)
                req[key] = item
                continue
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise _field_type_error(item, key, typ)
            literal = entries[key].strip()
            if isinstance(item, float) or item > _INT64_MAX or item < -(1 << 63):
                raise AppError(400, f"字段 {key} 需要{type_label(typ)}，数值 {literal} 超出可接受范围")
            req[key] = item
    return req


class _DailyLimit(Exception):
    pass


class _ReservationConflict(Exception):
    pass


class _Session:
    def __init__(self, **kw):
        self.mu = threading.Lock()
        self.id = kw["id"]
        self.user_id = kw["user_id"]
        self.file_name = kw["file_name"]
        self.kind = kw["kind"]
        self.size = kw["size"]
        self.width = kw["width"]
        self.height = kw["height"]
        self.duration_ms = kw["duration_ms"]
        self.identity = kw["identity"]
        self.day = kw.get("day", "")
        self.reserved = kw.get("reserved", False)
        self.chunk_count = kw["chunk_count"]
        self.dir = kw.get("dir", "")
        self.created_at = time.time()
        self.completing = False
        self.complete = None

    def chunk_path(self, index):
        return os.path.join(self.dir, f"chunk-{index}")

    def chunk_size_at(self, index):
        if index < 0 or index >= self.chunk_count:
            return 0
        if index == self.chunk_count - 1:
            return max(0, self.size - index * CHUNK_SIZE)
        return CHUNK_SIZE

    def has_all_chunks(self):
        if not self.dir:
            return False
        for i in range(self.chunk_count):
            try:
                info = os.stat(self.chunk_path(i))
            except OSError:
                return False
            if not os.path.isfile(self.chunk_path(i)) or info.st_size != self.chunk_size_at(i):
                return False
        return True

    def info(self):
        with self.mu:
            received = []
            for index in range(self.chunk_count):
                if self.complete is not None:
                    received.append(index)
                elif self.dir:
                    path = self.chunk_path(index)
                    if os.path.isfile(path) and os.stat(path).st_size == self.chunk_size_at(index):
                        received.append(index)
            return {"uploadId": self.id, "chunkSize": CHUNK_SIZE,
                    "chunkCount": self.chunk_count, "received": received}

    def matches_request(self, req):
        return (self.file_name == req["fileName"].strip()
                and _normalize_kind(self.kind, "") == _normalize_kind(req["kind"], "")
                and self.size == req["size"] and self.width == req["width"]
                and self.height == req["height"] and self.duration_ms == req["durationMs"])

    def write_meta(self):
        if not self.dir:
            return
        created = datetime.fromtimestamp(self.created_at).astimezone()
        payload = json.dumps({
            "id": self.id, "userId": self.user_id, "fileName": self.file_name,
            "kind": self.kind, "size": self.size, "width": self.width,
            "height": self.height, "durationMs": self.duration_ms,
            "identity": self.identity, "day": self.day, "reserved": self.reserved,
            "chunkCount": self.chunk_count, "createdAt": format_ts(created),
        }).encode()
        _write_file_atomic(self.dir, "meta.json", payload)


class UploadService:
    def __init__(self, conn, data_dir):
        self.conn = conn
        self.data_dir = data_dir
        self._quota_mu = threading.Lock()
        self._pending = {}
        self._session_mu = threading.Lock()
        self._sessions = {}
        self._rate_mu = threading.Lock()
        self._rate = {}
        self._write_mu = threading.Lock()
        self._write_locks = {}
        self._abandon_stale_sessions()

    # ---- 频控（固定窗口） ----

    def check_upload_rate(self, user_id):
        self.check_rate("resources-upload:" + user_id, UPLOAD_PER_MINUTE)

    def check_assets_write_rate(self, user_id):
        self.check_rate("assets-write:" + user_id, ASSET_WRITE_PER_MINUTE)

    def check_canvas_write_rate(self, user_id):
        self.check_rate("canvas-write:" + user_id, 999999)

    def check_rate(self, key, limit):
        window = 60.0
        with self._rate_mu:
            now = time.time()
            entry = self._rate.get(key)
            if entry is None or now - entry[0] >= window:
                self._rate[key] = (now, 1)
                return
            if entry[1] >= limit:
                wait = max(1.0, entry[0] + window - now)
                seconds = max(1, math.ceil(wait))
                error = AppError(429, f"请求次数已达上限，请在 {seconds} 秒后重试",
                                 code=42901, reason="rate_limited")
                error.retry_after = str(seconds)
                raise error
            self._rate[key] = (entry[0], entry[1] + 1)

    # ---- 媒体元数据补全 ----

    def ensure_media_metadata(self, user_id, resource_id):
        with self._lock_write(user_id, None, resource_id):
            res = self._owned_resource(user_id, resource_id)
            if res["status"] != "ready":
                raise RuntimeError("参考素材尚未保存完成")
            if not _missing_media_metadata(res):
                return res
            self._probe_media_metadata(res)
            res["updated_at"] = _db_now()
            cursor = self.conn.execute(
                "UPDATE resources SET "
                "duration_ms = CASE WHEN COALESCE(duration_ms, 0) <= 0 THEN ? ELSE duration_ms END, "
                "width = CASE WHEN COALESCE(width, 0) <= 0 THEN ? ELSE width END, "
                "height = CASE WHEN COALESCE(height, 0) <= 0 THEN ? ELSE height END, "
                "updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = 'ready' AND object_key = ?",
                (res["duration_ms"], res["width"], res["height"], res["updated_at"],
                 res["id"], user_id, res["object_key"]))
            self.conn.commit()
            if cursor.rowcount != 1:
                raise RuntimeError("保存媒体检查结果失败：record not found")
            return res

    def _probe_media_metadata(self, res):
        if not _missing_media_metadata(res):
            return
        if (res["provider"] or "").strip() != "local":
            raise RuntimeError("参考素材不是可读取的本地文件，请重新导入")
        path = _blob_path(self.data_dir, res["object_key"])
        if not path.is_file():
            raise RuntimeError("参考素材文件无法读取，请重新导入")
        facts = _probe_local(str(path))
        if facts["duration_ms"] <= 0 or (res["kind"] == "audio" and not facts["has_audio"]) or (
                res["kind"] == "video" and (not facts["has_video"]
                                            or facts["width"] <= 0 or facts["height"] <= 0)):
            raise RuntimeError("无法读取参考素材的时长或画面尺寸，请重新导入完整素材")
        if (res["duration_ms"] or 0) <= 0:
            res["duration_ms"] = facts["duration_ms"]
        if res["kind"] == "video":
            if (res["width"] or 0) <= 0:
                res["width"] = facts["width"]
            if (res["height"] or 0) <= 0:
                res["height"] = facts["height"]

    # ---- 播放副本缓存清理 ----

    def clear_playback_cache(self, user_id):
        rows = self.conn.execute(
            _RESOURCE_SELECT + " WHERE user_id = ? AND provider = 'local' AND status = 'ready' "
            "AND playback_status IN ('ready', 'failed')", (user_id,)).fetchall()
        cleared = 0
        for row in rows:
            res = self._row_to_resource(row)
            path = None
            object_key = res["playback_object_key"] or ""
            if object_key != "":
                expected = _playback_copy_key(res["id"])
                if expected is None or expected != object_key:
                    raise RuntimeError("视频预览缓存记录无效，无法清理")
                path = _playback_copy_path(self.data_dir, object_key)
                if path is None:
                    raise RuntimeError("playback object key is invalid")
            cursor = self.conn.execute(
                "UPDATE resources SET playback_status = 'none', playback_object_key = '', "
                "playback_error = '' WHERE user_id = ? AND id = ? AND status = 'ready' "
                "AND playback_object_key = ? AND playback_status IN ('ready', 'failed')",
                (user_id, res["id"], object_key))
            self.conn.commit()
            if path is not None:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            cleared += 1
        return cleared

    # ---- 写锁 ----

    @contextmanager
    def _lock_write(self, user_id, upload_key, resource_id):
        user_id = (user_id or "").strip()
        resource_id = (resource_id or "").strip()
        keys = []
        if user_id and upload_key and upload_key.strip():
            keys.append("upload\x00" + user_id + "\x00" + upload_key.strip())
        if user_id and resource_id:
            keys.append("resource\x00" + user_id + "\x00" + resource_id)
        keys.sort()
        acquired = []
        with self._write_mu:
            for key in keys:
                entry = self._write_locks.get(key)
                if entry is None:
                    entry = [threading.Lock(), 0]
                    self._write_locks[key] = entry
                entry[1] += 1
                acquired.append((key, entry))
        try:
            for _, entry in acquired:
                entry[0].acquire()
            yield
        finally:
            for _, entry in reversed(acquired):
                entry[0].release()
            with self._write_mu:
                for key, entry in acquired:
                    entry[1] -= 1
                    if entry[1] == 0:
                        del self._write_locks[key]

    # ---- 资源行读写 ----

    def _row_to_resource(self, row):
        return dict(zip(_RESOURCE_COLUMNS, row))

    def _resource_by_upload_key(self, user_id, upload_key):
        if not upload_key:
            return None
        row = self.conn.execute(
            _RESOURCE_SELECT + " WHERE user_id = ? AND upload_key = ? ORDER BY id LIMIT 1",
            (user_id, upload_key)).fetchone()
        return self._row_to_resource(row) if row else None

    def _owned_resource(self, user_id, resource_id):
        if not (user_id or "").strip() or not (resource_id or "").strip():
            raise AppError(400, "资源不存在")
        row = self.conn.execute(
            _RESOURCE_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
            (resource_id, user_id)).fetchone()
        if row is None:
            raise AppError(400, "资源不存在")
        return self._row_to_resource(row)

    def _insert_resource(self, res):
        self.conn.execute(
            "INSERT INTO resources (" + ", ".join(_RESOURCE_COLUMNS) + ") VALUES ("
            + ", ".join("?" for _ in _RESOURCE_COLUMNS) + ")",
            [res.get(col) for col in _RESOURCE_COLUMNS])
        self.conn.commit()

    def _update_resource(self, res):
        assignments = ", ".join(f"{col} = ?" for col in _RESOURCE_COLUMNS if col != "id")
        self.conn.execute(
            f"UPDATE resources SET {assignments} WHERE id = ?",
            [res.get(col) for col in _RESOURCE_COLUMNS if col != "id"] + [res["id"]])

    def _lookup_reservation(self, user_id, identity):
        identity = (identity or "").strip()
        if not (user_id or "").strip() or identity == "":
            return None
        return self.conn.execute(
            "SELECT id, user_id, identity, day, size FROM user_upload_reservations "
            "WHERE user_id = ? AND identity = ? ORDER BY id LIMIT 1",
            (user_id, identity)).fetchone()

    @staticmethod
    def _unattributed(held):
        return held[3] == UNATTRIBUTED_DAY or (held[4] or 0) <= 0

    def _clear_reservation(self, user_id, identity):
        identity = (identity or "").strip()
        if not (user_id or "").strip() or identity == "":
            return
        self.conn.execute(
            "DELETE FROM user_upload_reservations WHERE user_id = ? AND identity = ?",
            (user_id, identity))
        self.conn.commit()

    def _release_daily_tx(self, user_id, day, identity, size):
        identity = (identity or "").strip()
        if identity != "":
            held = self._lookup_reservation(user_id, identity)
            if held is None or self._unattributed(held):
                return
            day, size = held[3], held[4]
        if day == UNATTRIBUTED_DAY:
            return
        self.conn.execute(
            "UPDATE user_daily_upload_usages SET bytes = CASE WHEN bytes >= ? THEN bytes - ? ELSE 0 END, "
            "updated_at = ? WHERE id = ?", (size, size, _db_now(), user_id + ":" + day))
        if identity != "":
            self.conn.execute(
                "DELETE FROM user_upload_reservations WHERE user_id = ? AND identity = ?",
                (user_id, identity))

    def _release_daily(self, user_id, day, identity, size):
        with _tx(self.conn):
            self._release_daily_tx(user_id, day, identity, size)

    def _save_resource(self, res):
        identity = _quota_identity(res.get("upload_key"), res["id"])
        if identity == "" or res["status"] not in ("ready", "failed"):
            self._update_resource(res)
            self.conn.commit()
            return
        with _tx(self.conn):
            self._update_resource(res)
            held = self._lookup_reservation(res["user_id"], identity)
            if held is not None and self._unattributed(held):
                return
            if res["status"] == "ready":
                self.conn.execute(
                    "DELETE FROM user_upload_reservations WHERE user_id = ? AND identity = ?",
                    (res["user_id"], identity))
            elif res["status"] == "failed":
                self._release_daily_tx(res["user_id"], "", identity, 0)

    def _claim_failed(self, user_id, resource_id):
        cursor = self.conn.execute(
            "UPDATE resources SET status = 'pending', error = '', updated_at = ? "
            "WHERE id = ? AND user_id = ? AND status = 'failed'",
            (_db_now(), resource_id, user_id))
        self.conn.commit()
        return cursor.rowcount == 1

    # ---- 配额 ----

    def _stored_bytes(self, user_id):
        return self.conn.execute(
            "SELECT COALESCE((SELECT SUM(physical_resources.size) FROM ("
            "SELECT MAX(size) AS size FROM resources WHERE user_id = ? AND status = 'ready' "
            "GROUP BY COALESCE(NULLIF(provider, ''), 'local'), endpoint, bucket, object_key"
            ") AS physical_resources), 0)", (user_id,)).fetchone()[0]

    def _pending_total(self, user_id):
        prefix = user_id.strip() + "\x00"
        return sum(size for key, size in self._pending.items() if key.startswith(prefix))

    def _decrease_pending(self, key, size):
        remaining = self._pending.get(key, 0) - size
        if remaining > 0:
            self._pending[key] = remaining
        else:
            self._pending.pop(key, None)

    def _reserve_daily(self, user_id, day, identity, size, limit):
        with _tx(self.conn):
            now = _db_now()
            self.conn.execute(
                "INSERT INTO user_daily_upload_usages (id, user_id, day, bytes, created_at, updated_at) "
                "VALUES (?, ?, ?, 0, ?, ?) ON CONFLICT DO NOTHING",
                (user_id + ":" + day, user_id, day, now, now))
            cursor = self.conn.execute(
                "UPDATE user_daily_upload_usages SET bytes = bytes + ?, updated_at = ? "
                "WHERE id = ? AND bytes + ? < ?", (size, now, user_id + ":" + day, size, limit))
            if cursor.rowcount == 0:
                raise _DailyLimit()
            if identity != "":
                try:
                    self.conn.execute(
                        "INSERT INTO user_upload_reservations (id, user_id, identity, day, size, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (user_id + ":" + identity, user_id, identity, day, size, now, now))
                except sqlite3.IntegrityError:
                    raise _ReservationConflict()

    def _reserve(self, user_id, size, single_limit, single_msg, identity, check_stored):
        if size <= 0:
            raise AppError(400, "上传文件不能为空")
        if size >= single_limit:
            raise AppError(400, single_msg)
        day = _utc_day()
        daily_limit = DAILY_UPLOAD_MB << 20
        stored_limit = STORED_FILE_GB << 30
        with self._quota_mu:
            key = user_id.strip() + "\x00" + identity.strip()
            if check_stored:
                stored = self._stored_bytes(user_id)
                if stored + self._pending_total(user_id) + size >= stored_limit:
                    raise _quota_error(
                        f"账号资源和会话附件已达到 {_format_storage_limit(stored_limit)} 上限，请联系管理员清理历史文件")
                self._pending[key] = self._pending.get(key, 0) + size
            try:
                self._reserve_daily(user_id, day, identity, size, daily_limit)
            except _DailyLimit:
                if check_stored:
                    self._decrease_pending(key, size)
                raise _quota_error(
                    f"每个账号 UTC 自然日上传总量必须小于 {_format_storage_limit(daily_limit)}")
            except _ReservationConflict:
                if check_stored:
                    self._decrease_pending(key, size)
                raise _upload_in_progress()
            except BaseException:
                if check_stored:
                    self._decrease_pending(key, size)
                raise
        return day

    def _reserve_upload(self, user_id, size, identity):
        return self._reserve(user_id, size, RESOURCE_UPLOAD_MB << 20,
                             f"单个上传文件必须小于 {RESOURCE_UPLOAD_MB}MB", identity, True)

    def _reserve_chunked(self, user_id, size, identity):
        return self._reserve(user_id, size, size + 1, "", identity, True)

    def _reserve_retry(self, user_id, size, identity):
        return self._reserve(user_id, size, RESOURCE_UPLOAD_MB << 20,
                             f"单个上传文件必须小于 {RESOURCE_UPLOAD_MB}MB", identity, False)

    def _quota_release(self, user_id, day, size, identity):
        if day == "" or size <= 0:
            return
        with self._quota_mu:
            try:
                self._release_daily(user_id, day, identity, size)
            except sqlite3.Error:
                return
            self._decrease_pending(user_id.strip() + "\x00" + identity.strip(), size)

    def _quota_release_retry(self, user_id, day, size, identity):
        if day == "" or size <= 0:
            return
        with self._quota_mu:
            try:
                self._release_daily(user_id, day, identity, size)
            except sqlite3.Error:
                return

    def _quota_commit(self, user_id, size, identity):
        if size <= 0:
            return
        with self._quota_mu:
            try:
                self._clear_reservation(user_id, identity)
            except sqlite3.Error:
                return
            key = user_id.strip() + "\x00" + identity.strip()
            if key in self._pending:
                self._decrease_pending(key, size)

    def _commit_quota(self, res):
        self._quota_commit(res["user_id"], res["size"],
                           _quota_identity(res.get("upload_key"), res["id"]))

    def _finish_quota(self, user_id, day, size, res, created, err, identity):
        if res is not None and res["status"] == "ready":
            if created and err is None:
                self._quota_commit(user_id, size, identity)
            else:
                self._quota_release(user_id, day, size, identity)
            return
        if res is not None and res["status"] == "failed":
            self._quota_release(user_id, day, size, identity)
            return
        if res is not None and (res["status"] == "pending" or self._object_present(res)):
            return
        self._quota_release(user_id, day, size, identity)

    def _commit_witness(self, user_id, identity, size):
        self._clear_reservation(user_id, identity)
        self._quota_commit(user_id, size, identity)

    # ---- 字节写入与就绪 ----

    def _object_present(self, res):
        key = (res.get("object_key") or "").strip()
        if not key:
            return False
        try:
            return _blob_path(self.data_dir, key).is_file()
        except AppError:
            return False

    def _write_object(self, res, file_name, body):
        res["provider"] = "local"
        res["endpoint"] = ""
        res["bucket"] = ""
        res["storage_setting_id"] = ""
        res["e_tag"] = ""
        if not (res.get("object_key") or "").strip():
            res["object_key"] = _object_key(res["user_id"], res["kind"], file_name,
                                            res["mime_type"], datetime.now().astimezone())
        target = _blob_path(self.data_dir, res["object_key"])
        if body is None:
            raise RuntimeError("local resource body is nil")
        directory = target.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o750)
        except OSError as e:
            raise RuntimeError(f"create local resource directory: {e}")
        fd, temp = tempfile.mkstemp(prefix=".opendesign-resource-", dir=directory)
        try:
            os.fchmod(fd, 0o640)
            with os.fdopen(fd, "wb") as f:
                shutil.copyfileobj(body, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, target)
        except OSError as e:
            try:
                os.remove(temp)
            except OSError:
                pass
            raise RuntimeError(f"write local resource: {e}")
        try:
            _sync_directory(directory)
        except OSError as e:
            raise RuntimeError(f"sync local resource directory: {e}")
        return ""

    def _probe_media_metadata(self, res):
        kind = res["kind"]
        missing = ((kind == "audio" and res["duration_ms"] <= 0)
                   or (kind == "video" and (res["duration_ms"] <= 0
                                            or res["width"] <= 0 or res["height"] <= 0)))
        if not missing:
            return
        if (res.get("provider") or "").strip() != "local":
            raise RuntimeError("参考素材不是可读取的本地文件，请重新导入")
        path = _blob_path(self.data_dir, res["object_key"])
        if not path.is_file():
            raise RuntimeError("参考素材文件无法读取，请重新导入")
        facts = _probe_local(path)
        if (facts["duration_ms"] <= 0 or (kind == "audio" and not facts["has_audio"])
                or (kind == "video" and (not facts["has_video"]
                                         or facts["width"] <= 0 or facts["height"] <= 0))):
            raise RuntimeError("无法读取参考素材的时长或画面尺寸，请重新导入完整素材")
        if res["duration_ms"] <= 0:
            res["duration_ms"] = facts["duration_ms"]
        if kind == "video":
            if res["width"] <= 0:
                res["width"] = facts["width"]
            if res["height"] <= 0:
                res["height"] = facts["height"]

    def _finalize_ready(self, res):
        try:
            self._probe_media_metadata(res)
        except Exception:
            pass
        res["status"] = "ready"
        res["error"] = ""
        try:
            self._save_resource(res)
        except Exception as e:
            res["status"] = "pending"
            res["error"] = f"保存资源就绪状态失败：{e}"
            self._save_resource(res)
            raise AppError(500, INTERNAL_MSG)

    def _persist_failed(self, res, cause):
        res["status"] = "failed"
        if cause is not None:
            res["error"] = str(cause)
        res["updated_at"] = _db_now()
        try:
            self._save_resource(res)
        except Exception:
            res["status"] = "pending"
            raise

    def _validate_listed(self, res):
        if res["provider"] != "local":
            raise AppError(500, f"资源 {res['id']} 不属于本地存储")
        if res["status"] == "ready" and not self._object_present(res):
            raise AppError(500, f"资源 {res['id']} 的本地文件缺失")

    def _store(self, user_id, kind, file_name, mime_type, size, width, height,
               duration_ms, body, upload_key):
        """返回 (resource, created, error)：幂等命中已就绪资源时 created=False，冲突或进行中回 error。"""
        with self._lock_write(user_id, upload_key, ""):
            existing = self._resource_by_upload_key(user_id, upload_key)
            if existing is not None:
                if existing["status"] == "ready":
                    return existing, False, None
                return None, False, _upload_in_progress()
            now = datetime.now().astimezone()
            kind = _normalize_kind(kind, mime_type)
            res = {
                "id": _new_id(), "user_id": user_id, "kind": kind, "status": "pending",
                "provider": "local", "endpoint": "", "bucket": "", "storage_setting_id": "",
                "object_key": _object_key(user_id, kind, file_name, mime_type, now),
                "public_url": "", "mime_type": mime_type, "size": size,
                "width": width, "height": height, "duration_ms": duration_ms,
                "e_tag": "", "playback_status": "", "playback_object_key": "",
                "playback_error": "", "upload_key": upload_key, "error": "",
                "created_at": _db_now(), "updated_at": _db_now(),
            }
            try:
                self._insert_resource(res)
            except sqlite3.IntegrityError:
                existing = self._resource_by_upload_key(user_id, upload_key)
                if existing is not None:
                    if existing["status"] == "ready":
                        return existing, False, None
                    return None, False, _upload_in_progress()
                return None, False, AppError(500, INTERNAL_MSG)
            try:
                etag = self._write_object(res, file_name, body)
            except Exception as e:
                res["updated_at"] = _db_now()
                self._persist_failed(res, e)
                return res, True, AppError(500, INTERNAL_MSG)
            res["updated_at"] = _db_now()
            res["e_tag"] = etag
            try:
                self._finalize_ready(res)
            except AppError as e:
                return res, True, e
            return res, True, None

    def _ensure_reservation(self, user_id, identity, reserve):
        held = self._lookup_reservation(user_id, identity)
        if held is not None:
            if self._unattributed(held):
                raise AppError(409, "旧上传记录无法确认用量，已暂停自动恢复。已有数据和用量记录已保留。")
            return "", False
        if reserve is None:
            return "", False
        return reserve(), True

    def _retry_owned(self, user_id, resource_id, kind, mime_type, size, body):
        res = self._owned_resource(user_id, resource_id)
        if res["status"] == "ready":
            return res
        self._identity_conflict(res, kind, mime_type, size)
        with self._lock_write(user_id, res.get("upload_key"), res["id"]):
            res = self._owned_resource(user_id, resource_id)
            if res["status"] == "ready":
                return res
            self._identity_conflict(res, kind, mime_type, size)
            released = res["status"] == "failed"
            if released:
                if not self._claim_failed(user_id, resource_id):
                    latest = self._owned_resource(user_id, resource_id)
                    if latest["status"] == "ready":
                        return latest
                    raise _upload_in_progress()
                res = self._owned_resource(user_id, resource_id)
            elif res["status"] != "pending":
                raise _upload_in_progress()
            kind = _normalize_kind(kind, mime_type)
            if res["provider"] != "local":
                res["provider"] = "local"
                res["endpoint"] = ""
                res["bucket"] = ""
                res["storage_setting_id"] = ""
                res["object_key"] = _object_key(user_id, kind, "", mime_type,
                                                datetime.now().astimezone())
            res["status"] = "pending"
            res["error"] = ""
            res["updated_at"] = _db_now()
            identity = _quota_identity(res.get("upload_key"), res["id"])
            try:
                day, held_retry = self._ensure_reservation(
                    user_id, identity, lambda: self._reserve_retry(user_id, size, identity))
            except AppError as e:
                if released:
                    self._persist_failed(res, e)
                raise
            try:
                etag = self._write_object(res, "", body)
            except Exception as e:
                res["updated_at"] = _db_now()
                self._persist_failed(res, e)
                if held_retry:
                    self._quota_release_retry(user_id, day, size, identity)
                raise AppError(500, INTERNAL_MSG)
            res["updated_at"] = _db_now()
            res["e_tag"] = etag
            self._finalize_ready(res)
            self._commit_quota(res)
            return res

    @staticmethod
    def _identity_conflict(res, kind, mime_type, size):
        kind = _normalize_kind(kind, mime_type)
        if (res["size"] != size or res["kind"] != kind
                or (res["mime_type"] != "" and mime_type != "" and res["mime_type"] != mime_type)):
            raise AppError(409, "上传幂等标识已用于其他文件")

    # ---- multipart 上传 ----

    def upload_multipart(self, user_id, body, file_name, size, declared, kind,
                         width, height, duration_ms, identity_header):
        if body is None:
            raise AppError(400, "请选择要上传的文件")
        identity_value = (identity_header or "").strip() or _new_id()
        upload_key = _normalized_upload_key(identity_value)
        existing = self._resource_by_upload_key(user_id, upload_key)
        if existing is not None and existing["status"] == "ready":
            self._validate_listed(existing)
            return existing
        mime_type = _detect_uploaded_mime(body, file_name, declared)
        if existing is not None:
            res = self._retry_owned(user_id, existing["id"], kind, mime_type, size, body)
            self._validate_listed(res)
            return res
        identity = _quota_identity(upload_key, "")
        day = self._reserve_upload(user_id, size, identity)
        res, created, err = self._store(user_id, kind, file_name, mime_type, size,
                                        width, height, duration_ms, body, upload_key)
        self._finish_quota(user_id, day, size, res, created, err, identity)
        if err is not None:
            raise err
        self._validate_listed(res)
        return res

    def _upload_file(self, user_id, file_name, size, kind, width, height,
                     duration_ms, body, upload_key):
        if body is None or size <= 0:
            raise AppError(400, "请选择要上传的文件")
        existing = self._resource_by_upload_key(user_id, upload_key)
        if existing is not None and existing["status"] == "ready":
            return existing
        mime_type = _detect_uploaded_mime(body, file_name, "")
        if existing is not None:
            return self._retry_owned(user_id, existing["id"], kind, mime_type, size, body)
        identity = _quota_identity(upload_key, "")
        day = self._reserve_chunked(user_id, size, identity)
        res, created, err = self._store(user_id, kind, file_name, mime_type, size,
                                        width, height, duration_ms, body, upload_key)
        self._finish_quota(user_id, day, size, res, created, err, identity)
        if err is not None:
            raise err
        return res

    # ---- 分片会话 ----

    def _session_root(self):
        if not (self.data_dir or "").strip():
            return ""
        return os.path.join(self.data_dir, "chunk-sessions")

    def _live_session_by_identity(self, user_id, identity):
        for sess in self._sessions.values():
            if sess.user_id == user_id and sess.identity == identity:
                return sess
        return None

    def _drop_session_files(self, sess):
        if sess.dir:
            shutil.rmtree(sess.dir, ignore_errors=True)
            sess.dir = ""

    def _expire_sessions(self):
        now = time.time()
        for sid, sess in list(self._sessions.items()):
            if not sess.mu.acquire(blocking=False):
                continue
            try:
                if now - sess.created_at <= CHUNK_TTL_SECONDS:
                    continue
                if sess.complete is not None:
                    self._drop_session_files(sess)
                    del self._sessions[sid]
                    continue
                existing = self._resource_by_upload_key(sess.user_id, sess.identity)
                if existing is None and sess.reserved:
                    self._quota_release(sess.user_id, sess.day, sess.size, sess.identity)
                self._drop_session_files(sess)
                del self._sessions[sid]
            finally:
                sess.mu.release()

    def _reconcile_session_dirs(self):
        root = self._session_root()
        if not root:
            return
        try:
            entries = sorted(os.listdir(root))
        except FileNotFoundError:
            return
        first = None
        for name in entries:
            directory = os.path.join(root, name)
            if not os.path.isdir(directory) or name in self._sessions:
                continue
            try:
                payload = Path(directory, "meta.json").read_text(encoding="utf-8")
                meta = json.loads(payload)
            except (OSError, json.JSONDecodeError):
                continue
            if not (meta.get("userId") or "").strip() or not (meta.get("identity") or "").strip():
                continue
            try:
                existing = self._resource_by_upload_key(meta["userId"], meta["identity"])
            except sqlite3.Error as e:
                first = first or e
                continue
            if existing is not None:
                shutil.rmtree(directory, ignore_errors=True)
                continue
            if not meta.get("reserved"):
                held = self._lookup_reservation(meta["userId"], meta["identity"])
                if held is None:
                    shutil.rmtree(directory, ignore_errors=True)
                    continue
            self._quota_release(meta["userId"], meta.get("day", ""),
                                meta.get("size", 0), meta["identity"])
            shutil.rmtree(directory, ignore_errors=True)
        if first is not None:
            raise first

    def _settle_orphan(self, row, existing):
        if self._unattributed(row):
            return
        if existing is not None and existing["status"] == "pending":
            return
        if existing is not None and existing["status"] != "failed":
            self._commit_witness(row[1], row[2], row[4])
            return
        self._release_daily(row[1], row[3], row[2], row[4])
        self._quota_release(row[1], row[3], row[4], row[2])

    def _release_orphan_reservations(self):
        rows = self.conn.execute(
            "SELECT id, user_id, identity, day, size FROM user_upload_reservations").fetchall()
        first = None
        for row in rows:
            if self._live_session_by_identity(row[1], row[2]) is not None:
                continue
            try:
                existing = self._resource_by_upload_key(row[1], row[2])
                self._settle_orphan(row, existing)
            except (sqlite3.Error, AppError) as e:
                first = first or e
        return first

    def _abandon_stale_sessions(self):
        with self._session_mu:
            try:
                self._release_orphan_reservations()
            except sqlite3.Error:
                pass
            try:
                self._reconcile_session_dirs()
            except (sqlite3.Error, OSError):
                pass

    @staticmethod
    def _resource_matches_request(res, req):
        if res["size"] != req["size"] or res["kind"] != _normalize_kind(req["kind"], res["mime_type"]):
            raise AppError(409, "上传幂等标识已用于其他文件")
        if (res["width"] != req["width"] or res["height"] != req["height"]
                or res["duration_ms"] != req["durationMs"]):
            raise AppError(409, "上传幂等标识已用于其他文件")

    def _remember_completed(self, user_id, identity, ready, req):
        sess = _Session(id=secrets.token_hex(12), user_id=user_id,
                        file_name=req["fileName"], kind=req["kind"], size=req["size"],
                        width=req["width"], height=req["height"],
                        duration_ms=req["durationMs"], identity=identity,
                        chunk_count=max(1, (req["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE))
        sess.complete = ready
        self._sessions[sess.id] = sess
        return sess

    def start_chunked(self, user_id, req):
        user_id = (user_id or "").strip()
        if not user_id:
            raise AppError(400, "资源不存在")
        req = dict(req)
        req["fileName"] = (req["fileName"] or "").strip()
        if req["fileName"] == "" or len(req["fileName"]) > 255:
            raise AppError(400, "文件名不能为空且不能超过 255 个字符")
        if req["size"] <= 0:
            raise AppError(400, "文件大小必须大于 0")
        with self._session_mu:
            self._expire_sessions()
            try:
                self._reconcile_session_dirs()
            except (sqlite3.Error, OSError):
                raise AppError(503, "上传会话恢复失败，请稍后重试")
            identity = _normalized_upload_key(req["idempotencyKey"]) or ""
            if identity != "":
                existing_sess = self._live_session_by_identity(user_id, identity)
                if existing_sess is not None:
                    if not existing_sess.matches_request(req):
                        raise AppError(409, "上传幂等标识已用于其他文件")
                    return existing_sess.info()
                existing = self._resource_by_upload_key(user_id, identity)
                if existing is not None:
                    self._resource_matches_request(existing, req)
                    if existing["status"] == "ready":
                        return self._remember_completed(user_id, identity, existing, req).info()
            active = sum(1 for sess in self._sessions.values()
                         if sess.user_id == user_id and sess.complete is None)
            if active >= CHUNK_MAX_PER_USER:
                raise AppError(429, "同时进行中的上传过多，请稍后重试",
                               code=42901, reason="rate_limited")
            session_id = secrets.token_hex(12)
            if identity == "":
                identity = session_id
            existing = self._resource_by_upload_key(user_id, identity)
            if existing is not None:
                self._resource_matches_request(existing, req)
            root = self._session_root()
            if not root:
                raise AppError(400, "上传会话无法创建")
            directory = os.path.join(root, session_id)
            os.makedirs(directory, mode=0o750, exist_ok=True)
            sess = _Session(id=session_id, user_id=user_id, file_name=req["fileName"],
                            kind=req["kind"], size=req["size"], width=req["width"],
                            height=req["height"], duration_ms=req["durationMs"],
                            identity=identity,
                            chunk_count=(req["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE,
                            dir=directory)
            try:
                sess.write_meta()
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            if existing is None:
                try:
                    day = self._reserve_chunked(user_id, req["size"], identity)
                except BaseException:
                    shutil.rmtree(directory, ignore_errors=True)
                    raise
                sess.day = day
                sess.reserved = True
                try:
                    sess.write_meta()
                except BaseException:
                    self._quota_release(user_id, day, req["size"], identity)
                    shutil.rmtree(directory, ignore_errors=True)
                    raise
            self._sessions[session_id] = sess
            return sess.info()

    def _publish_chunk(self, sess, index, data):
        expected = sess.chunk_size_at(index)
        if expected <= 0:
            raise AppError(400, "非法的分片序号")
        if len(data) < expected:
            raise AppError(400, f"分片 {index} 上传不完整，请重试")
        if len(data) > expected:
            raise AppError(400, f"分片 {index} 超过大小限制")
        fd, temp = tempfile.mkstemp(prefix=f".chunk-{index}-", dir=sess.dir)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, sess.chunk_path(index))
        except BaseException:
            try:
                os.remove(temp)
            except OSError:
                pass
            raise
        try:
            _sync_directory(sess.dir)
        except OSError:
            try:
                os.remove(sess.chunk_path(index))
            except OSError:
                pass
            raise

    def put_chunked(self, user_id, upload_id, index, data):
        user_id = (user_id or "").strip()
        with self._session_mu:
            self._expire_sessions()
            sess = self._sessions.get((upload_id or "").strip())
        if sess is None:
            raise AppError(404, "上传会话不存在或已过期，请重新导入")
        with sess.mu:
            if sess.user_id != user_id:
                raise AppError(404, "上传会话不存在或已过期，请重新导入")
            if sess.complete is not None:
                return
            if sess.completing:
                raise AppError(409, "上传正在完成，请稍候")
            if not sess.dir:
                raise AppError(404, "上传会话不存在或已过期，请重新导入")
            self._publish_chunk(sess, index, data)
            sess.created_at = time.time()
            try:
                sess.write_meta()
            except OSError:
                pass

    def _open_session_body(self, sess):
        if not sess.has_all_chunks():
            raise AppError(400, "上传文件不完整，请重新导入")
        fd, temp = tempfile.mkstemp(prefix=".assembled-", dir=sess.dir)
        os.fchmod(fd, 0o600)
        assembled = os.fdopen(fd, "w+b")
        try:
            copied = 0
            for i in range(sess.chunk_count):
                expected = sess.chunk_size_at(i)
                with open(sess.chunk_path(i), "rb") as chunk:
                    piece = chunk.read(expected)
                if len(piece) != expected:
                    raise AppError(400, "上传文件不完整，请重新导入")
                assembled.write(piece)
                copied += len(piece)
            if copied != sess.size:
                raise AppError(400, "上传文件不完整，请重新导入")
            assembled.flush()
            os.fsync(assembled.fileno())
            assembled.seek(0)
            return assembled, temp
        except BaseException:
            assembled.close()
            try:
                os.remove(temp)
            except OSError:
                pass
            raise

    def _promote_ready(self, res, reserve):
        identity = _quota_identity(res.get("upload_key"), res["id"])
        self._ensure_reservation(res["user_id"], identity, reserve)
        res["updated_at"] = _db_now()
        self._finalize_ready(res)
        self._commit_quota(res)
        return res

    def _complete_session_work(self, sess):
        identity = sess.identity
        existing = self._resource_by_upload_key(sess.user_id, identity)
        if existing is not None:
            if existing["status"] == "ready":
                self._commit_witness(sess.user_id, identity, sess.size)
                return existing
            if self._object_present(existing):
                res = self._promote_ready(
                    existing, lambda: self._reserve_retry(existing["user_id"], existing["size"], identity))
                if res["status"] == "ready":
                    self._commit_witness(sess.user_id, identity, sess.size)
                return res
            assembled, temp = self._open_session_body(sess)
            try:
                res = self._retry_owned(sess.user_id, existing["id"], existing["kind"],
                                        existing["mime_type"], sess.size, assembled)
            finally:
                assembled.close()
                try:
                    os.remove(temp)
                except OSError:
                    pass
            if res["status"] == "ready":
                self._quota_commit(sess.user_id, sess.size, identity)
            return res
        assembled, temp = self._open_session_body(sess)
        try:
            mime_type = _detect_uploaded_mime(assembled, sess.file_name, "")
            assembled.seek(0)
            res, created, err = self._store(sess.user_id, sess.kind, sess.file_name,
                                            mime_type, sess.size, sess.width, sess.height,
                                            sess.duration_ms, assembled, identity)
        finally:
            assembled.close()
            try:
                os.remove(temp)
            except OSError:
                pass
        self._finish_quota(sess.user_id, sess.day, sess.size, res, created, err, identity)
        if err is None and res is not None and res["status"] == "ready":
            self._quota_commit(sess.user_id, sess.size, identity)
        if err is not None:
            raise err
        return res

    def _complete_missing_session(self, user_id, upload_id):
        identity = (upload_id or "").strip()
        if identity != "":
            ready = self._resource_by_upload_key(user_id, identity)
            if ready is not None and ready["status"] == "ready":
                self._commit_witness(user_id, _quota_identity(ready.get("upload_key"), ready["id"]),
                                     ready["size"])
                return ready
        raise AppError(404, "上传会话不存在或已过期，请重新导入")

    def complete_chunked(self, user_id, upload_id):
        user_id = (user_id or "").strip()
        upload_id = (upload_id or "").strip()
        with self._session_mu:
            self._expire_sessions()
            sess = self._sessions.get(upload_id)
        if sess is None or sess.user_id != user_id:
            return self._complete_missing_session(user_id, upload_id)
        with sess.mu:
            if sess.complete is not None:
                return sess.complete
            sess.completing = True
            try:
                res = self._complete_session_work(sess)
            except BaseException as e:
                sess.completing = False
                raise
            if res is not None and res["status"] == "ready":
                sess.complete = res
                self._drop_session_files(sess)
                sess.completing = False
                return res
            sess.completing = False
            if res is not None and self._object_present(res):
                self._drop_session_files(sess)
            raise AppError(400, "上传文件不完整，请重新导入")