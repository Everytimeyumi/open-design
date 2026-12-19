"""处理类任务执行器（AI 超分 / 视频去字幕）。

处理类任务不走普通生成链路：请求体、轮询地址与产物字段都由协议适配器决定
（domains/protocol/builtin.py 里的处理类适配器）。素材链接在提交时已经解析好，
这里只负责发请求、轮询、解析与物化。
"""
import asyncio
import json

import httpx

from ...runtime.dbutil import _db_now
from .. import outbound
from ..generation.executor import api_url
from ..operations.errors import internal_error, not_found
from ..projects import _tx
from ..protocol import builtin as protocol_builtin

PROCESSING_POLL_INTERVAL = 3.0
PROCESSING_POLL_MAX_ATTEMPTS = 300  # 约 15 分钟，与其它异步媒体任务一致


def _task_row(conn, user_id, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                       (task_id, user_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


def _decrypted_input(task, data_dir):
    from .. import localcrypto
    raw = task.get("input_json") or ""
    if data_dir:
        raw = localcrypto.decrypt_input_json(raw, data_dir)
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}


def _auth_headers(adapter, api_key):
    """按协议适配器声明的鉴权方式拼请求头（fal 用 Key 头，其余用 Bearer）。"""
    auth = adapter.get("auth") or {}
    prefix = auth.get("prefix")
    if prefix is None:
        prefix = "Bearer " if (auth.get("type") or "bearer") == "bearer" else ""
    return {"Authorization": prefix + api_key, "Content-Type": "application/json"}


def _request_of(config, input_, source_url):
    upscale = input_.get("upscale") or {}
    subtitle = input_.get("subtitleErase") or {}
    return {"model": (config.get("model") or "").strip(),
            "sourceURL": source_url,
            "upscaleFactor": upscale.get("factor") or 0,
            "modelVersion": (subtitle.get("modelVersion") or "").strip()}


def _resolve_source(conn, user_id, input_, adapter, data_dir):
    """处理任务的素材地址。

    优先用提交时带来的公开链接；本地素材（素材库里的图片）在执行时读回字节内联，
    视频体量太大，内联不现实，必须由用户提供公开链接。
    """
    source = (input_.get("sourceURL") or "").strip()
    if source != "":
        return source
    media = (input_.get("referenceImages") or input_.get("referenceVideos") or [{}])[0]
    storage_key = (media.get("storageKey") or "").strip()
    if storage_key.startswith("resource:") and data_dir:
        resource_id = storage_key[len("resource:"):]
        if (adapter.get("mediaType") or "image") == "image":
            from ..media import hydrate as media_hydrate
            return media_hydrate.owned_media_data_url(conn, user_id, resource_id, data_dir, "image")
        raise internal_error("source_media_requires_url",
                             "当前处理渠道需要可公开访问的视频链接，请先为该视频提供在线链接")
    raise internal_error("source_media_missing", "缺少可处理的素材链接")


async def _run_processing(config, request, adapter, on_created=None):
    """按协议适配器执行一次处理类任务：提交 → 轮询 → 返回产物。

    on_created 在拿到上游任务号时立刻回调：上游任务号要先落库，
    否则任务失败后就查不回上游的真实状态。
    """
    base_url = (config.get("baseUrl") or config.get("baseURL") or "").strip()
    api_key = config.get("apiKey") or ""
    if base_url == "":
        raise internal_error("missing_base_url", "无法解析渠道配置")
    outbound.validate_custom_relay_url(base_url)
    spec = adapter["create"](request)
    headers = _auth_headers(adapter, api_key)
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        resp = await client.post(api_url(base_url, spec.get("path") or ""),
                                 json=spec.get("body") or {}, headers=headers)
        if resp.status_code >= 400:
            from ..generation.upstream_errors import upstream_error
            raise upstream_error(resp, f"处理接口返回 {resp.status_code}")
        created = adapter["parseCreate"](resp.json())
        task_id = created["taskId"]
        if on_created is not None:
            on_created(task_id)
        context = {"taskId": task_id, "model": request["model"]}
        for _ in range(PROCESSING_POLL_MAX_ATTEMPTS):
            await asyncio.sleep(PROCESSING_POLL_INTERVAL)
            poll_spec = adapter["poll"](context)
            poll_resp = await client.get(api_url(base_url, poll_spec.get("path") or ""), headers=headers)
            if poll_resp.status_code >= 400:
                from ..generation.upstream_errors import upstream_error
                raise upstream_error(poll_resp, f"处理接口查询返回 {poll_resp.status_code}", "查询任务")
            outcome = adapter["parsePoll"](context, poll_resp.json())
            status = outcome.get("status")
            if status == "succeeded":
                return {"providerRequestId": task_id, **(outcome.get("result") or {})}
            if status == "failed":
                message = outcome.get("message") or "处理失败"
                raise internal_error("generation_failed", message,
                                     details={"source": "upstream_response", "upstreamMessage": message,
                                              "stage": "处理任务"})
    raise internal_error("poll_timeout", "处理轮询超时")


async def _materialize_result(conn, user_id, task_id, result, adapter, config, data_dir):
    """处理产物落库：图片转 data URL，视频下载后进素材库。"""
    if not data_dir:
        return result
    from ..media import materialize as media_materialize
    media_type = adapter.get("mediaType") or "image"
    if media_type == "image":
        images = [{"dataUrl": (item.get("url") or item.get("dataUrl") or ""), "kind": "image"}
                  for item in (result.get("images") or [])]
        result["images"] = await media_materialize.materialize_image_data_urls(images, config)
    else:
        result["videos"] = await media_materialize.materialize_video_resources(
            result.get("videos") or [], conn, data_dir, user_id, config)
    return result


async def execute_processing_task(conn, user_id, task_id, config, data_dir=None):
    """处理类任务（超分/去字幕）执行入口：状态机与其它媒体执行器一致。"""
    task = _task_row(conn, user_id, task_id)
    if task is None:
        raise not_found("task_not_found", "任务不存在或无权访问")
    input_ = _decrypted_input(task, data_dir)
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    adapter = protocol_builtin.processing_adapter(protocol)
    if adapter is None:
        raise internal_error("unsupported_protocol", "当前任务的处理协议不受支持")
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'running', stage = '正在处理', started_at = ? "
                     "WHERE id = ? AND user_id = ?", (_db_now(), task_id, user_id))
    try:
        def _remember(provider_request_id):
            with _tx(conn):
                conn.execute("UPDATE tasks SET provider_request_id = ? WHERE id = ? AND user_id = ?",
                             (provider_request_id, task_id, user_id))

        request = _request_of(config, input_, _resolve_source(conn, user_id, input_, adapter, data_dir))
        result = await _run_processing(config, request, adapter, on_created=_remember)
        result = await _materialize_result(conn, user_id, task_id, result, adapter, config, data_dir)
    except Exception as err:
        from ..failure.runtime import failure_columns
        message, error_code, diagnostics = failure_columns(err, "处理失败")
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


