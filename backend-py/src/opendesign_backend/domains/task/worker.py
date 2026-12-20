"""task worker·图片执行。

读任务 input_json→run_image_task 上游调用→result_json/status=succeeded/completed_at 落库。
租约领取/续租/并发循环/恢复/视频轮询随 B8 后续；本核心承接 canvas_image 任务执行。
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess

from ..generation import executor as generation_executor
from ..projects import _tx
from ...runtime.dbutil import _db_now


def _failure_values(err, stage="生成失败"):
    from ..failure.runtime import failure_columns
    return failure_columns(err, stage)


def _task_row(conn, user_id, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                       (task_id, user_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


def _params_from_input(input_, config=None):
    """从任务输入解析图片参数（size / quality / count）。

    input_ 可以是 input_json 原文字符串，也可以是已解析的 dict；config 为执行器解析出的渠道配置，
    用于兜底——尺寸与质量通常只落在 config 里（例如 config.size），只读 metadata 会静默丢参。
    """
    if isinstance(input_, str):
        try:
            input_ = json.loads(input_) if input_ else {}
        except ValueError:
            input_ = {}
    if not isinstance(input_, dict):
        input_ = {}
    meta = input_.get("metadata") or {}
    params = {}
    for key in ("size", "quality", "count"):
        # 顺序：节点 metadata → 任务顶层 → 任务自带 config → 执行器解析出的渠道 config
        for source in (meta, input_, input_.get("config") or {}, config or {}):
            if isinstance(source, dict) and source.get(key) is not None:
                params[key] = source[key]
                break
    return params


_UPSTREAM_IMAGE_DATA_URL_MAX_BYTES = 400 * 1024


def _transcode_image_for_upstream(data):
    """把大参考图转成适中尺寸的 JPEG，避免 base64 后超过上游请求体上限。"""
    ffmpeg = shutil.which(os.environ.get("OPENDESIGN_FFMPEG_PATH") or os.environ.get("CANVAS_FFMPEG_PATH") or "ffmpeg")
    if not ffmpeg:
        return b""
    try:
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-i", "pipe:0",
             "-vf", "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease",
             "-frames:v", "1", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-pix_fmt", "yuvj420p", "pipe:1"],
            input=data, capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return b""
    return result.stdout if result.returncode == 0 and result.stdout else b""


def _compact_image_data_url(data, mime):
    if len(data) > _UPSTREAM_IMAGE_DATA_URL_MAX_BYTES:
        compacted = _transcode_image_for_upstream(data)
        if compacted:
            data, mime = compacted, "image/jpeg"
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")


def _compact_data_url(value):
    if len(value) <= _UPSTREAM_IMAGE_DATA_URL_MAX_BYTES * 4 // 3:
        return value
    header, sep, payload = value.partition(",")
    if not sep or ";base64" not in header:
        return value
    mime = header[5:].split(";", 1)[0].strip() or "image/png"
    try:
        data = base64.b64decode(payload, validate=False)
    except (ValueError, TypeError):
        return value
    return _compact_image_data_url(data, mime)


_MODELSCOPE_UPLOAD_TYPE = "AIGC_MUSE_IMG_PRIVATEZONE"


def _modelscope_upload_origin(config):
    from urllib.parse import urlparse

    base = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme and parsed.netloc and not host.endswith("modelscope.cn"):
        return f"{parsed.scheme}://{parsed.netloc}"
    return "https://modelscope.cn"


def _modelscope_response_field(payload, name):
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key.lower() == name.lower() and isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            found = _modelscope_response_field(value, name)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _modelscope_response_field(item, name)
            if found:
                return found
    return ""


def _modelscope_response_error(payload):
    if not isinstance(payload, dict):
        return ""
    body = payload.get("Data") if isinstance(payload.get("Data"), dict) else payload
    failed = body.get("success") is False or payload.get("success") is False
    message = body.get("message") or body.get("Message") or payload.get("message") or payload.get("Message") or ""
    return str(message).strip() if failed and message else ""


def _modelscope_upload_target_allowed(url):
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.username or parsed.password:
        return False
    if parsed.scheme == "https":
        return host.endswith(".aliyuncs.com") or host in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme == "http":
        return host in ("127.0.0.1", "localhost", "::1")
    return False


async def _modelscope_upload_data_url(config, data_url):
    """把本地图片 data URL 上传到 ModelScope 媒体存储，换取上游可读取的 HTTPS 地址。"""
    from urllib.parse import unquote

    import httpx

    from ..operations.errors import internal_error

    header, sep, payload = data_url.partition(",")
    if not sep or ";base64" not in header:
        raise internal_error("reference_upload_failed", "ModelScope 参考图数据格式无效")
    mime = header[5:].split(";", 1)[0].strip() or "image/png"
    try:
        data = base64.b64decode(payload, validate=False)
    except (ValueError, TypeError):
        raise internal_error("reference_upload_failed", "ModelScope 参考图数据格式无效")
    api_key = (config.get("apiKey") or "").strip()
    if not api_key:
        raise internal_error("missing_api_key", "无法解析系统渠道配置")
    origin = _modelscope_upload_origin(config)
    headers = {
        "Authorization": "Bearer " + api_key,
        "Cookie": "m_session_id=" + api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}.get(mime, "png")
    file_name = "opendesign-" + hashlib.sha256(data).hexdigest()[:16] + "." + ext
    async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
        resp = await client.post(origin + "/api/v1/rm/uploadUrl", headers=headers,
                                 json={"FileName": file_name, "Type": _MODELSCOPE_UPLOAD_TYPE})
        try:
            body = resp.json()
        except ValueError:
            body = {}
        upload_url = _modelscope_response_field(body, "UploadUrl")
        if resp.status_code >= 400 or not upload_url:
            reason = _modelscope_response_error(body) or f"HTTP {resp.status_code}"
            raise internal_error("reference_upload_failed", f"ModelScope 参考图上传准备失败：{reason}")
        if not _modelscope_upload_target_allowed(upload_url):
            raise internal_error("reference_upload_failed", "ModelScope 返回的上传地址不受信任")
        put_resp = await client.put(upload_url, content=data,
                                    headers={"Content-Type": "application/octet-stream", "x-oss-meta-author": "aliy"})
        if put_resp.status_code >= 400:
            raise internal_error("reference_upload_failed",
                                 f"ModelScope 参考图上传失败（HTTP {put_resp.status_code}）")
        download_resp = await client.post(
            origin + "/api/v1/rm/downloadUrl", headers=headers,
            json={"FileUrl": unquote(upload_url.split("?", 1)[0]), "Type": _MODELSCOPE_UPLOAD_TYPE})
        try:
            download_body = download_resp.json()
        except ValueError:
            download_body = {}
        download_url = _modelscope_response_field(download_body, "DownloadUrl")
        if download_resp.status_code >= 400 or not download_url:
            reason = _modelscope_response_error(download_body) or f"HTTP {download_resp.status_code}"
            raise internal_error("reference_upload_failed", f"ModelScope 参考图地址获取失败：{reason}")
        if not download_url.lower().startswith(("http://", "https://")):
            raise internal_error("reference_upload_failed", "ModelScope 返回的参考图地址无效")
        return download_url


async def _modelscope_hosted_reference_url(config, url):
    if url.startswith(("http://", "https://")):
        return url
    if url.startswith("data:"):
        return await _modelscope_upload_data_url(config, url)
    return url


def _reference_image_urls(conn, user_id, references, data_dir, compact_images=False):
    """把参考图解析成上游可直接使用的 URL 列表（data URL 或 http(s) 链接）。

    参考图在任务输入里可能只有 storageKey（本地资源），必须读回字节再转 data URL；
    解析不出任何一张时返回空列表，由调用方决定报错，避免「静默丢弃参考图」。
    """
    from .. import resources as resources_domain

    urls = []
    for media in references or []:
        if not isinstance(media, dict):
            continue
        for field in ("dataUrl", "url"):
            value = (media.get(field) or "").strip()
            if compact_images and value.startswith("data:"):
                value = _compact_data_url(value)
            if value.startswith("data:") or value.startswith("http://") or value.startswith("https://"):
                urls.append(value)
                break
        else:
            key = (media.get("storageKey") or "").strip()
            if not key.startswith("resource:") or not data_dir:
                continue
            row = conn.execute(
                "SELECT object_key, mime_type, status FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                (key[len("resource:"):], user_id)).fetchone()
            if row is None or (row[2] or "") != "ready":
                continue
            path = resources_domain._blob_path(data_dir, row[0] or "")
            if not path.is_file():
                continue
            mime = (row[1] or media.get("type") or "image/png").strip()
            data = path.read_bytes()
            if compact_images:
                urls.append(_compact_image_data_url(data, mime))
            else:
                urls.append("data:" + mime + ";base64," + base64.b64encode(data).decode("ascii"))
    return urls


def _size_mismatch_warning(requested, images):
    """请求尺寸与上游实际返回不一致时给出提示（不阻断生成）。

    requested 形如 `1024x1024`（像素）或 `1:1`（比例）；只做提示，避免用户以为尺寸已生效。
    """
    value = (requested or "").strip().lower().replace("*", "x")
    if not value or not images:
        return None
    first = images[0] if isinstance(images[0], dict) else {}
    width, height = first.get("width") or 0, first.get("height") or 0
    if not width or not height:
        return None
    actual = f"{width}x{height}"
    if "x" in value:
        try:
            want_w, want_h = (int(part) for part in value.split("x", 1))
        except ValueError:
            return None
        matched = want_w == width and want_h == height
    elif ":" in value:
        try:
            ratio_w, ratio_h = (int(part) for part in value.split(":", 1))
        except ValueError:
            return None
        matched = abs((width / height) - (ratio_w / ratio_h)) < 0.02
    else:
        return None
    if matched:
        return None
    return {"code": "size_mismatch", "message": f"请求尺寸 {value}，上游实际返回 {actual}",
            "requested": value, "actual": actual}


def _decrypted_input(task, data_dir):
    raw = task.get("input_json") or ""
    if data_dir:
        from .. import localcrypto
        raw = localcrypto.decrypt_input_json(raw, data_dir)
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}


def _materialize_image_outputs(conn, data_dir, user_id, task_id, images):
    if not data_dir:
        return images
    from .. import resource_store
    from ..projects import _rows

    materialized = []
    now = _db_now()
    for index, image in enumerate(images):
        item = dict(image)
        data_url = (item.get("dataUrl") or "").strip()
        resource_id = (item.get("resourceId") or "").strip()
        if not resource_id:
            if not data_url.startswith("data:"):
                materialized.append(item)
                continue
            stored = resource_store.store_data_url(conn, data_dir, user_id, data_url, "image")
            resource_id = stored["resourceId"]
        resources = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? AND status = 'ready' LIMIT 1",
                          (resource_id, user_id))
        if not resources:
            materialized.append(item)
            continue
        resource = resources[0]
        effect_key = "materialize:" + task_id + ":" + str(index)
        asset_id = "generation_" + hashlib.sha256(effect_key.encode("utf-8")).hexdigest()
        payload = {
            "id": asset_id,
            "kind": "image",
            "title": "生成结果",
            "coverUrl": "/api/resources/" + resource_id + "/file",
            "tags": [],
            "source": "生成任务",
            "metadata": {"generationEffectKey": effect_key, "taskId": task_id, "outputIndex": index},
            "data": {
                "dataUrl": "/api/resources/" + resource_id + "/file",
                "storageKey": "resource:" + resource_id,
                "width": resource.get("width") or 1,
                "height": resource.get("height") or 1,
                "bytes": resource["size"],
                "mimeType": resource["mime_type"],
            },
        }
        item.pop("dataUrl", None)
        item.update({"resourceId": resource_id, "mimeType": resource["mime_type"],
                     "width": resource.get("width"), "height": resource.get("height")})
        output = {"outputIndex": index, "mediaType": "image", "resourceId": resource_id,
                  "providerArtifactRef": "resource:" + resource_id,
                  "materializedAssetId": asset_id, "effectKey": effect_key}
        with _tx(conn):
            conn.execute(
                "INSERT INTO assets (id, user_id, kind, category, status, title, payload_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "kind=excluded.kind, category=excluded.category, status=excluded.status, "
                "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                (asset_id, user_id, "image", "generation", "ready", "生成结果",
                 json.dumps(payload, ensure_ascii=False), now, now))
            conn.execute(
                "INSERT OR REPLACE INTO results (id, user_id, task_id, kind, payload, created_at) "
                "VALUES (?,?,?,?,?,?)",
                ("generation_output_" + task_id + "_" + str(index), user_id, task_id,
                 "generation_output", json.dumps(output, ensure_ascii=False), now))
        materialized.append(item)
    return materialized


def _materialize_video_outputs(conn, data_dir, user_id, task_id, videos):
    """视频资源落库后补齐 generation_output 与 asset，供任务详情/绑定画布消费。"""
    if not data_dir:
        return videos
    from ..projects import _rows

    materialized = []
    now = _db_now()
    for index, video in enumerate(videos):
        item = dict(video)
        resource_id = (item.get("resourceId") or "").strip()
        if not resource_id:
            materialized.append(item)
            continue
        resources = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? AND status = 'ready' LIMIT 1",
                          (resource_id, user_id))
        if not resources:
            materialized.append(item)
            continue
        resource = resources[0]
        effect_key = "materialize:" + task_id + ":" + str(index)
        asset_id = "generation_" + hashlib.sha256(effect_key.encode("utf-8")).hexdigest()
        content_url = "/api/resources/" + resource_id + "/file"
        payload = {
            "id": asset_id,
            "kind": "video",
            "title": "生成结果",
            "coverUrl": content_url,
            "tags": [],
            "source": "生成任务",
            "metadata": {"generationEffectKey": effect_key, "taskId": task_id, "outputIndex": index},
            "data": {
                "url": content_url,
                "storageKey": "resource:" + resource_id,
                "width": resource.get("width") or 0,
                "height": resource.get("height") or 0,
                "durationMs": resource.get("duration_ms") or 0,
                "bytes": resource["size"],
                "mimeType": resource["mime_type"],
            },
        }
        item.pop("url", None)
        item.update({"resourceId": resource_id, "mimeType": resource["mime_type"]})
        output = {"outputIndex": index, "mediaType": "video", "resourceId": resource_id,
                  "providerArtifactRef": "resource:" + resource_id,
                  "materializedAssetId": asset_id, "effectKey": effect_key}
        with _tx(conn):
            conn.execute(
                "INSERT INTO assets (id, user_id, kind, category, status, title, payload_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "kind=excluded.kind, category=excluded.category, status=excluded.status, "
                "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                (asset_id, user_id, "video", "generation", "ready", "生成结果",
                 json.dumps(payload, ensure_ascii=False), now, now))
            conn.execute(
                "INSERT OR REPLACE INTO results (id, user_id, task_id, kind, payload, created_at) "
                "VALUES (?,?,?,?,?,?)",
                ("generation_output_" + task_id + "_" + str(index), user_id, task_id,
                 "generation_output", json.dumps(output, ensure_ascii=False), now))
        materialized.append(item)
    return materialized


def _materialize_audio_outputs(conn, data_dir, user_id, task_id, audios):
    """音频资源落库后补齐 generation_output 与 asset，供任务详情/绑定画布消费。"""
    if not data_dir:
        return audios
    from ..projects import _rows

    materialized = []
    now = _db_now()
    for index, audio in enumerate(audios):
        item = dict(audio)
        resource_id = (item.get("resourceId") or "").strip()
        if not resource_id:
            materialized.append(item)
            continue
        resources = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? AND status = 'ready' LIMIT 1",
                          (resource_id, user_id))
        if not resources:
            materialized.append(item)
            continue
        resource = resources[0]
        effect_key = "materialize:" + task_id + ":" + str(index)
        asset_id = "generation_" + hashlib.sha256(effect_key.encode("utf-8")).hexdigest()
        content_url = "/api/resources/" + resource_id + "/file"
        payload = {
            "id": asset_id,
            "kind": "audio",
            "title": "生成结果",
            "coverUrl": content_url,
            "tags": [],
            "source": "生成任务",
            "metadata": {"generationEffectKey": effect_key, "taskId": task_id, "outputIndex": index},
            "data": {
                "url": content_url,
                "storageKey": "resource:" + resource_id,
                "durationMs": resource.get("duration_ms") or 0,
                "bytes": resource["size"],
                "mimeType": resource["mime_type"],
            },
        }
        item.pop("dataUrl", None)
        item.update({"resourceId": resource_id, "mimeType": resource["mime_type"],
                     "bytes": resource["size"], "storageKey": "resource:" + resource_id,
                     "url": content_url})
        output = {"outputIndex": index, "mediaType": "audio", "resourceId": resource_id,
                  "providerArtifactRef": "resource:" + resource_id,
                  "materializedAssetId": asset_id, "effectKey": effect_key}
        with _tx(conn):
            conn.execute(
                "INSERT INTO assets (id, user_id, kind, category, status, title, payload_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "kind=excluded.kind, category=excluded.category, status=excluded.status, "
                "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                (asset_id, user_id, "audio", "generation", "ready", "生成结果",
                 json.dumps(payload, ensure_ascii=False), now, now))
            conn.execute(
                "INSERT OR REPLACE INTO results (id, user_id, task_id, kind, payload, created_at) "
                "VALUES (?,?,?,?,?,?)",
                ("generation_output_" + task_id + "_" + str(index), user_id, task_id,
                 "generation_output", json.dumps(output, ensure_ascii=False), now))
        materialized.append(item)
    return materialized


def repair_missing_audio_outputs(conn, data_dir, task_id=None, user_id=None):
    """补齐历史成功音频任务缺失的 generation_output 与素材行（幂等）。"""
    if not data_dir:
        return 0
    from ..projects import _rows

    clauses = ["type = 'canvas_audio'", "status = 'succeeded'",
               "NOT EXISTS (SELECT 1 FROM results r WHERE r.task_id = tasks.id AND r.kind = 'generation_output')"]
    params = []
    if task_id:
        clauses.append("id = ?")
        params.append(task_id)
    if user_id:
        clauses.append("user_id = ?")
        params.append(user_id)
    rows = _rows(conn, "SELECT id, user_id, result_json FROM tasks WHERE " + " AND ".join(clauses), params)
    repaired = 0
    for row in rows:
        try:
            result = json.loads(row["result_json"] or "{}")
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        audios = result.get("audios")
        items = [item for item in audios if isinstance(item, dict) and (item.get("resourceId") or "").strip()] \
            if isinstance(audios, list) else []
        audio = result.get("audio")
        if not items and isinstance(audio, dict) and (audio.get("resourceId") or "").strip():
            items = [audio]
        if not items:
            continue
        before = conn.execute(
            "SELECT COUNT(*) FROM results WHERE task_id = ? AND kind = 'generation_output'",
            (row["id"],)).fetchone()[0]
        _materialize_audio_outputs(conn, data_dir, row["user_id"], row["id"], items)
        after = conn.execute(
            "SELECT COUNT(*) FROM results WHERE task_id = ? AND kind = 'generation_output'",
            (row["id"],)).fetchone()[0]
        repaired += max(0, after - before)
    return repaired


async def execute_text_task(conn, user_id, task_id, data_dir=None):
    from .. import textreplay

    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    config = dict(input_.get("config") or {})
    config.setdefault("model", task.get("model") or "")
    config["protocol"] = (config.get("interfaceType") or config.get("protocol") or "").strip()
    input_["prompt"] = input_.get("prompt") or task.get("prompt") or ""
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        references = input_.get("referenceImages") or []
        if references:
            # 识图任务的参考图此前被静默丢弃（模型收到的是纯文本），反推出来的是凭提示词编的内容。
            from ..operations.errors import internal_error
            cap_text = ((config.get("capabilityConfig") or {}).get("text") or {})
            max_images = (cap_text.get("references") or {}).get("maxImages") or 0
            urls = _reference_image_urls(conn, user_id, references, data_dir)
            if not urls:
                raise internal_error("reference_unavailable", "参考图片无法读取，识图模型看不到图片")
            input_["textImages"] = urls[:max_images] if max_images >= 1 else urls
        result = await generation_executor.run_text_task(
            config, input_, on_delta=lambda delta: textreplay.append(conn, user_id, task_id, delta))
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ?, lease_owner = '', lease_expires_at = NULL, "
                         "updated_at = ? WHERE id = ? AND user_id = ? AND status = 'running'",
                         (message, error_code, diagnostics, _db_now(), _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, text_draft = '', error = '', completed_at = ?, "
                     "lease_owner = '', lease_expires_at = NULL, updated_at = ? "
                     "WHERE id = ? AND user_id = ? AND status = 'running'",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    textreplay._finalize(conn, task_id, "succeeded")
    return result


async def execute_image_task(conn, user_id, task_id, config, data_dir=None):
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    params = _params_from_input(_decrypted_input(task, data_dir), config)
    if _decrypted_input(task, data_dir).get("referenceImages"):
        # 同步 OpenAI 图片接口（/images/generations）没有参考图字段，提交了也会被静默丢弃 → 明确报错。
        from ..operations.errors import internal_error
        raise internal_error("reference_unsupported",
                             "当前渠道的图片接口不支持参考图，请切换支持参考图的渠道或去掉参考图后重新生成")
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        result = await generation_executor.run_image_task(config, task["prompt"], params,
                                                          submission_key=task_id)
        from ..media import materialize as media_materialize
        result["images"] = _materialize_image_outputs(
            conn, data_dir, user_id, task_id,
            await media_materialize.materialize_image_data_urls(result.get("images") or [], config))
        warning = _size_mismatch_warning(params.get("size") or (config or {}).get("size"),
                                         result.get("images") or [])
        if warning:
            result["warnings"] = [warning]
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result


async def execute_video_task(conn, user_id, task_id, config, create_path, create_body,
                             poll_path_template, interval=2.0, max_attempts=60, data_dir=None):
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        from ..generation import video as generation_video
        result = await generation_video.run_video_task(config, create_path, create_body,
                                                       poll_path_template, "video", interval, max_attempts)
        if data_dir:
            from ..media import materialize as media_materialize
            result["videos"] = _materialize_video_outputs(
                conn, data_dir, user_id, task_id,
                await media_materialize.materialize_video_resources(
                    result.get("videos") or [], conn, data_dir, user_id, config))
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result


async def execute_token_plan_image_task(conn, user_id, task_id, config, data_dir=None):
    """阿里云 Token Plan 图片：原生 multimodal-generation 同步出图 → 物化。

    任务状态机与 execute_image_task 一致；只有上游调用与响应解析换成本地原生协议。
    """
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    params = _params_from_input(input_, config)
    if input_.get("referenceImages"):
        # Token Plan 图片走原生 multimodal-generation，本执行器未接线参考图 → 明确报错而非静默丢弃。
        from ..operations.errors import internal_error
        raise internal_error("reference_unsupported",
                             "当前渠道的图片接口不支持参考图，请切换支持参考图的渠道或去掉参考图后重新生成")
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        result = await generation_executor.run_token_plan_image_task(config, task["prompt"], params)
        from ..media import materialize as media_materialize
        images = [{"dataUrl": (img.get("url") or img.get("dataUrl") or ""), "kind": "image"}
                  for img in (result.get("images") or [])]
        result["images"] = _materialize_image_outputs(
            conn, data_dir, user_id, task_id,
            await media_materialize.materialize_image_data_urls(images, config))
        warning = _size_mismatch_warning(params.get("size") or (config or {}).get("size"),
                                         result.get("images") or [])
        if warning:
            result["warnings"] = [warning]
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result


async def execute_token_plan_video_task(conn, user_id, task_id, config, data_dir=None,
                                        interval=3.0, max_attempts=300):
    """阿里云 Token Plan 视频：原生 video-synthesis 异步任务 → 轮询 → mp4 物化。"""
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    params = _params_from_input(_decrypted_input(task, data_dir), config)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        from ..generation import video as generation_video
        result = await generation_video.run_token_plan_video_task(
            config, task["prompt"], params, interval=interval, max_attempts=max_attempts)
        provider_request_id = (result.get("providerRequestId") or "").strip()
        if provider_request_id:
            conn.execute("UPDATE tasks SET provider_request_id = ? WHERE id = ? AND user_id = ?",
                         (provider_request_id, task_id, user_id))
            conn.commit()
        if data_dir:
            from ..media import materialize as media_materialize
            result["videos"] = _materialize_video_outputs(
                conn, data_dir, user_id, task_id,
                await media_materialize.materialize_video_resources(
                    result.get("videos") or [], conn, data_dir, user_id, config))
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result

# ModelScope 异步生图实测单张 3~5 分钟（批量更慢）。run_video_task 的默认预算是 60×2s=120s，
# 复用到图片会把仍在生成的任务判成「生成轮询超时」，批量生成时就会在画布上留下一个失败子节点。
ASYNC_IMAGE_POLL_INTERVAL = 3.0
ASYNC_IMAGE_POLL_MAX_ATTEMPTS = 300  # 约 15 分钟，与 Token Plan 视频的分钟级预算一致


async def execute_async_image_task(conn, user_id, task_id, config, data_dir=None):
    """ModelScope 异步生图：create(X-ModelScope-Async-Mode)→poll(X-ModelScope-Task-Type)→
    output_images 物化。任务状态机与 execute_image_task 一致。"""
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    params = _params_from_input(input_, config)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        from ..generation import video as generation_video
        from ..protocol import builtin as protocol_builtin
        if input_.get("mask") is not None:
            # ModelScope 图片接口只有 image_url，没有蒙版字段：静默丢弃会生成出与涂抹区域无关的结果。
            from ..operations.errors import internal_error
            raise internal_error("mask_unsupported",
                                 "当前 ModelScope 图片模型不支持局部重绘，请改用支持蒙版的渠道或去掉蒙版")
        create_body = {"model": config.get("model") or "", "prompt": task["prompt"]}
        raw_size = (params.get("size") or (config or {}).get("size") or "").strip()
        requested_size = _modelscope_size_value(raw_size)
        if requested_size:
            create_body["size"] = requested_size
        create_body.update(_modelscope_image_extra_params(input_))
        references = input_.get("referenceImages") or []
        if references:
            # ModelScope 图片编辑模型的参考图字段是 image_url（数组，接受 base64 data URL 或公网 URL）；
            # 解析不出任何一张就报错，避免参考图被静默丢弃后生成出与参考无关的结果。
            from ..operations.errors import internal_error
            reference_urls = _reference_image_urls(conn, user_id, references, data_dir)
            if not reference_urls:
                raise internal_error("reference_unavailable",
                                     "参考图片无法读取，请重新选择参考图后再生成")
            create_body["image_url"] = reference_urls
        result = await generation_video.run_video_task(
            config, "/images/generations", create_body, "/tasks/{taskId}",
            capability="image",
            interval=ASYNC_IMAGE_POLL_INTERVAL,
            max_attempts=ASYNC_IMAGE_POLL_MAX_ATTEMPTS,
            create_headers={"X-ModelScope-Async-Mode": "true"},
            poll_headers={"X-ModelScope-Task-Type": protocol_builtin.MODELSCOPE_TASK_TYPES["image"]},
            create_parser=protocol_builtin.parse_modelscope_create,
            poll_parser=protocol_builtin.parse_modelscope_poll)
        from ..media import materialize as media_materialize
        images = [{"dataUrl": (img.get("url") or img.get("dataUrl") or ""), "kind": "image"}
                  for img in (result.get("images") or [])]
        result["images"] = _materialize_image_outputs(
            conn, data_dir, user_id, task_id,
            await media_materialize.materialize_image_data_urls(images, config))
        warning = _size_mismatch_warning(requested_size, result.get("images") or [])
        if warning:
            result["warnings"] = [warning]
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result


_MODELSCOPE_PIXEL = re.compile(r"^(\d{2,5})\s*[x×]\s*(\d{2,5})$")
_MODELSCOPE_RATIO = re.compile(r"^(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)$")
_MODELSCOPE_TIER_SHORT_EDGE = {"480p": 480, "720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160}


def _even(value):
    rounded = int(round(value))
    return rounded if rounded % 2 == 0 else rounded + 1


def _modelscope_size_value(value, long_edge=1024):
    """节点尺寸字段 → ModelScope 要求的 WxH 像素。

    画布里存的可能是比例（16:9）也可能是像素（1024x1024），而 ModelScope 只接受 WxH；
    直接原样发送会让比例被上游忽略或报错，所以按比例折算长边。
    """
    text = str(value or "").strip().lower().replace("*", "x").replace("×", "x")
    if not text:
        return ""
    match = _MODELSCOPE_PIXEL.match(text)
    if match:
        return match.group(1) + "x" + match.group(2)
    match = _MODELSCOPE_RATIO.match(text)
    if not match:
        return ""
    width, height = float(match.group(1)), float(match.group(2))
    if width <= 0 or height <= 0:
        return ""
    if width >= height:
        return str(_even(long_edge)) + "x" + str(max(64, _even(long_edge * height / width)))
    return str(max(64, _even(long_edge * width / height))) + "x" + str(_even(long_edge))


def _modelscope_video_size_value(value, tier=""):
    """视频尺寸：像素原样透传；比例按清晰度档位的短边折算（720p + 16:9 → 1280x720）。"""
    text = str(value or "").strip().lower().replace("*", "x").replace("×", "x")
    if not text:
        return _modelscope_size_value("16:9", 1280) if str(tier or "").strip() else ""
    if _MODELSCOPE_PIXEL.match(text):
        return _modelscope_size_value(text)
    short_edge = _MODELSCOPE_TIER_SHORT_EDGE.get(str(tier or "").strip().lower(), 0)
    if not short_edge:
        return _modelscope_size_value(text, 1280)
    match = _MODELSCOPE_RATIO.match(text)
    if not match:
        return ""
    width, height = float(match.group(1)), float(match.group(2))
    if width <= 0 or height <= 0:
        return ""
    if width >= height:
        return str(_even(short_edge * width / height)) + "x" + str(short_edge)
    return str(short_edge) + "x" + str(_even(short_edge * height / width))


_MODELSCOPE_IMAGE_EXTRA_KEYS = ("negative_prompt", "negativePrompt", "seed", "steps", "guidance", "loras")


def _modelscope_image_extra_params(input_):
    """把节点/脚本给出的生图细参数按官方字段名转出（未提供就不发，交由模型默认）。"""
    sources = [input_.get("metadata") or {}, input_, input_.get("config") or {}]
    out = {}
    for key in _MODELSCOPE_IMAGE_EXTRA_KEYS:
        wire_key = "negative_prompt" if key == "negativePrompt" else key
        if wire_key in out:
            continue
        for source in sources:
            if not isinstance(source, dict) or source.get(key) is None:
                continue
            value = source[key]
            if isinstance(value, str) and value.strip() == "":
                continue
            out[wire_key] = value
            break
    return out

# ModelScope 视频/音乐与异步生图一样是分钟级异步任务，沿用同一轮询预算。
MODELSCOPE_MEDIA_POLL_INTERVAL = 3.0
MODELSCOPE_MEDIA_POLL_MAX_ATTEMPTS = 300
_MODELSCOPE_MINIMAX_DURATIONS = (3, 5, 10)


def _modelscope_duration(model, input_, config):
    """时长（秒）：MiniMax 系列只接受 3/5/10，其余模型原样发送（文档 §7/§8）。"""
    sources = [input_.get("metadata") or {}, input_, input_.get("config") or {}, config or {}]
    seconds = 0
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in ("videoSeconds", "audioDuration", "seconds", "duration"):
            value = source.get(key)
            if value is None or str(value).strip() == "":
                continue
            try:
                seconds = int(round(float(value)))
            except (TypeError, ValueError):
                continue
            if seconds > 0:
                break
        if seconds > 0:
            break
    if seconds <= 0:
        return 0, None
    if (model or "").strip().lower().startswith("minimax/"):
        nearest = min(_MODELSCOPE_MINIMAX_DURATIONS, key=lambda allowed: abs(allowed - seconds))
        if nearest != seconds:
            return nearest, {"code": "duration_adjusted", "requested": seconds, "actual": nearest}
    return seconds, None


def _modelscope_media_refs(conn, user_id, input_, data_dir, kind):
    """ModelScope 媒体输入只有图片可用（视频 media 仅一张图）；其余参考形态一律明确拒绝。"""
    from ..operations.errors import internal_error

    images = input_.get("referenceImages") or []
    others = input_.get("referenceVideos") or input_.get("referenceAudios") or []
    if kind == "video":
        if others:
            raise internal_error("reference_unsupported",
                                 "ModelScope 视频接口只接受一张参考图，不支持参考视频或参考音频")
        if len(images) > 1:
            raise internal_error("reference_unsupported", "ModelScope 图生视频最多只支持一张参考图")
        if not images:
            return []
        urls = _reference_image_urls(conn, user_id, images, data_dir, compact_images=kind == "video")
        if not urls:
            raise internal_error("reference_unavailable", "参考图片无法读取，请重新选择参考图后再生成")
        return urls
    if images or others:
        raise internal_error("reference_unsupported", "ModelScope 音频接口不支持参考素材，请使用纯文本描述")
    return []


async def _run_modelscope_media_task(conn, user_id, task_id, config, data_dir, path, create_body,
                                     capability, poll_interval, poll_attempts):
    """ModelScope 异步媒体任务的公共骨架：状态机与 execute_*_task 一致。"""
    from ..generation import video as generation_video
    from ..protocol import builtin as protocol_builtin

    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    poll_parser = lambda c, payload: protocol_builtin.parse_modelscope_media_poll(c, payload, capability)
    result = await generation_video.run_video_task(
        config, path, create_body, "/tasks/{taskId}", capability=capability,
        interval=poll_interval, max_attempts=poll_attempts,
        create_headers={"X-ModelScope-Async-Mode": "true"},
        poll_headers={"X-ModelScope-Task-Type": protocol_builtin.MODELSCOPE_TASK_TYPES[capability]},
        create_parser=protocol_builtin.parse_modelscope_create, poll_parser=poll_parser)
    provider_request_id = (result.get("providerRequestId") or "").strip()
    if provider_request_id:
        conn.execute("UPDATE tasks SET provider_request_id = ? WHERE id = ? AND user_id = ?",
                     (provider_request_id, task_id, user_id))
        conn.commit()
    return result


def _fail_media_task(conn, user_id, task_id, err):
    message, error_code, diagnostics = _failure_values(err, "生成失败")
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                     "failure_diagnostics = ?, completed_at = ? "
                     "WHERE id = ? AND user_id = ?",
                     (message, error_code, diagnostics, _db_now(), task_id, user_id))


async def execute_modelscope_video_task(conn, user_id, task_id, config, data_dir=None):
    """ModelScope 异步视频：/videos/generations → /tasks/{id}（video_generation）→ outputs.url。"""
    from ..operations.errors import internal_error
    from ..media import materialize as media_materialize

    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    params = _params_from_input(input_, config)
    model = (config.get("model") or "").strip()
    create_body = {"model": model, "prompt": task["prompt"]}
    size = _modelscope_video_size_value(params.get("size") or (config or {}).get("size") or "",
                                        (config or {}).get("vquality") or params.get("vquality") or "")
    if size:
        create_body["size"] = size
    try:
        seconds, duration_warning = _modelscope_duration(model, input_, config)
        if seconds > 0:
            create_body["duration"] = seconds
        media = _modelscope_media_refs(conn, user_id, input_, data_dir, "video")
        if media:
            hosted = [await _modelscope_hosted_reference_url(config, url) for url in media]
            create_body["media"] = [{"type": "image", "url": url} for url in hosted]
        create_body.update({key: value for key, value in _modelscope_image_extra_params(input_).items()
                            if key in ("negative_prompt", "steps", "guidance", "seed", "loras")})
        result = await _run_modelscope_media_task(
            conn, user_id, task_id, config, data_dir, "/videos/generations", create_body, "video",
            MODELSCOPE_MEDIA_POLL_INTERVAL, MODELSCOPE_MEDIA_POLL_MAX_ATTEMPTS)
        videos = result.get("videos") or []
        if not videos:
            raise internal_error("no_video", "视频接口没有返回可下载的视频")
        if data_dir:
            result["videos"] = _materialize_video_outputs(
                conn, data_dir, user_id, task_id,
                await media_materialize.materialize_video_resources(
                    videos, conn, data_dir, user_id, config))
        if duration_warning:
            result["warnings"] = [duration_warning]
    except Exception as err:
        _fail_media_task(conn, user_id, task_id, err)
        raise
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (json.dumps(result, ensure_ascii=False), _db_now(), _db_now(), task_id, user_id))
    return result


async def execute_modelscope_audio_task(conn, user_id, task_id, config, data_dir=None):
    """ModelScope 异步音乐：/audios/generations（prompt+lyrics+duration）→ outputs.url → 音频物化。"""
    from ..operations.errors import internal_error, invalid_arg
    from ..media import materialize as media_materialize

    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    text = (input_.get("prompt") or task.get("prompt") or "").strip()
    sources = [input_.get("metadata") or {}, input_.get("config") or {}, input_]
    lyrics = ""
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in ("audioLyrics", "lyrics"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                lyrics = value
                break
        if lyrics:
            break
    try:
        if not text:
            raise invalid_arg("invalid_params", "音乐生成缺少风格描述")
        seconds, duration_warning = _modelscope_duration(config.get("model") or "", input_, config)
        if seconds <= 0:
            raise invalid_arg("invalid_params", "音乐生成缺少时长（秒）")
        _modelscope_media_refs(conn, user_id, input_, data_dir, "audio")
        create_body = {"model": config.get("model") or "", "prompt": text, "duration": seconds}
        if lyrics:
            create_body["lyrics"] = lyrics
        result = await _run_modelscope_media_task(
            conn, user_id, task_id, config, data_dir, "/audios/generations", create_body, "audio",
            MODELSCOPE_MEDIA_POLL_INTERVAL, MODELSCOPE_MEDIA_POLL_MAX_ATTEMPTS)
        audios = result.get("audios") or []
        if not audios:
            raise internal_error("no_audio", "音频接口没有返回可下载的音频")
        audio = dict(audios[0])
        audio.setdefault("mimeType", "audio/mpeg")
        resource_id = ""
        if data_dir:
            stored = await media_materialize.materialize_audio_resource(
                audio, conn, data_dir, user_id, config)
            resource_id = stored.get("resourceId") or ""
            audio = {**stored, "url": "/api/resources/" + resource_id + "/file",
                     "storageKey": "resource:" + resource_id}
            materialized = _materialize_audio_outputs(conn, data_dir, user_id, task_id, [audio]) if resource_id else []
            if materialized:
                audio = materialized[0]
                result["audios"] = materialized
        result["audio"] = audio
        result["outputs"] = ([{"outputIndex": 0, "mediaType": "audio", "resourceId": resource_id,
                               "providerArtifactRef": "resource:" + resource_id}] if resource_id else [])
        if duration_warning:
            result["warnings"] = [duration_warning]
    except Exception as err:
        _fail_media_task(conn, user_id, task_id, err)
        raise
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (json.dumps(result, ensure_ascii=False), _db_now(), _db_now(), task_id, user_id))
    return result


def _audio_params_from_input(input_):
    """音频节点参数：音色/格式/语速/音调/音量/口播说明。"""
    meta = input_.get("metadata") or {}
    config = input_.get("config") or {}
    params = {}
    for key in ("audioVoice", "audioFormat", "audioSpeed", "audioPitch", "audioVolume",
                "audioInstructions"):
        for source in (meta, config, input_):
            value = source.get(key) if isinstance(source, dict) else None
            if value is not None and str(value).strip() != "":
                params[key] = value
                break
    return params


async def execute_audio_task(conn, user_id, task_id, config, data_dir=None):
    """音频任务：上游生成→音频物化→写结果（mode=audio）。

    结果形状固定：{"mode":"audio","audio":{dataUrl|url,storageKey,mimeType},"outputs":[...]}，
    前端按 dataUrl / url / storageKey 三种方式都能取到。
    """
    task = _task_row(conn, user_id, task_id)
    if task is None:
        from ..operations.errors import not_found
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    text = (input_.get("prompt") or task.get("prompt") or "").strip()
    if not text:
        from ..operations.errors import invalid_arg
        raise invalid_arg("invalid_params", "音频生成缺少配音文本")
    params = _audio_params_from_input(input_)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在生成', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        result = await generation_executor.run_audio_task(config, text, params,
                                                          submission_key=task_id)
        provider_request_id = (result.get("providerRequestId") or "").strip()
        if provider_request_id:
            conn.execute("UPDATE tasks SET provider_request_id = ? WHERE id = ? AND user_id = ?",
                         (provider_request_id, task_id, user_id))
            conn.commit()
        audio = dict(result.get("audio") or {})
        resource_id = ""
        if data_dir:
            from ..media import materialize as media_materialize
            stored = await media_materialize.materialize_audio_resource(
                audio, conn, data_dir, user_id, config)
            resource_id = stored.get("resourceId") or ""
            audio = {**stored, "url": "/api/resources/" + resource_id + "/file",
                     "storageKey": "resource:" + resource_id}
            materialized = _materialize_audio_outputs(conn, data_dir, user_id, task_id, [audio]) if resource_id else []
            if materialized:
                audio = materialized[0]
        result["audio"] = audio
        outputs = []
        if resource_id:
            outputs.append({"outputIndex": 0, "mediaType": "audio", "resourceId": resource_id,
                            "providerArtifactRef": "resource:" + resource_id})
        result["outputs"] = outputs
    except Exception as err:
        message, error_code, diagnostics = _failure_values(err, "生成失败")
        with _tx(conn):
            conn.execute("UPDATE tasks SET status = 'failed', stage = '生成失败', progress = 100, error = ?, error_code = ?, "
                         "failure_diagnostics = ?, completed_at = ? "
                         "WHERE id = ? AND user_id = ?",
                         (message, error_code, diagnostics, _db_now(), task_id, user_id))
        raise
    result_json = json.dumps(result, ensure_ascii=False)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (result_json, _db_now(), _db_now(), task_id, user_id))
    return result
