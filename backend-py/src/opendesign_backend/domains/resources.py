"""资源只读与文件交付：资源投影、配额常量与带 Range 的本地文件响应。"""
import re
import secrets
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path, PurePosixPath

from fastapi.responses import Response

from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from .prompts import local_user_id

# 本地工作区的运行时配额常量：本地存储不受云端配额约束。
STORED_FILE_GB = 999
DEFAULT_CANVAS_DOCUMENT_MB = 64
MAX_CANVAS_DOCUMENT_MB = 512

_RESOURCE_SELECT = (
    "SELECT id, user_id, kind, status, provider, endpoint, bucket, object_key, mime_type, "
    "size, width, height, duration_ms, e_tag, playback_status, playback_object_key, "
    "playback_error, error, created_at, updated_at FROM resources"
)
_INT64_MAX = (1 << 63) - 1
_DECIMAL = re.compile(r"^[+-]?[0-9]+$")


def require_user(conn):
    user_id = local_user_id(conn)
    if not user_id:
        raise AppError(401, "本地工作区尚未初始化")
    return user_id


def parse_positive_query_int(value, fallback):
    if value is None or value == "":
        return fallback
    if not _DECIMAL.match(value):
        raise AppError(400, "query parameter must be a positive integer")
    parsed = int(value)
    if parsed < 1 or parsed > _INT64_MAX:
        raise AppError(400, "query parameter must be a positive integer")
    return parsed


def _resource_json(row):
    (rid, user_id, kind, status, provider, endpoint, bucket, object_key, mime_type,
     size, width, height, duration_ms, etag, playback_status, playback_object_key,
     playback_error, error, created_at, updated_at) = row
    return {
        "id": rid or "", "userId": user_id or "", "kind": kind or "", "status": status or "",
        "provider": provider or "", "endpoint": endpoint or "", "bucket": bucket or "",
        "objectKey": object_key or "", "publicUrl": "", "mimeType": mime_type or "",
        "size": size or 0, "width": width or 0, "height": height or 0,
        "durationMs": duration_ms or 0, "etag": etag or "",
        "playbackStatus": playback_status or "", "playbackObjectKey": playback_object_key or "",
        "playbackError": playback_error or "", "error": error or "",
        "createdAt": format_ts(parse_ts(created_at)), "updatedAt": format_ts(parse_ts(updated_at)),
    }


def _resource_for_user(conn, user_id, resource_id):
    return conn.execute(
        _RESOURCE_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (resource_id, user_id)).fetchone()


def _blob_path(data_dir, object_key):
    trimmed = (object_key or "").strip()
    clean = PurePosixPath(trimmed)
    if (not trimmed or str(clean) in (".", "..") or clean.is_absolute()
            or ".." in clean.parts or "\\" in trimmed):
        raise AppError(500, "local resource object key is invalid")
    return Path(data_dir) / "resources" / str(clean)


def list_resources(conn, data_dir, user_id, page_size_raw):
    limit = parse_positive_query_int(page_size_raw, 200)
    if limit <= 0 or limit > 500:
        limit = 200
    rows = conn.execute(
        _RESOURCE_SELECT + " WHERE user_id = ? ORDER BY created_at desc LIMIT ?",
        (user_id, limit)).fetchall()
    if not rows:
        return None
    items = []
    for row in rows:
        item = _resource_json(row)
        if item["provider"] != "local":
            raise AppError(500, f"资源 {item['id']} 不属于本地存储")
        if item["status"] == "ready" and not _blob_path(data_dir, item["objectKey"]).is_file():
            raise AppError(500, f"资源 {item['id']} 的本地文件缺失")
        items.append(item)
    return items


def resource_detail(conn, user_id, resource_id):
    row = _resource_for_user(conn, user_id, resource_id)
    if row is None:
        raise AppError(404, "record not found")
    return _resource_json(row)


def storage_usage(conn, user_id):
    used = conn.execute(
        "SELECT COALESCE((SELECT SUM(physical_resources.size) FROM ("
        "SELECT MAX(size) AS size FROM resources WHERE user_id = ? AND status = ? "
        "GROUP BY COALESCE(NULLIF(provider, ''), 'local'), endpoint, bucket, object_key"
        ") AS physical_resources), 0)", (user_id, "ready")).fetchone()[0]
    limit_mb = DEFAULT_CANVAS_DOCUMENT_MB
    row = conn.execute(
        "SELECT value_json FROM system_settings WHERE key = ?",
        ("canvas_document_limit_mb",)).fetchone()
    if row is not None:
        try:
            parsed = int((row[0] or "").strip())
            if 0 <= parsed <= MAX_CANVAS_DOCUMENT_MB:
                limit_mb = parsed
        except ValueError:
            pass
    return {"usage": {"usedBytes": used, "totalBytes": STORED_FILE_GB * 1024 * 1024 * 1024},
            "canvasDocumentMB": limit_mb}