async def recover_processing_task(conn, user_id, task_id, data_dir=None):
    """处理类任务的人工恢复：按上游回执查一次状态，成功就补回结果。"""
    from ...kernel.errors import AppError
    from . import reads as task_reads
    task = _task_row(conn, user_id, task_id)
    if task is None:
        raise not_found("task_not_found", "任务不存在或无权访问")
    if task.get("status") == "succeeded":
        return task_reads._present_detail(conn, task)
    if task.get("status") != "failed":
        raise AppError(400, "只能恢复状态为失败的任务", reason="invalid_argument")
    input_ = _decrypted_input(task, data_dir)
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    adapter = protocol_builtin.processing_adapter(protocol)
    if adapter is None:
        raise AppError(400, "原任务使用的处理协议已不可用", reason="invalid_argument")
    provider_request_id = (task.get("provider_request_id") or "").strip()
    if provider_request_id == "":
        raise AppError(400, "原任务没有可恢复的上游回执，请重新提交", reason="invalid_argument")
    base_url = (config.get("baseUrl") or "").strip()
    if base_url == "":
        raise AppError(400, "原任务缺少渠道地址，无法恢复", reason="invalid_argument")
    context = {"taskId": provider_request_id, "model": (config.get("model") or task.get("model") or "").strip()}
    headers = _auth_headers(adapter, config.get("apiKey") or "")
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        poll_spec = adapter["poll"](context)
        resp = await client.get(api_url(base_url, poll_spec.get("path") or ""), headers=headers)
    if resp.status_code >= 400:
        raise AppError(400, f"处理接口查询返回 {resp.status_code}", reason="invalid_argument")
    outcome = adapter["parsePoll"](context, resp.json())
    state = outcome.get("status")
    if state == "processing":
        raise AppError(400, "原任务仍在处理中，请稍后取回原结果", reason="invalid_argument")
    if state == "failed":
        raise AppError(400, "原任务已失败：" + (outcome.get("message") or "上游返回失败"), reason="invalid_argument")
    result = {"providerRequestId": provider_request_id, **(outcome.get("result") or {})}
    result = await _materialize_result(conn, user_id, task_id, result, adapter, config, data_dir)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, "
                     "result_json = ?, completed_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                     (json.dumps(result, ensure_ascii=False), _db_now(), _db_now(), task_id, user_id))
    return task_reads._present_detail(conn, _task_row(conn, user_id, task_id))
