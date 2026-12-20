"""视频生成执行器。

异步 create→parse_async_create 取 taskId→轮询 parse_async_media_poll 至 succeeded/
failed。完整 deadline/瞬时重试/notfound/malformed 策略与参考视频调和随 B8 后续。
"""
import asyncio

import httpx

from .. import channel_url, outbound
from .executor import api_url
from .upstream_errors import upstream_error, upstream_response_error
from ..operations.errors import internal_error
from ..protocol.builtin import parse_async_create, parse_async_media_poll


async def run_video_task(config, create_path, create_body, poll_path_template,
                         capability="video", interval=2.0, max_attempts=60,
                         create_headers=None, poll_headers=None, poll_parser=None,
                         create_parser=None):
    base_url = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    create_hdrs = {**headers, **(create_headers or {})}
    poll_hdrs = {**headers, **(poll_headers or {})}
    parse_create = create_parser or parse_async_create
    parse_poll = poll_parser or (lambda c, payload: parse_async_media_poll(c, payload, capability))
    # 这个执行器也服务图片与音频任务，报错文案必须跟着能力走，否则生图限流会显示成「视频提交接口」。
    label = {"video": "视频", "image": "图片", "audio": "音频"}.get(capability, "生成")
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        resp = await client.post(api_url(base_url, create_path), json=create_body, headers=create_hdrs)
        if resp.status_code >= 400:
            raise upstream_error(resp, f"{label}提交接口返回 {resp.status_code}", "提交请求")
        created = parse_create(resp.json())
        task_id = created["taskId"]
        c = {"taskId": task_id}
        for _ in range(max_attempts):
            await asyncio.sleep(interval)
            poll_url = api_url(base_url, poll_path_template.format(taskId=task_id))
            poll_resp = await client.get(poll_url, headers=poll_hdrs)
            if poll_resp.status_code >= 400:
                raise upstream_error(poll_resp, f"{label}查询接口返回 {poll_resp.status_code}", "查询任务")
            outcome = parse_poll(c, poll_resp.json())
            status = outcome["status"]
            if status == "succeeded":
                result = outcome.get("result") or {}
                return {"mode": capability, "providerRequestId": task_id, **result}
            if status == "failed":
                message = outcome.get("message") or "生成失败"
                raise internal_error("generation_failed", message,
                                     details={"source": "upstream_response", "upstreamMessage": message,
                                              "stage": "生成任务"})
        raise internal_error("poll_timeout", "生成轮询超时")


async def run_token_plan_video_task(config, prompt, params=None, interval=3.0, max_attempts=300):
    """阿里云 Token Plan 视频：原生 video-synthesis 异步任务 → 轮询 /api/v1/tasks/{id}。

    网关只接受异步提交（必须带 X-DashScope-Async: enable），实测出片约 3 分钟，
    所以轮询上限按分钟级放宽，不复用托管媒体那套 60×2s 的短轮询。
    """
    from ..protocol import builtin as protocol_builtin

    base_url = channel_url.token_plan_native_base(config.get("baseURL") or config.get("baseUrl") or "")
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    params = params or {}
    size = str(params.get("size") or config.get("size") or "").strip() or "1920*1080"
    body = {"model": (config.get("model") or "").strip(),
            "input": {"prompt": prompt},
            "parameters": {"size": size.replace("x", "*").replace("X", "*")}}
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json",
               "X-DashScope-Async": "enable"}
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        resp = await client.post(api_url(base_url, protocol_builtin.TOKEN_PLAN_VIDEO_PATH),
                                  json=body, headers=headers)
        if resp.status_code >= 400:
            raise upstream_error(resp, f"视频提交接口返回 {resp.status_code}", "提交请求")
        try:
            created = protocol_builtin.parse_token_plan_video_create(resp.json())
        except Exception as err:
            raise upstream_response_error(str(err), "提交请求")
        task_id = created["taskId"]
        for _ in range(max_attempts):
            await asyncio.sleep(interval)
            polled = await client.get(api_url(base_url, protocol_builtin.TOKEN_PLAN_TASK_PATH + task_id),
                                      headers={"Authorization": headers["Authorization"]})
            if polled.status_code >= 400:
                raise upstream_error(polled, f"视频查询接口返回 {polled.status_code}", "查询任务")
            try:
                outcome = protocol_builtin.parse_token_plan_video_poll({"taskId": task_id}, polled.json())
            except Exception as err:
                raise upstream_response_error(str(err), "查询任务")
            status = outcome["status"]
            if status == "succeeded":
                videos = (outcome.get("result") or {}).get("videos") or []
                if not videos:
                    raise internal_error("generation_failed", "视频任务成功但没有返回视频文件")
                return {"mode": "video", "providerRequestId": task_id, "videos": videos}
            if status == "failed":
                message = outcome.get("message") or "生成失败"
                raise internal_error("generation_failed", message,
                                     details={"source": "upstream_response", "upstreamMessage": message,
                                              "stage": "生成任务"})
    raise internal_error("poll_timeout", "生成轮询超时")