def _unix_nano(dt):
    delta = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000


def _response_etag(resource):
    value = (resource["etag"] or "").strip().strip('"')
    if value == "":
        updated = parse_ts(resource["_updated_raw"])
        value = f"{resource['id']}-{resource['size']}-{_unix_nano(updated)}"
    return '"' + value + '"'


def _if_none_match(header, etag):
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == "*" or candidate == etag:
            return True
    return False


def _normalize_single_byte_range(value):
    value = (value or "").strip()
    if len(value) > 128 or not value.startswith("bytes=") or "," in value:
        return ""
    spec = value[len("bytes="):]
    if "-" not in spec:
        return ""
    start, _, end = spec.partition("-")
    if (start == "" and end == "") or not _digits(start) or not _digits(end):
        return ""
    return "bytes=" + start + "-" + end


def _digits(value):
    return all("0" <= ch <= "9" for ch in value)


def _parse_normalized_byte_range(normalized, size):
    start_text, _, end_text = normalized[len("bytes="):].partition("-")
    if start_text == "":
        if not _DECIMAL.match(end_text):
            return None
        suffix = int(end_text)
        if suffix <= 0 or suffix > _INT64_MAX or size <= 0:
            return None
        if suffix > size:
            return 0, size - 1
        return size - suffix, size - 1
    if not _DECIMAL.match(start_text):
        return None
    start = int(start_text)
    if start > _INT64_MAX or start < 0:
        return None
    if end_text == "":
        if size <= 0 or start >= size:
            return None
        return start, size - 1
    if not _DECIMAL.match(end_text):
        return None
    end = int(end_text)
    if end > _INT64_MAX or start > end:
        return None
    if size <= 0 or start >= size:
        return None
    return start, min(end, size - 1)


def serve_resource_file(conn, data_dir, user_id, resource_id, method, headers, query):
    row = _resource_for_user(conn, user_id, resource_id)
    if row is None:
        raise AppError(404, "资源不存在")
    resource = _resource_json(row)
    resource["_updated_raw"] = row[19]
    if resource["status"] != "ready":
        raise AppError(400, "资源尚未上传完成")
    if resource["provider"] != "local":
        raise AppError(400, "资源不在本地存储中")
    etag = _response_etag(resource)
    # variant=playback 转码副本属 P5；未就绪时和播放资源缺失一样回落到原件。
    serve_etag = etag
    range_header = headers.get("range", "")
    if_range = (headers.get("if-range") or "").strip()
    if if_range and if_range != serve_etag:
        range_header = ""
    path = _blob_path(data_dir, resource["objectKey"])
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise AppError(404, "本地媒体文件不存在或已丢失")
    size = len(data)
    normalized = _normalize_single_byte_range(range_header)
    seekable = True
    content_range = ""
    if normalized:
        parsed = _parse_normalized_byte_range(normalized, size)
        if parsed is None:
            status, body, content_range = 416, b"", f"bytes */{size}"
            seekable = False
        else:
            start, end = parsed
            status, body = 206, data[start:end + 1]
            content_range = f"bytes {start}-{end}/{size}"
            seekable = False
    else:
        status, body = 200, data
    out = {}
    if resource["mimeType"].startswith("image/"):
        out["cache-control"] = "private, max-age=2592000, stale-while-revalidate=86400"
    else:
        out["cache-control"] = "private, no-cache"
    out["etag"] = serve_etag
    out["accept-ranges"] = "bytes"
    out["x-content-type-options"] = "nosniff"
    if resource["kind"] == "file":
        out["content-disposition"] = "attachment"
        out["content-security-policy"] = "sandbox"
    if _if_none_match(headers.get("if-none-match", ""), serve_etag):
        return Response(status_code=304, headers=out)
    mime = resource["mimeType"] or "application/octet-stream"
    if seekable:
        out["content-type"] = mime
        return _serve_content(method, headers, out, parse_ts(resource["_updated_raw"]), body)
    if content_range:
        out["content-range"] = content_range
    out["content-type"] = mime
    out["content-length"] = str(len(body))
    return Response(content=body, status_code=status, headers=out)


