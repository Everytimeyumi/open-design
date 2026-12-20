"""生成执行器·图片、文本与音频切片。

图片：POST {baseURL}/images/generations → data[].b64_json/url。
文本：POST {baseURL}/chat/completions → choices[0].message.content，支持 SSE 增量。
音频：POST {baseURL}/audio/speech → 音频字节；异步协议走 /audio/tasks 轮询后取 /content。
"""
import base64
import json

import httpx

from .. import channel_url, outbound
from ..operations.errors import internal_error
from .upstream_errors import upstream_error, upstream_response_error

# 音频接口格式 → MIME。与前端 audioMimeType 保持一致。
_AUDIO_MIME_BY_FORMAT = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "opus": "audio/opus",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "pcm": "audio/pcm",
}


def api_url(base_url, path):
    return (base_url or "").rstrip("/") + path


def image_data_urls(payload):
    data = payload.get("data") or []
    if not data:
        raise internal_error("no_images", "接口没有返回图片")
    images = []
    for item in data:
        b64 = item.get("b64_json")
        if isinstance(b64, str) and b64:
            images.append({"dataUrl": "data:image/png;base64," + b64})
            continue
        url = item.get("url")
        if isinstance(url, str) and url:
            images.append({"dataUrl": url})
    if not images:
        raise internal_error("no_usable_images", "接口没有返回可用图片")
    return images


def _image_body(config, prompt, params):
    params = params or {}
    try:
        count = int(params.get("count") or 1)
    except (ValueError, TypeError):
        count = 1
    body = {"model": config.get("model") or "", "prompt": prompt, "n": max(count, 1)}
    size = (params.get("size") or config.get("size") or "").strip()
    if size:
        body["size"] = size
    quality = (params.get("quality") or config.get("quality") or "").strip()
    if quality and quality.lower() != "auto":
        body["quality"] = quality
    if config.get("responseFormat"):
        body["response_format"] = config["responseFormat"]
    if str(config.get("transparentBackground")) == "true":
        body["background"] = "transparent"
    return body


async def run_image_task(config, prompt, params=None, submission_key=""):
    base_url = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    body = _image_body(config, prompt, params)
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    if submission_key:
        headers["Idempotency-Key"] = submission_key
    url = api_url(base_url, "/images/generations")
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        resp = await client.post(url, json=body, headers=headers)
    if resp.status_code >= 400:
        raise upstream_error(resp, f"图片接口返回 {resp.status_code}")
    payload = resp.json()
    images = image_data_urls(payload)
    result = {"mode": "image", "images": images}
    if payload.get("usage"):
        result["usage"] = payload["usage"]
    return result


def token_plan_image_size(value):
    """Token Plan 图片尺寸规整（供执行器与测试统一入口）。"""
    from ..protocol import builtin as protocol_builtin

    return protocol_builtin.token_plan_image_size(value)


