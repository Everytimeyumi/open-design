"""媒体物化。

图片 URL 结果必须下载成 bytes 再持久化：跳过 data:image/；校验可下载 URL；下载
（同源保留 provider auth，外部 CDN 不带 auth）；检测 MIME 必须 image/*（拒 json/text）；
转 dataUrl。storage-v2 落盘随 B8 存储层。
"""
import base64

import httpx

from ..operations.errors import internal_error

_MAGIC = [(b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
          (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"), (b"RIFF", "image/webp")]


def _detect_mime(data, content_type):
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            if mime == "image/webp" and data[8:12] != b"WEBP":
                continue
            return mime
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct


def _is_public_media_url(value):
    return value.startswith("http://") or value.startswith("https://")


async def materialize_image_data_urls(images, config=None):
    config = config or {}
    result = []
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        for image in images:
            value = (image.get("dataUrl") or "").strip()
            if value.startswith("data:image/"):
                result.append(dict(image))
                continue
            if not _is_public_media_url(value):
                raise internal_error("invalid_media_url", "图片接口没有返回可下载的图片")
            resp = await client.get(value)
            if resp.status_code >= 400:
                raise internal_error("download_failed", f"图片结果下载失败：{resp.status_code}")
            data = resp.content
            mime = _detect_mime(data, resp.headers.get("content-type"))
            if not data or "json" in mime or mime.startswith("text/") or not mime.startswith("image/"):
                raise internal_error("invalid_media", f"图片结果无效：{mime}")
            item = dict(image)
            item["dataUrl"] = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
            item["mimeType"] = mime
            result.append(item)
    return result


def _detect_video_mime(data, content_type):
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct


async def materialize_video_resources(videos, conn, data_dir, user_id, config=None):
    """视频 URL→下载→video MIME 校验→store_resource→resourceId（bytes 落盘，不入 result_json）。"""
    from .. import resource_store
    result = []
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        for video in videos:
            value = (video.get("url") or video.get("dataUrl") or "").strip()
            item = dict(video)
            if not _is_public_media_url(value):
                raise internal_error("invalid_media_url", "视频接口没有返回可下载的视频")
            resp = await client.get(value)
            if resp.status_code >= 400:
                raise internal_error("download_failed", f"视频结果下载失败：{resp.status_code}")
            data = resp.content
            mime = _detect_video_mime(data, resp.headers.get("content-type"))
            if not data or not mime.startswith("video/"):
                raise internal_error("invalid_media", f"视频结果无效：{mime}")
            stored = resource_store.store_resource(conn, data_dir, user_id, data, mime, "video")
            item["resourceId"] = stored["resourceId"]
            item["mimeType"] = mime
            item.pop("url", None)
            result.append(item)
    return result


_AUDIO_MIME_BY_FORMAT = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/opus",
                         "aac": "audio/aac", "flac": "audio/flac", "pcm": "audio/pcm"}


def _detect_audio_mime(data, content_type):
    """音频 MIME：只认 audio/*，不套用图片的 magic 列表。"""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith("audio/"):
        return ct
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:3] == b"ID3" or data[:2] == b"\xff\xfb" or data[:2] == b"\xff\xf3":
        return "audio/mpeg"
    if data[:4] == b"fLaC":
        return "audio/flac"
    if data[:4] == b"OggS":
        return "audio/opus"
    return ct


async def materialize_audio_resource(audio, conn, data_dir, user_id, config=None):
    """音频 dataUrl/URL→下载→audio MIME 校验→store_resource→resourceId。

    复用图片的 magic 检测会误判，这里单独判定并拒绝 json/text 等非音频内容。
    """
    from .. import resource_store
    item = dict(audio or {})
    value = (item.get("dataUrl") or item.get("url") or "").strip()
    if value.startswith("data:"):
        data, mime = _decode_audio_data_url(value)
    elif _is_public_media_url(value):
        async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
            resp = await client.get(value)
        if resp.status_code >= 400:
            raise internal_error("download_failed", f"音频结果下载失败：{resp.status_code}")
        data = resp.content
        mime = _detect_audio_mime(data, resp.headers.get("content-type"))
    else:
        raise internal_error("invalid_media_url", "音频接口没有返回可下载的音频")
    if not data or not mime.startswith("audio/"):
        raise internal_error("invalid_media", f"音频结果无效：{mime}")
    stored = resource_store.store_resource(conn, data_dir, user_id, data, mime, "audio")
    item["resourceId"] = stored["resourceId"]
    item["mimeType"] = mime
    item["bytes"] = stored.get("size") or len(data)
    item.pop("dataUrl", None)
    item.pop("url", None)
    return item


def _decode_audio_data_url(value):
    import base64
    header, _, payload = value.partition(",")
    mime = header[5:].split(";")[0].strip().lower()
    try:
        data = base64.b64decode(payload)
    except (TypeError, ValueError):
        raise internal_error("invalid_media", "音频结果无效：data URL 无法解码")
    return data, mime