"""源侧素材准备：把本地归属素材换成网关上的公网 sourceURL。

读归属素材字节→校验归属/mime/大小/像素→经 unified /v1/media/uploads(+complete) 上传得公网 URL。
ffmpeg 音频保留属视频结果侧，随结果物化批；此处只做源准备。
"""
import base64
import hashlib
import struct

import httpx

from ...kernel.errors import AppError
from .. import resources

_IMAGE_MAX_BYTES = 30 << 20
_VIDEO_MAX_BYTES = 200 << 20
_IMAGE_MAX_PIXELS = 32_000_000


def _png_size(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    return 0, 0


def _jpeg_size(data):
    if data[:2] != b"\xff\xd8":
        return 0, 0
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return int(w), int(h)
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + seg_len
    return 0, 0


def image_dimensions(data):
    w, h = _png_size(data)
    if w and h:
        return w, h
    return _jpeg_size(data)


def _owned_media(conn, user_id, resource_id, data_dir, media_type):
    if not (resource_id or "").strip():
        raise AppError(400, "请先将素材导入素材库", reason="invalid_argument")
    row = resources._resource_for_user(conn, user_id, resource_id)
    if row is None:
        raise AppError(400, "请先将素材导入素材库", reason="invalid_argument")
    res = resources._resource_json(row)
    if res["provider"] not in ("", "local") or res["status"] != "ready":
        raise AppError(400, "超分素材未通过素材库归属校验", reason="invalid_argument")
    blob = resources._blob_path(data_dir, res["objectKey"])
    if not blob.is_file():
        raise AppError(400, "超分素材未通过素材库归属校验", reason="invalid_argument")
    data = blob.read_bytes()
    limit = _IMAGE_MAX_BYTES if media_type == "image" else _VIDEO_MAX_BYTES
    if len(data) > limit:
        raise AppError(400, "素材大小超出限制", reason="invalid_argument")
    width, height = res["width"], res["height"]
    if media_type == "image":
        pw, ph = image_dimensions(data)
        width, height = pw or width, ph or height
        if width <= 0 or height <= 0:
            raise AppError(400, "图片无法读取或超过 3200 万像素", reason="invalid_argument")
        if width * height > _IMAGE_MAX_PIXELS:
            raise AppError(400, "图片无法读取或超过 3200 万像素", reason="invalid_argument")
    return res, data, width, height


async def _upload_bytes(client, data, mime, media_type, allow_http_test=False):
    sha = hashlib.sha256(data).hexdigest()
    create = await client.legacy_json("POST", "/media/uploads",
                                      {"kind": media_type, "bytes": len(data), "mime": mime, "sha256": sha})
    upload_url = create.get("upload_url") or ""
    ticket = create.get("ticket") or ""
    if not upload_url or not ticket:
        raise RuntimeError("素材上传接口声明无效")
    async with httpx.AsyncClient(timeout=client.timeout, trust_env=False) as http:
        resp = await http.put(upload_url, content=data)
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"素材上传失败（HTTP {resp.status_code}）")
    complete = await client.legacy_json("POST", "/media/uploads/complete", {"ticket": ticket})
    url = complete.get("url") or ""
    if not url:
        raise RuntimeError("素材上传未完成")
    return url


async def hydrate_owned_media(conn, user_id, resource_id, client, data_dir, media_type,
                              allow_http_test=False, uploader=None):
    """返回 {sourceURL,width,height,durationSeconds,mime,bytes}。uploader 可注入便于测试。"""
    res, data, width, height = _owned_media(conn, user_id, resource_id, data_dir, media_type)
    upload = uploader or _upload_bytes
    url = await upload(client, data, res["mimeType"], media_type, allow_http_test)
    return {"sourceURL": url, "width": width, "height": height,
            "durationSeconds": (res["durationMs"] or 0) / 1000.0,
            "mime": res["mimeType"], "bytes": len(data)}


def owned_media_data_url(conn, user_id, resource_id, data_dir, media_type):
    """把素材库里的本地素材读成 data URI。

    用户自己的处理渠道（如 fal 图片超分）可以直接收内联素材，不必先把素材公开化；
    视频体量太大，仍需要公开链接。
    """
    res, data, _width, _height = _owned_media(conn, user_id, resource_id, data_dir, media_type)
    mime = res["mimeType"] or "application/octet-stream"
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")