def serve_appearance_asset(conn, data_dir, resource, method, headers, query):
    # 外观资源按 slot 交付，同样走 Range 语义：无 ETag/If-None-Match，
    # Cache-Control 按 ?v（immutable/no-cache）、加 Referrer-Policy: no-referrer，Last-Modified 交给 _serve_content。
    if resource["provider"] != "local":
        raise AppError(400, "资源不在本地存储中")
    path = _blob_path(data_dir, resource["objectKey"])
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise AppError(404, "本地媒体文件不存在或已丢失")
    size = len(data)
    normalized = _normalize_single_byte_range(headers.get("range", ""))
    content_range = ""
    seekable = True
    if normalized:
        parsed = _parse_normalized_byte_range(normalized, size)
        if parsed is None:
            status, body, content_range = 416, b"", f"bytes */{size}"
            seekable = False
        else:
            start, end = parsed
            status, body = 206, data[start:end + 1]
            content_range = f"bytes {start}-{end}/{size}"
            seekable = False
    else:
        status, body = 200, data
    out = {}
    if query.get("v"):
        out["cache-control"] = "public, max-age=31536000, immutable"
    else:
        out["cache-control"] = "public, no-cache"
    out["accept-ranges"] = "bytes"
    out["referrer-policy"] = "no-referrer"
    out["x-content-type-options"] = "nosniff"
    mime = resource["mimeType"] or "application/octet-stream"
    if seekable:
        out["content-type"] = mime
        return _serve_content(method, headers, out, parse_ts(resource["_updated_raw"]), body)
    if content_range:
        out["content-range"] = content_range
    out["content-type"] = mime
    out["content-length"] = str(len(body))
    return Response(content=b"" if method == "HEAD" else body, status_code=status, headers=out)


def _is_zero_time(dt):
    return dt is None or dt.year == 1


def _serve_content(method, req_headers, out, modtime, data):
    size = len(data)
    if not _is_zero_time(modtime):
        out["last-modified"] = format_datetime(modtime.astimezone(timezone.utc), usegmt=True)
    done, range_req = _check_preconditions(method, req_headers, out, modtime)
    if done is not None:
        return done
    ctype = out.get("content-type", "")
    ranges, err = _parse_range(range_req, size)
    if err == "no_overlap":
        if size == 0:
            ranges = []
        else:
            out["content-range"] = f"bytes */{size}"
            return _serve_error(out, "invalid range: failed to overlap", 416)
    elif err is not None:
        return _serve_error(out, err, 416)
    if sum(length for _, length in ranges) > size:
        ranges = []
    code = 200
    body = data
    if len(ranges) == 1:
        start, length = ranges[0]
        body = data[start:start + length]
        code = 206
        out["content-range"] = f"bytes {start}-{start + length - 1}/{size}"
    elif len(ranges) > 1:
        boundary = secrets.token_hex(30)
        chunks = []
        for index, (start, length) in enumerate(ranges):
            prefix = ("\r\n" if index else "") + f"--{boundary}\r\n"
            part_headers = (f"Content-Range: bytes {start}-{start + length - 1}/{size}\r\n"
                            f"Content-Type: {ctype}\r\n\r\n")
            chunks.append(prefix.encode() + part_headers.encode() + data[start:start + length])
        body = b"".join(chunks) + f"\r\n--{boundary}--\r\n".encode()
        code = 206
        out["content-type"] = "multipart/byteranges; boundary=" + boundary
    out["accept-ranges"] = "bytes"
    out["content-length"] = str(len(body))
    return Response(content=b"" if method == "HEAD" else body, status_code=code, headers=out)


def _serve_error(out, text, code):
    for key in ("cache-control", "content-encoding", "etag", "last-modified"):
        out.pop(key, None)
    out["content-type"] = "text/plain; charset=utf-8"
    out["x-content-type-options"] = "nosniff"
    return Response(content=(text + "\n").encode(), status_code=code, headers=out)


def _scan_etag(value):
    value = value.strip()
    start = 2 if value.startswith("W/") else 0
    if len(value[start:]) < 2 or value[start] != '"':
        return "", ""
    for index in range(start + 1, len(value)):
        ch = value[index]
        code = ord(ch)
        if code == 0x21 or 0x23 <= code <= 0x7E or code >= 0x80:
            continue
        if ch == '"':
            return value[:index + 1], value[index + 1:]
        return "", ""
    return "", ""