async def run_token_plan_image_task(config, prompt, params=None, submission_key=""):
    """阿里云 Token Plan 图片：原生 multimodal-generation 路径（同步出图）。

    与 OpenAI 形状的 /images/generations 不通用：Token Plan 网关只暴露原生路径。
    """
    from ..protocol import builtin as protocol_builtin

    base_url = channel_url.token_plan_native_base(config.get("baseURL") or config.get("baseUrl") or "")
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    params = params or {}
    raw_size = params.get("size") or config.get("size") or ""
    parameters = {"n": 1}
    size = token_plan_image_size(raw_size)
    if size:
        parameters["size"] = size
    body = {"model": (config.get("model") or "").strip(),
            "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
            "parameters": parameters}
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    if submission_key:
        headers["Idempotency-Key"] = submission_key
    url = api_url(base_url, protocol_builtin.TOKEN_PLAN_IMAGE_PATH)
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        resp = await client.post(url, json=body, headers=headers)
    if resp.status_code >= 400:
        raise upstream_error(resp, f"图片接口返回 {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError:
        raise upstream_response_error("图片接口返回的内容不是 JSON", "提交请求")
    try:
        parsed = protocol_builtin.parse_token_plan_image(payload)
    except Exception as err:
        raise internal_error("no_usable_images", str(err))
    result = {"mode": "image", "images": parsed["result"]["images"]}
    if payload.get("usage"):
        result["usage"] = payload["usage"]
    return result


def _text_content(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    return "".join(item.get("text", "") for item in value
                   if isinstance(item, dict) and isinstance(item.get("text"), str))


def _text_messages(config, input_, images=None):
    messages = []
    system_prompt = (config.get("systemPrompt") or "").strip()
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    for item in input_.get("textHistory") or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = _text_content(item.get("content"))
        if role in ("system", "user", "assistant") and content:
            messages.append({"role": role, "content": content})
    prompt = input_.get("prompt") or ""
    if images:
        # 视觉模型走 OpenAI 兼容的 content 数组：文本 + image_url（data URL 或公网链接）。
        messages.append({"role": "user", "content": [
            {"type": "text", "text": prompt},
            *[{"type": "image_url", "image_url": {"url": url}} for url in images],
        ]})
    else:
        messages.append({"role": "user", "content": prompt})
    return messages


async def run_text_task(config, input_, on_delta=None):
    base_url = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    protocol = (config.get("protocol") or config.get("interfaceType") or "chat-completion").strip()
    if protocol != "chat-completion":
        raise internal_error("unsupported_text_protocol", f"不支持的文本接口类型：{protocol}")
    options = input_.get("textOptions") or {}
    stream = bool(options.get("stream"))
    images = [url for url in (input_.get("textImages") or []) if isinstance(url, str) and url.strip()]
    body = {"model": config.get("model") or "", "messages": _text_messages(config, input_, images)}
    if options.get("thinking"):
        body["reasoning_effort"] = "medium"
    if stream:
        body["stream"] = True
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    url = api_url(base_url, "/chat/completions")
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        if not stream:
            resp = await client.post(url, json=body, headers=headers)
            if resp.status_code >= 400:
                raise upstream_error(resp, f"文本接口返回 {resp.status_code}")
            payload = resp.json()
            choices = payload.get("choices") or []
            if not choices:
                raise internal_error("no_text", "接口没有返回文本")
            text = _text_content((choices[0].get("message") or {}).get("content"))
        else:
            text = ""
            data_lines = []
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    raise upstream_error(resp, f"文本接口返回 {resp.status_code}")
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data_lines.append(line[5:].strip())
                        continue
                    if line or not data_lines:
                        continue
                    data = "\n".join(data_lines)
                    data_lines = []
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    delta = _text_content(((event.get("choices") or [{}])[0].get("delta") or {}).get("content"))
                    if not delta:
                        continue
                    text += delta
                    if on_delta is not None:
                        on_delta(delta)
                if data_lines:
                    data = "\n".join(data_lines)
                    if data and data != "[DONE]":
                        try:
                            event = json.loads(data)
                        except ValueError:
                            event = {}
                        delta = _text_content(((event.get("choices") or [{}])[0].get("delta") or {}).get("content"))
                        if delta:
                            text += delta
                            if on_delta is not None:
                                on_delta(delta)
    if not text.strip():
        raise internal_error("no_text", "接口没有返回文本")
    return {"mode": "text", "text": text}


def _audio_number(value):
    """把节点参数里的数值文本转成数字；无法解析时返回 None。"""
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number


def _audio_param(params, config, key):
    params = params or {}
    for source in (params, config):
        value = source.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def _audio_body(config, text, params):
    """音频请求体：与前端 buildAudioSpeechRequest 的字段一致。"""
    body = {"model": (config.get("model") or "").strip(), "input": text}
    fmt = str(_audio_param(params, config, "audioFormat") or "mp3").strip().lower()
    body["response_format"] = fmt
    voice = str(_audio_param(params, config, "audioVoice") or "").strip()
    if voice and voice != "auto":
        body["voice"] = voice
    speed = _audio_number(_audio_param(params, config, "audioSpeed"))
    if speed is not None:
        body["speed"] = speed
    pitch = _audio_number(_audio_param(params, config, "audioPitch"))
    if pitch is not None:
        body["pitch"] = pitch
    volume = _audio_number(_audio_param(params, config, "audioVolume"))
    if volume is not None:
        body["volume"] = volume
    instructions = str(_audio_param(params, config, "audioInstructions") or "").strip()
    if instructions:
        body["instructions"] = instructions
    return body


def _audio_mime(content_type, fmt):
    """音频 MIME：优先用上游的 audio/*，其余只接受通用二进制类型。

    上游回 JSON/文本（例如错误体被当成 200 返回）时直接判为无效音频，
    不允许按目标格式兜底，否则会把错误页存成音频。
    """
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith("audio/"):
        return ct
    if ct in ("", "application/octet-stream", "binary/octet-stream"):
        return _AUDIO_MIME_BY_FORMAT.get(str(fmt or "").strip().lower(), "audio/mpeg")
    raise internal_error("invalid_media", f"上游返回了非音频内容：{ct}")


def _audio_payload(data, mime):
    if not data:
        raise internal_error("no_audio", "接口没有返回音频")
    if not mime.startswith("audio/"):
        raise internal_error("invalid_media", f"音频结果无效：{mime}")
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")


async def _run_async_audio_task(base_url, headers, body, interval=2.5, max_attempts=120):
    """异步音频协议：POST /audio/tasks → 轮询 → GET /audio/tasks/{id}/content。"""
    import asyncio

    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        created = await client.post(api_url(base_url, "/audio/tasks"), json=body, headers=headers)
        if created.status_code >= 400:
            raise upstream_error(created, f"音频提交接口返回 {created.status_code}")
        try:
            state = created.json()
        except ValueError:
            raise upstream_response_error("音频接口返回的内容不是 JSON", "提交请求")
        task_id = ""
        for key in ("id", "task_id", "request_id"):
            value = state.get(key)
            if isinstance(value, str) and value.strip():
                task_id = value.strip()
                break
        if not task_id:
            raise upstream_response_error("异步音频接口没有返回任务 ID", "提交请求")
        for _ in range(max_attempts):
            await asyncio.sleep(interval)
            polled = await client.get(api_url(base_url, "/audio/tasks/" + task_id), headers=headers)
            if polled.status_code >= 400:
                raise upstream_error(polled, f"音频查询接口返回 {polled.status_code}", "查询任务")
            try:
                state = polled.json()
            except ValueError:
                raise upstream_response_error("音频接口返回的内容不是 JSON", "查询任务")
            status = str(state.get("status") or "").strip().lower()
            if status in ("completed", "succeeded", "success", "done", "finished"):
                break
            if status in ("failed", "fail", "error", "cancelled", "canceled", "expired"):
                message = str(state.get("error") or "音频生成失败")
                raise internal_error("generation_failed", message,
                                     details={"source": "upstream_response", "upstreamMessage": message,
                                              "stage": "生成任务"})
        else:
            raise internal_error("poll_timeout", "音频生成轮询超时")
        content = await client.get(api_url(base_url, "/audio/tasks/" + task_id + "/content"), headers=headers)
    if content.status_code >= 400:
        raise upstream_error(content, f"音频结果下载失败：{content.status_code}", "下载结果")
    mime = _audio_mime(content.headers.get("content-type"), body.get("response_format"))
    return {"mode": "audio", "providerRequestId": task_id,
            "audio": {"dataUrl": _audio_payload(content.content, mime), "mimeType": mime}}


async def run_token_plan_tts_task(config, text, params=None, submission_key=""):
    """阿里云 Token Plan 语音：原生 SpeechSynthesizer 路径，返回音频 URL。

    与 OpenAI 的 /audio/speech 不通用：Token Plan 网关只暴露原生路径，
    且音色/格式等参数写在 input 内（voice 放在顶层会报「音色无效」）。
    """
    from ..protocol import builtin as protocol_builtin

    base_url = channel_url.token_plan_native_base(config.get("baseURL") or config.get("baseUrl") or "")
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    params = params or {}
    voice = str(_audio_param(params, config, "audioVoice") or "").strip()
    if voice == "" or voice == "auto":
        voice = protocol_builtin.TOKEN_PLAN_DEFAULT_VOICE
    fmt = str(_audio_param(params, config, "audioFormat") or "wav").strip().lower()
    if fmt not in ("wav", "mp3"):
        fmt = "wav"
    body = {"model": (config.get("model") or "").strip(),
            "input": {"text": text, "voice": voice, "format": fmt}}
    instructions = str(_audio_param(params, config, "audioInstructions") or "").strip()
    if instructions:
        body["instruction"] = instructions
    speed = _audio_number(_audio_param(params, config, "audioSpeed"))
    if speed is not None:
        body["rate"] = speed
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    if submission_key:
        headers["Idempotency-Key"] = submission_key
    url = api_url(base_url, protocol_builtin.TOKEN_PLAN_TTS_PATH)
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        resp = await client.post(url, json=body, headers=headers)
    if resp.status_code >= 400:
        raise upstream_error(resp, f"音频接口返回 {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError:
        raise upstream_response_error("音频接口返回的内容不是 JSON", "提交请求")
    try:
        parsed = protocol_builtin.parse_token_plan_tts(payload)
    except Exception as err:
        raise internal_error("no_audio", str(err))
    audio = dict(parsed["result"]["audios"][0])
    audio["mimeType"] = "audio/wav" if fmt == "wav" else "audio/mpeg"
    result = {"mode": "audio", "audio": audio}
    if payload.get("usage"):
        result["usage"] = payload["usage"]
    return result


async def run_audio_task(config, text, params=None, submission_key=""):
    """音频生成：同步走 /audio/speech，异步走 /audio/tasks 轮询。

    未识别的接口格式直接失败，不会退回图片或视频通道。
    """
    from ..protocol import builtin as protocol_builtin

    base_url = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    protocol = (config.get("protocol") or config.get("interfaceType") or "openai-audio").strip()
    if protocol == protocol_builtin.TOKEN_PLAN_TTS_PROTOCOL:
        return await run_token_plan_tts_task(config, text, params, submission_key)
    body = _audio_body(config, text, params)
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    if submission_key:
        headers["Idempotency-Key"] = submission_key
    if protocol == "async-audio":
        return await _run_async_audio_task(base_url, headers, body)
    if protocol != "openai-audio":
        raise internal_error("unsupported_audio_protocol", f"不支持的音频接口类型：{protocol}")
    url = api_url(base_url, "/audio/speech")
    async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
        resp = await client.post(url, json=body, headers=headers)
    if resp.status_code >= 400:
        raise upstream_error(resp, f"音频接口返回 {resp.status_code}")
    mime = _audio_mime(resp.headers.get("content-type"), body.get("response_format"))
    data_url = _audio_payload(resp.content, mime)
    return {"mode": "audio", "audio": {"dataUrl": data_url, "mimeType": mime}}


async def recover_async_audio_task(config, provider_request_id):
    """按上游任务 ID 取回异步音频的结果（人工恢复用；绝不新建任务）。"""
    base_url = (config.get("baseURL") or config.get("baseUrl") or "").strip()
    api_key = config.get("apiKey") or ""
    if not base_url:
        raise internal_error("missing_base_url", "无法解析系统渠道配置")
    outbound.validate_custom_relay_url(base_url)
    task_id = (provider_request_id or "").strip()
    if not task_id:
        raise upstream_response_error("缺少上游音频任务 ID", "查询任务")
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        polled = await client.get(api_url(base_url, "/audio/tasks/" + task_id), headers=headers)
        if polled.status_code >= 400:
            raise upstream_error(polled, f"音频查询接口返回 {polled.status_code}", "查询任务")
        try:
            state = polled.json()
        except ValueError:
            raise upstream_response_error("音频接口返回的内容不是 JSON", "查询任务")
        status = str(state.get("status") or "").strip().lower()
        if status in ("failed", "fail", "error", "cancelled", "canceled", "expired"):
            message = str(state.get("error") or "音频生成失败")
            raise internal_error("generation_failed", message,
                                 details={"source": "upstream_response", "upstreamMessage": message,
                                          "stage": "生成任务"})
        if status not in ("completed", "succeeded", "success", "done", "finished"):
            raise internal_error("poll_timeout", "音频任务仍在处理中，请稍后再试")
        content = await client.get(api_url(base_url, "/audio/tasks/" + task_id + "/content"), headers=headers)
    if content.status_code >= 400:
        raise upstream_error(content, f"音频结果下载失败：{content.status_code}", "下载结果")
    mime = _audio_mime(content.headers.get("content-type"), state.get("response_format") or "mp3")
    return {"mode": "audio", "providerRequestId": task_id,
            "audio": {"dataUrl": _audio_payload(content.content, mime), "mimeType": mime}}