def _check_if_match(req_headers, out):
    im = req_headers.get("if-match", "")
    if im == "":
        return None
    while True:
        im = im.strip()
        if not im:
            break
        if im[0] == ",":
            im = im[1:]
            continue
        if im[0] == "*":
            return True
        etag, im = _scan_etag(im)
        if etag == "":
            break
        if etag == out.get("etag", "") and etag.startswith('"'):
            return True
    return False


def _parse_http_date(value):
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None


def _check_if_unmodified_since(req_headers, modtime):
    ius = req_headers.get("if-unmodified-since", "")
    if ius == "" or _is_zero_time(modtime):
        return None
    parsed = _parse_http_date(ius)
    if parsed is None:
        return None
    return modtime.replace(microsecond=0) <= parsed


def _check_if_none_match(req_headers, out):
    inm = req_headers.get("if-none-match", "")
    if inm == "":
        return None
    while True:
        inm = inm.strip()
        if not inm:
            break
        if inm[0] == ",":
            inm = inm[1:]
            continue
        if inm[0] == "*":
            return False
        etag, inm = _scan_etag(inm)
        if etag == "":
            break
        if etag.removeprefix("W/") == out.get("etag", "").removeprefix("W/"):
            return False
    return True


def _check_if_modified_since(req_headers, modtime, method):
    if method not in ("GET", "HEAD"):
        return None
    ims = req_headers.get("if-modified-since", "")
    if ims == "" or _is_zero_time(modtime):
        return None
    parsed = _parse_http_date(ims)
    if parsed is None:
        return None
    return modtime.replace(microsecond=0) > parsed


def _check_if_range(req_headers, out, modtime, method):
    if method not in ("GET", "HEAD"):
        return None
    ir = req_headers.get("if-range", "")
    if ir == "":
        return None
    etag, _ = _scan_etag(ir)
    if etag != "":
        return etag == out.get("etag", "") and etag.startswith('"')
    if _is_zero_time(modtime):
        return False
    parsed = _parse_http_date(ir)
    if parsed is None:
        return False
    return int(modtime.timestamp()) == int(parsed.timestamp())


def _write_not_modified(out):
    for key in ("content-type", "content-length", "content-encoding"):
        out.pop(key, None)
    if out.get("etag"):
        out.pop("last-modified", None)
    return Response(status_code=304, headers=out)


def _check_preconditions(method, req_headers, out, modtime):
    ch = _check_if_match(req_headers, out)
    if ch is None:
        ch = _check_if_unmodified_since(req_headers, modtime)
    if ch is False:
        return Response(status_code=412, headers=out), ""
    inm = _check_if_none_match(req_headers, out)
    if inm is False:
        if method in ("GET", "HEAD"):
            return _write_not_modified(out), ""
        return Response(status_code=412, headers=out), ""
    if inm is None and _check_if_modified_since(req_headers, modtime, method) is False:
        return _write_not_modified(out), ""
    range_header = req_headers.get("range", "")
    if range_header and _check_if_range(req_headers, out, modtime, method) is False:
        range_header = ""
    return None, range_header


def _parse_int(text):
    if not _DECIMAL.match(text):
        return None
    value = int(text)
    if value > _INT64_MAX or value < -(1 << 63):
        return None
    return value


def _parse_range(spec, size):
    if spec == "":
        return [], None
    if not spec.startswith("bytes="):
        return [], "invalid range"
    body = spec[len("bytes="):]
    if body.count(",") + 1 > 200:
        return [], None
    ranges = []
    no_overlap = False
    for part in body.split(","):
        part = part.strip()
        if part == "":
            continue
        if "-" not in part:
            return [], "invalid range"
        start_text, _, end_text = part.partition("-")
        start_text, end_text = start_text.strip(), end_text.strip()
        if start_text == "":
            if end_text == "" or end_text[0] == "-":
                return [], "invalid range"
            suffix = _parse_int(end_text)
            if suffix is None or suffix < 0:
                return [], "invalid range"
            suffix = min(suffix, size)
            start = size - suffix
            ranges.append((start, size - start))
        else:
            start = _parse_int(start_text)
            if start is None or start < 0:
                return [], "invalid range"
            if start >= size:
                no_overlap = True
                continue
            if end_text == "":
                ranges.append((start, size - start))
            else:
                end = _parse_int(end_text)
                if end is None or start > end:
                    return [], "invalid range"
                end = min(end, size - 1)
                ranges.append((start, end - start + 1))
    if no_overlap and not ranges:
        return [], "no_overlap"
    return ranges, None