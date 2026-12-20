"""protocol 内置适配器与 RequestSpec/Result 的空值省略投影。

13 个 host-backed 内置适配器（硬编码 builder，非声明式 manifest）。GenerationRequest/
RequestSpec/CreateResult/PollResult 用 dict，序列化时按各字段的可选性省略空值。
"""
from urllib.parse import quote, quote_plus

from .. import channel_url
from .helpers import (
    ProtocolError, apply_seedance_body_fields, compact_map, copy_if, data_mime,
    data_payload, decode_object, default_int, default_value, first_string,
    gemini_veo_videos, has_video_image_role, media_from_array, media_role,
    media_value, media_values, merge_extra, merge_maps, normalize_status, obj,
    ordered_frame_images, split_video_images, wrap_builtin_create,
    attach_last_frame_metadata,
)


def marshal_auth(a):
    a = a or {}
    out = {"type": a.get("type", ""), "field": a.get("field", "")}
    for key in ("secretField", "header", "prefix", "query", "username", "service", "region"):
        if a.get(key):
            out[key] = a[key]
    return out


def marshal_media(m):
    out = {}
    for key in ("id", "url", "dataUrl", "kind", "role", "mimeType", "name"):
        if m.get(key):
            out[key] = m[key]
    if m.get("order"):
        out["order"] = m["order"]
    if m.get("weight"):
        out["weight"] = m["weight"]
    if m.get("metadata"):
        out["metadata"] = m["metadata"]
    if m.get("ephemeral"):
        out["ephemeral"] = True
    return out


def marshal_result(r):
    if r is None:
        return None
    out = {}
    for key in ("images", "videos", "audios"):
        if r.get(key):
            out[key] = [marshal_media(m) for m in r[key]]
    if r.get("text"):
        out["text"] = r["text"]
    if r.get("reasoning"):
        out["reasoning"] = r["reasoning"]
    if r.get("usage"):
        out["usage"] = r["usage"]
    return out


def marshal_create_result(r):
    out = {"status": r.get("status", "")}
    if r.get("taskId"):
        out["taskId"] = r["taskId"]
    if r.get("result") is not None:
        out["result"] = marshal_result(r["result"])
    if r.get("message"):
        out["message"] = r["message"]
    return out


def marshal_spec(spec):
    out = {"method": spec.get("method", ""), "path": spec.get("path", ""),
           "contentType": spec.get("contentType", "")}
    if spec.get("defaultPathPrefix"):
        out["defaultPathPrefix"] = spec["defaultPathPrefix"]
    if spec.get("originPath"):
        out["originPath"] = True
    if spec.get("headers"):
        out["headers"] = spec["headers"]
    if spec.get("query"):
        out["query"] = spec["query"]
    if spec.get("body") is not None:
        out["body"] = spec["body"]
    if spec.get("files"):
        out["files"] = spec["files"]
    out["auth"] = marshal_auth(spec.get("auth"))
    return out


def json_spec(method, path, body):
    return {"method": method, "path": path, "contentType": "application/json", "body": body}


def _images(r):
    return r.get("images") or []


def _videos(r):
    return r.get("videos") or []


def _audios(r):
    return r.get("audios") or []


def parse_chat_response(payload):
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProtocolError("chat response has no choices")
    choice = obj(choices[0]) or {}
    message = obj(choice.get("message")) or {}
    return {"status": "succeeded", "result": {"text": first_string(message, "content"), "usage": obj(payload.get("usage"))}}


def parse_responses_response(payload):
    text = first_string(payload, "output_text", "text")
    if text == "":
        output = payload.get("output")
        if isinstance(output, list):
            for item in output:
                if isinstance(item, dict):
                    text = first_string(item, "text", "content")
                    if text != "":
                        break
    return {"status": "succeeded", "result": {"text": text, "usage": obj(payload.get("usage"))}}


def parse_claude_response(payload):
    content = payload.get("content")
    text = ""
    for item in content if isinstance(content, list) else []:
        if isinstance(item, dict) and first_string(item, "type") == "text":
            text += first_string(item, "text")
    return {"status": "succeeded", "result": {"text": text, "usage": obj(payload.get("usage"))}}


def parse_async_create(payload):
    tid = first_string(payload, "id", "task_id", "taskId", "request_id")
    status = normalize_status(first_string(payload, "status", "state"))
    task = obj(payload.get("task"))
    if task is not None:
        tid = default_value(first_string(task, "id", "task_id", "taskId", "request_id"), tid)
        status = normalize_status(default_value(first_string(task, "status", "state"), status))
    data = obj(payload.get("data"))
    if data is not None:
        tid = default_value(first_string(data, "id", "task_id", "taskId", "request_id"), tid)
        status = normalize_status(default_value(first_string(data, "status", "state"), status))
    if tid == "":
        raise ProtocolError("async response has no task id")
    if status == "":
        status = "pending"
    return {"taskId": tid, "status": status, "message": first_string(payload, "message", "error")}


def parse_async_media_poll(c, payload, capability):
    if capability not in ("image", "video", "audio"):
        raise ProtocolError(f'unsupported async media capability "{capability}"')
    status = normalize_status(first_string(payload, "status", "state", "task_status"))
    task = obj(payload.get("task"))
    if task is not None:
        status = normalize_status(default_value(first_string(task, "status", "state", "task_status"), status))
        payload = merge_maps(task, payload)
    data = obj(payload.get("data"))
    if data is not None:
        payload = merge_maps(data, payload)
        status = normalize_status(default_value(first_string(data, "status", "state", "task_status"), status))
    file = obj(payload.get("file"))
    if file is not None:
        payload = merge_maps(file, payload)
    metadata = obj(payload.get("metadata"))
    if metadata is not None:
        generation_status = normalize_status(first_string(metadata, "generation_status", "generationStatus"))
        payload = merge_maps(metadata, payload)
        if generation_status != "":
            status = generation_status
    if status == "":
        failure = obj(payload.get("error"))
        if failure is not None and first_string(failure, "message", "detail", "code") != "":
            status = "failed"
        else:
            status = "processing"
    result_kind = capability
    references = media_from_array(payload.get(result_kind + "s"), capability)
    references += media_from_array(payload.get("data"), capability)
    content = obj(payload.get("content"))
    if content is not None:
        references += media_from_array([content], capability)
    keys = [result_kind + "_url", result_kind + "Url", "result_url", "download_url", "downloadUrl", "url"]
    if result_kind == "video":
        keys.append("object")
    value = first_string(payload, *keys)
    if value != "":
        references.append({"url": value, "kind": result_kind})
    result = {}
    if capability == "image":
        result["images"] = references
    elif capability == "audio":
        result["audios"] = references
    elif capability == "video":
        attach_last_frame_metadata(references, payload)
        result["videos"] = references
    if status == "succeeded" and not references:
        result = None
    message = first_string(payload, "message", "error", "fail_reason")
    failure = obj(payload.get("error"))
    if failure is not None:
        message = default_value(first_string(failure, "message", "detail", "code"), message)
    if message == "":
        base_resp = obj(payload.get("base_resp"))
        if base_resp is not None:
            message = first_string(base_resp, "status_msg")
    return {"taskId": default_value(first_string(payload, "id", "task_id", "taskId"), c.get("taskId", "")),
            "status": status, "result": result, "message": message}


def _modelscope_failure(payload):
    """ModelScope 失败原因：官方失败响应把原因放在 errors[]（也可能是字符串/对象）。"""
    message = first_string(payload, "message", "fail_reason", "error")
    if message != "":
        return message
    errors = payload.get("errors")
    if isinstance(errors, str):
        return errors.strip()
    if isinstance(errors, dict):
        return first_string(errors, "message", "detail", "code")
    if isinstance(errors, list):
        parts = []
        for item in errors:
            if isinstance(item, str):
                parts.append(item.strip())
            elif isinstance(item, dict):
                parts.append(first_string(item, "message", "detail", "code", "error"))
        return "; ".join([part for part in parts if part])
    return ""


def parse_modelscope_poll(c, payload):
    """ModelScope 异步生图轮询：task_status SUCCEED/FAILED + output_images[] 提取。"""
    status = normalize_status(first_string(payload, "task_status", "status", "state"))
    if status == "":
        status = "processing"
    images = []
    output = payload.get("output_images")
    if isinstance(output, list):
        for url in output:
            if isinstance(url, str) and url.strip():
                images.append({"url": url.strip(), "kind": "image"})
    if not images:
        value = first_string(payload, "output_image_url", "image_url", "url")
        if value != "":
            images.append({"url": value, "kind": "image"})
    result = {"images": images} if images else None
    return {"taskId": default_value(first_string(payload, "task_id", "id", "taskId"), c.get("taskId", "")),
            "status": status, "result": result, "message": _modelscope_failure(payload)}


def parse_modelscope_create(payload):
    """ModelScope 异步提交：官方允许提交阶段直接回 status=FAILED（参数非法等），
    必须在拿 task_id 之前判错，否则会拿一个不存在的任务去轮询。"""
    status = normalize_status(first_string(payload, "status", "state", "task_status"))
    if status == "failed":
        raise ProtocolError(_modelscope_failure(payload) or "ModelScope 任务提交失败")
    return parse_async_create(payload)


def parse_modelscope_media_poll(c, payload, capability):
    """ModelScope 音频/视频轮询：task_status SUCCEED/FAILED，成功结果在 outputs.url（文档 §7/§8）。"""
    if capability not in ("video", "audio"):
        raise ProtocolError(f'unsupported modelscope media capability "{capability}"')
    status = normalize_status(first_string(payload, "task_status", "status", "state"))
    if status == "":
        status = "processing"
    outputs = obj(payload.get("outputs"))
    url = first_string(outputs, "url", capability + "_url") if outputs is not None else ""
    if url == "":
        url = first_string(payload, capability + "_url", "url")
    items = [{"url": url, "kind": capability}] if url != "" else []
    result = {capability + "s": items} if items else None
    return {"taskId": default_value(first_string(payload, "task_id", "id", "taskId"), c.get("taskId", "")),
            "status": status, "result": result, "message": _modelscope_failure(payload)}


def parse_jimeng_create(payload):
    tid = first_string(payload, "task_id", "taskId", "id")
    data = obj(payload.get("data"))
    if data is not None:
        tid = default_value(first_string(data, "task_id", "taskId", "id"), tid)
    if tid == "":
        raise ProtocolError("Jimeng response has no task id")
    return {"taskId": tid, "status": "pending"}


def parse_gemini_veo_create(payload):
    tid = first_string(payload, "name")
    if tid == "":
        raise ProtocolError("Gemini Veo response has no operation name")
    return {"taskId": tid, "status": "pending"}


def parse_gemini_veo_poll(c, payload):
    tid = default_value(first_string(payload, "name"), c.get("taskId", ""))
    failure = obj(payload.get("error"))
    if failure is not None:
        message = first_string(failure, "message", "status") or "Gemini Veo operation failed"
        return {"taskId": tid, "status": "failed", "message": message}
    if payload.get("done") is not True:
        return {"taskId": tid, "status": "processing"}
    response = obj(payload.get("response"))
    videos = gemini_veo_videos(response)
    if not videos:
        return {"taskId": tid, "status": "succeeded"}
    return {"taskId": tid, "status": "succeeded", "result": {"videos": videos}}


def parse_agnes_create(payload):
    tid = first_string(payload, "video_id", "task_id", "id")
    if tid == "":
        raise ProtocolError("Agnes 创建响应没有 video_id")
    status = normalize_status(first_string(payload, "status")) or "pending"
    return {"taskId": tid, "status": status}


def parse_agnes_poll(c, payload):
    tid = default_value(first_string(payload, "video_id", "task_id", "id"), c.get("taskId", ""))
    status = normalize_status(first_string(payload, "status")) or "processing"
    message = first_string(payload, "message", "detail")
    failure = obj(payload.get("error"))
    if failure is not None:
        message = default_value(first_string(failure, "message", "detail", "code"), message)
    if status == "failed":
        return {"taskId": tid, "status": status, "message": default_value(message, "Agnes 视频生成失败")}
    if status != "succeeded":
        return {"taskId": tid, "status": status, "message": message}
    metadata = obj(payload.get("metadata")) or {}
    video_url = first_string(metadata, "url") or first_string(payload, "url")
    if video_url == "":
        raise ProtocolError("Agnes 完成响应没有返回视频 URL")
    return {"taskId": tid, "status": status, "result": {"videos": [{"url": video_url, "kind": "video"}]}}


def _default_poll(info):
    def poll(c):
        path = (info.get("poll") or "").strip()
        index = path.find(" ")
        if index > 0:
            path = path[index + 1:].strip()
        tid = c.get("taskId", "")
        path = path.replace("{task_id}", quote(tid, safe=""), 1)
        path = path.replace("{request_id}", quote(tid, safe=""), 1)
        path = path.replace("{id}", quote_plus(tid), 1)
        return {"method": "GET", "path": path}
    return poll


def _video_adapter(info, create, poll=None):
    wrapped = wrap_builtin_create(info, "video", create)
    return {"info": info, "create": wrapped, "parseCreate": parse_async_create,
            "poll": poll or _default_poll(info),
            "parsePoll": lambda c, payload: parse_async_media_poll(c, payload, "video")}


def _metadata(mid, name, vendor, capability, create, poll, content_type):
    return {"id": mid, "version": "1.0.0", "name": name, "vendor": vendor,
            "categories": [capability], "create": create, "poll": poll,
            "contentType": content_type, "enabled": True, "installable": True, "legacyAliases": []}


def _chat_adapter():
    info = _metadata("chat-completion", "OpenAI Chat Completions", "OpenAI", "text", "POST /v1/chat/completions", "", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "messages": [{"role": "user", "content": r.get("prompt", "")}]}
        merge_extra(body, r.get("extra"), "messages", "temperature", "top_p", "max_tokens", "stream", "tools", "response_format")
        return json_spec("POST", "/v1/chat/completions", body)

    return {"info": info, "create": create, "parseCreate": parse_chat_response}


def _responses_adapter():
    info = _metadata("openai-response", "OpenAI Responses", "OpenAI", "text", "POST /v1/responses", "", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "input": r.get("prompt", "")}
        merge_extra(body, r.get("extra"), "input", "instructions", "temperature", "top_p", "max_output_tokens", "stream", "tools", "text")
        return json_spec("POST", "/v1/responses", body)

    return {"info": info, "create": create, "parseCreate": parse_responses_response}


def _claude_adapter():
    info = _metadata("claude-api", "Claude API", "Anthropic", "text", "POST /v1/messages", "", "application/json")
    info["legacyAliases"] = ["anthropic-messages", "claude-messages"]

    def create(r):
        body = {"model": r.get("model", ""), "max_tokens": 4096, "messages": [{"role": "user", "content": r.get("prompt", "")}]}
        merge_extra(body, r.get("extra"), "max_tokens", "system", "messages", "temperature", "top_p", "top_k", "tools", "tool_choice", "stream")
        spec = json_spec("POST", "/v1/messages", body)
        spec["headers"] = {"anthropic-version": "2023-06-01"}
        return spec

    return {"info": info, "create": create, "parseCreate": parse_claude_response}


def _newapi_adapter():
    info = _metadata("newapi", "OpenAI Videos", "OpenAI compatible", "video", "POST /v1/videos", "GET /v1/videos/{task_id}", "multipart/form-data")
    info["legacyAliases"] = ["openai-video", "openai-videos"]

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", "")}
        if r.get("duration", 0) > 0:
            body["seconds"] = str(r["duration"])
        if r.get("aspectRatio"):
            body["size"] = r["aspectRatio"]
        if _images(r):
            body["input_reference"] = media_values(_images(r))
        return {"method": "POST", "path": "/v1/videos", "contentType": "multipart/form-data", "body": body}

    return _video_adapter(info, create)


def _newapi_channel2_adapter():
    info = _metadata("newapi-channel-2", "NewAPI Video Generations", "NewAPI", "video", "POST /v1/video/generations", "GET /v1/video/generations/{task_id}", "application/json")
    info["legacyAliases"] = ["newapi-video-generations"]

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", ""), "seconds": str(default_int(r.get("duration", 0), 6)),
                "aspect_ratio": default_value(r.get("aspectRatio", ""), "16:9")}
        copy_if(body, "resolution", r.get("resolution", ""))
        if r.get("generateAudio"):
            body["generate_audio"] = True
        if _images(r):
            urls = media_values(_images(r))
            body["image_urls"] = urls
            if urls:
                first_url = urls[0]
                for image in _images(r):
                    if (image.get("role") or "").strip() == "first_frame":
                        candidate = media_value(image)
                        if candidate != "":
                            first_url = candidate
                            break
                body["image"] = first_url
                body["image_url"] = first_url
        if _videos(r):
            body["video_urls"] = media_values(_videos(r))
        if _audios(r):
            body["audio_urls"] = media_values(_audios(r))
        return json_spec("POST", "/v1/video/generations", body)

    return _video_adapter(info, create)


def _newapi_channel1_adapter():
    info = _metadata("newapi-channel-1", "NewAPI 媒体任务", "NewAPI", "video", "POST /v1/videos", "GET /v1/videos/{task_id}", "application/json")

    def create(r):
        media = []
        for image in _images(r):
            media.append({"type": media_role(image, "reference_image"), "url": media_value(image)})
        for video in _videos(r):
            media.append({"type": "reference_video", "url": media_value(video)})
        for audio in _audios(r):
            media.append({"type": "reference_voice", "url": media_value(audio)})
        inp = {"prompt": r.get("prompt", "")}
        if media:
            inp["media"] = media
        parameters = {"resolution": default_value(r.get("resolution", ""), "720P"), "ratio": default_value(r.get("aspectRatio", ""), "16:9"),
                      "duration": default_int(r.get("duration", 0), 5)}
        if r.get("watermark"):
            parameters["watermark"] = True
        return json_spec("POST", "/v1/videos", {"model": r.get("model", ""), "input": inp, "parameters": parameters})

    return _video_adapter(info, create)


def _xai_adapter():
    info = _metadata("xai-video", "xAI 官方视频", "xAI", "video", "POST /v1/videos/generations", "GET /v1/videos/{request_id}", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", ""), "duration": default_int(r.get("duration", 0), 6),
                "aspect_ratio": default_value(r.get("aspectRatio", ""), "16:9"), "resolution": default_value(r.get("resolution", ""), "720p")}
        frames, references, unspecified = split_video_images(_images(r))
        if frames and references:
            raise ProtocolError("xAI 视频协议不能同时混用首尾帧和角色参考图")
        if len(frames) > 1:
            raise ProtocolError("xAI 视频协议最多支持 1 张起始图，不支持尾帧输入")
        if len(frames) == 1:
            body["image"] = {"url": media_value(frames[0])}
        elif references:
            body["reference_images"] = [{"url": media_value(i)} for i in references]
        elif len(unspecified) == 1:
            body["image"] = {"url": media_value(unspecified[0])}
        elif len(unspecified) > 1:
            body["reference_images"] = [{"url": media_value(i)} for i in unspecified]
        return json_spec("POST", "/v1/videos/generations", body)

    return _video_adapter(info, create)


def _ark_adapter():
    info = _metadata("volcengine-ark-video", "火山方舟视频", "Volcengine Ark", "video", "POST /api/v3/contents/generations/tasks", "GET /api/v3/contents/generations/tasks/{task_id}", "application/json")

    def create(r):
        if len(_images(r)) > 9 or len(_videos(r)) > 3 or len(_audios(r)) > 3:
            raise ProtocolError("火山方舟全模态参考最多支持 9 张图片、3 个视频和 3 个音频")
        if _audios(r) and not _images(r) and not _videos(r):
            raise ProtocolError("火山方舟全模态参考不支持纯音频或文本+音频，请同时添加参考图片或参考视频")
        content = [{"type": "text", "text": r.get("prompt", "")}]
        for image in _images(r):
            content.append({"type": "image_url", "image_url": {"url": media_value(image)}, "role": media_role(image, "reference_image")})
        for video in _videos(r):
            content.append({"type": "video_url", "video_url": {"url": media_value(video)}, "role": "reference_video"})
        for audio in _audios(r):
            content.append({"type": "audio_url", "audio_url": {"url": media_value(audio)}, "role": "reference_audio"})
        body = {"model": r.get("model", ""), "content": content, "ratio": default_value(r.get("aspectRatio", ""), "16:9"),
                "resolution": default_value(r.get("resolution", ""), "720p"), "duration": default_int(r.get("duration", 0), 5)}
        if r.get("generateAudio"):
            body["generate_audio"] = True
        if r.get("watermark"):
            body["watermark"] = True
        return json_spec("POST", "/api/v3/contents/generations/tasks", body)

    return _video_adapter(info, create)


def _jimeng_adapter():
    info = _metadata("volcengine-jimeng-video", "即梦官方视频", "Volcengine Jimeng", "video", "POST CVSync2AsyncSubmitTask", "POST CVSync2AsyncGetResult", "application/json + AK/SK signature")

    def create(r):
        body = {"req_key": r.get("model", ""), "prompt": r.get("prompt", "")}
        if _images(r):
            body["image_urls"] = media_values(_images(r))
        merge_extra(body, r.get("extra"), "req_key", "prompt", "image_urls", "duration", "ratio", "resolution")
        return json_spec("POST", "/CVSync2AsyncSubmitTask", body)

    def poll(c):
        return json_spec("POST", "/CVSync2AsyncGetResult", {"req_key": c.get("model", ""), "task_id": c.get("taskId", "")})

    adapter = _video_adapter(info, create, poll)
    adapter["parseCreate"] = parse_jimeng_create
    adapter["parsePoll"] = lambda c, payload: parse_async_media_poll(c, payload, "image")
    return adapter


def _gemini_veo_adapter():
    info = _metadata("gemini-veo", "Gemini Veo", "Google", "video", "POST /v1beta/models/{model}:predictLongRunning", "GET /v1beta/{operation_name}", "application/json")

    def create(r):
        if has_video_image_role(_images(r), "reference_image"):
            raise ProtocolError("Gemini Veo 当前不支持角色或风格参考图生视频，请改用支持 reference_to_video 的模型")
        instance = {"prompt": r.get("prompt", "")}
        if _images(r):
            image = _images(r)[0]
            instance["image"] = {"inlineData": {"mimeType": data_mime(image.get("dataUrl", "")), "data": data_payload(image.get("dataUrl", ""))}}
        body = {"instances": [instance], "parameters": compact_map({"aspectRatio": r.get("aspectRatio", ""), "durationSeconds": r.get("duration", 0),
                                                                    "resolution": r.get("resolution", ""), "generateAudio": r.get("generateAudio", False)})}
        return json_spec("POST", "/v1beta/models/" + quote(r.get("model", ""), safe="") + ":predictLongRunning", body)

    def poll(c):
        operation = c.get("taskId", "").lstrip("/")
        if not operation.startswith("operations/"):
            operation = "operations/" + operation
        return {"method": "GET", "path": "/v1beta/" + operation}

    return {"info": info, "create": create, "parseCreate": parse_gemini_veo_create, "poll": poll, "parsePoll": parse_gemini_veo_poll}


def _novita_adapter():
    info = _metadata("novita-video", "Novita 视频", "Novita", "video", "POST /v3/video/create", "GET /v3/async/task-result?task_id={id}", "application/json")

    def create(r):
        if has_video_image_role(_images(r), "reference_image"):
            raise ProtocolError("Novita 视频当前不支持角色或风格参考图生视频，请改用支持 reference_to_video 的模型")
        body = {"model_name": r.get("model", ""), "prompt": r.get("prompt", ""), "duration": default_int(r.get("duration", 0), 5),
                "aspect_ratio": default_value(r.get("aspectRatio", ""), "16:9")}
        if _images(r):
            body["image_url"] = media_value(_images(r)[0])
        return json_spec("POST", "/v3/video/create", body)

    return _video_adapter(info, create)


def _minimax_adapter():
    info = _metadata("minimax-video", "MiniMax 视频", "MiniMax", "video", "POST /v2/video_generation", "GET /v2/query/video_generation/{task_id}", "application/json")

    def create(r):
        content = [{"type": "text", "text": r.get("prompt", "")}]
        for image in _images(r):
            content.append({"type": "image_url", "image_url": {"url": media_value(image)}, "role": media_role(image, "reference_image")})
        for video in _videos(r):
            content.append({"type": "video_url", "video_url": {"url": media_value(video)}, "role": "reference_video"})
        for audio in _audios(r):
            content.append({"type": "audio_url", "audio_url": {"url": media_value(audio)}, "role": "reference_audio"})
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", ""), "duration": default_int(r.get("duration", 0), 6), "content": content}
        merge_extra(body, r.get("extra"), "model", "prompt", "duration", "content", "resolution", "aspect_ratio")
        return json_spec("POST", "/v2/video_generation", body)

    return _video_adapter(info, create)


MODELSCOPE_IMAGE_PROTOCOL = "modelscope-image"
MODELSCOPE_VIDEO_PROTOCOL = "modelscope-video"
MODELSCOPE_AUDIO_PROTOCOL = "modelscope-audio"

# ModelScope 三类 AIGC 都是异步任务：提交拿 task_id，轮询必须带对应的
# X-ModelScope-Task-Type，否则上游按错误的任务类型解析（文档 §6~§9）。
MODELSCOPE_TASK_TYPES = {"image": "image_generation", "video": "video_generation", "audio": "audio_generation"}


def _modelscope_poll(capability):
    def poll(c):
        tid = quote(c.get("taskId", ""), safe="")
        return {"method": "GET", "path": "/tasks/" + tid,
                "headers": {"X-ModelScope-Task-Type": MODELSCOPE_TASK_TYPES[capability]}}
    return poll


def _modelscope_image_adapter():
    info = _metadata(MODELSCOPE_IMAGE_PROTOCOL, "ModelScope 图片", "ModelScope", "image",
                     "POST /v1/images/generations", "GET /v1/tasks/{task_id}", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", "")}
        merge_extra(body, r.get("extra"), "model", "prompt", "size", "n",
                    "negative_prompt", "seed", "steps", "guidance", "loras", "image_url")
        spec = json_spec("POST", "/images/generations", body)
        spec["headers"] = {"X-ModelScope-Async-Mode": "true"}
        return spec

    return {"info": info, "create": create, "parseCreate": parse_modelscope_create,
            "poll": _modelscope_poll("image"), "parsePoll": parse_modelscope_poll}


def _modelscope_video_adapter():
    info = _metadata(MODELSCOPE_VIDEO_PROTOCOL, "ModelScope 视频", "ModelScope", "video",
                     "POST /v1/videos/generations", "GET /v1/tasks/{task_id}", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", "")}
        merge_extra(body, r.get("extra"), "model", "prompt", "size", "duration", "media",
                    "negative_prompt", "steps", "guidance", "seed", "loras")
        spec = json_spec("POST", "/videos/generations", body)
        spec["headers"] = {"X-ModelScope-Async-Mode": "true"}
        return spec

    return {"info": info, "create": create, "parseCreate": parse_modelscope_create,
            "poll": _modelscope_poll("video"),
            "parsePoll": lambda c, payload: parse_modelscope_media_poll(c, payload, "video")}


def _modelscope_audio_adapter():
    info = _metadata(MODELSCOPE_AUDIO_PROTOCOL, "ModelScope 音频", "ModelScope", "audio",
                     "POST /v1/audios/generations", "GET /v1/tasks/{task_id}", "application/json")

    def create(r):
        body = {"model": r.get("model", ""), "prompt": r.get("prompt", "")}
        merge_extra(body, r.get("extra"), "model", "prompt", "lyrics", "duration")
        spec = json_spec("POST", "/audios/generations", body)
        spec["headers"] = {"X-ModelScope-Async-Mode": "true"}
        return spec

    return {"info": info, "create": create, "parseCreate": parse_modelscope_create,
            "poll": _modelscope_poll("audio"),
            "parsePoll": lambda c, payload: parse_modelscope_media_poll(c, payload, "audio")}

# ---- 阿里云 Token Plan 原生媒体协议（图片 / 视频 / 语音） ----
# Token Plan 网关只暴露原生 DashScope 路径做媒体能力：OpenAI 兼容的
# /images/generations、/audio/speech、/videos/generations 一律 url error。

TOKEN_PLAN_IMAGE_PROTOCOL = "dashscope-token-plan-image"
TOKEN_PLAN_VIDEO_PROTOCOL = "dashscope-token-plan-video"
TOKEN_PLAN_TTS_PROTOCOL = "dashscope-token-plan-tts"

TOKEN_PLAN_IMAGE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
TOKEN_PLAN_VIDEO_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TOKEN_PLAN_TTS_PATH = "/api/v1/services/audio/tts/SpeechSynthesizer"
TOKEN_PLAN_TASK_PATH = "/api/v1/tasks/"
TOKEN_PLAN_DEFAULT_VOICE = "longanlingxin"

TOKEN_PLAN_MEDIA_PROTOCOLS = {
    "image": TOKEN_PLAN_IMAGE_PROTOCOL,
    "video": TOKEN_PLAN_VIDEO_PROTOCOL,
    "audio": TOKEN_PLAN_TTS_PROTOCOL,
}
# Token Plan 网关只暴露原生媒体路径，这些通用协议在 Token Plan 渠道上必然走错端点。
_TOKEN_PLAN_GENERIC_PROTOCOLS = {
    "image": ("", "openai-image", "openai", "images-generations"),
    "video": ("", "newapi", "newapi-channel-1", "newapi-channel-2", "openai-videos",
              "video-generations-json"),
    "audio": ("", "openai-audio", "async-audio"),
}
_TOKEN_PLAN_ASR_TOKENS = ("asr", "stt", "whisper", "transcrib", "speech-to-text")

TOKEN_PLAN_IMAGE_RATIO_SIZES = {
    "1:1": "1024*1024",
    "16:9": "1536*864",
    "9:16": "864*1536",
    "4:3": "1280*960",
    "3:4": "960*1280",
    "3:2": "1536*1024",
    "2:3": "1024*1536",
}


def _looks_like_asr_model(model):
    name = str(model or "").strip().lower()
    return any(token in name for token in _TOKEN_PLAN_ASR_TOKENS)


def token_plan_image_size(value):
    """把界面传来的比例或尺寸规整成 Token Plan 图片接口要求的 <宽>*<高>。"""
    text = str(value or "").strip().lower().replace("×", "x")
    if text in ("", "auto"):
        return ""
    if text in TOKEN_PLAN_IMAGE_RATIO_SIZES:
        return TOKEN_PLAN_IMAGE_RATIO_SIZES[text]
    parts = [part.strip() for part in text.replace("x", "*").split("*")]
    if len(parts) == 2 and all(part.isdigit() and int(part) > 0 for part in parts):
        return f"{int(parts[0])}*{int(parts[1])}"
    return ""


def apply_token_plan_protocol(config, capability):
    """Token Plan 渠道的媒体任务统一改走原生协议，已有配置无需手工重选。

    用户在“第三方模型服务”里填 compatible-mode 地址时，模型档案会按能力默认成
    openai-image 等协议，请求打到 /images/generations 被网关以 url error 拒绝。
    仅在渠道确属 Token Plan 且当前协议是通用默认值/原生协议时改写。
    """
    target = TOKEN_PLAN_MEDIA_PROTOCOLS.get(capability or "")
    if not target or not isinstance(config, dict):
        return config
    base = config.get("baseURL") or config.get("baseUrl") or ""
    if not channel_url.is_token_plan_base(base):
        return config
    current = str(config.get("protocol") or config.get("interfaceType") or "").strip().lower()
    if current != target and current not in _TOKEN_PLAN_GENERIC_PROTOCOLS.get(capability, ()):
        return config
    if capability == "audio" and _looks_like_asr_model(config.get("model")):
        return config
    normalized = dict(config)
    normalized["protocol"] = target
    normalized["interfaceType"] = target
    return normalized


def _token_plan_size(value, fallback):
    """Token Plan 只认 <宽>*<高>；上游把 1024x1024 判为非法。"""
    text = str(value or "").strip()
    if text == "":
        return fallback
    return text.replace("x", "*").replace("X", "*")


def parse_token_plan_image(payload):
    output = obj(payload.get("output")) or {}
    images = []
    for choice in (output.get("choices") or []):
        message = obj(choice.get("message")) or {}
        for item in (message.get("content") or []):
            url = first_string(item, "image")
            if url != "":
                images.append({"url": url, "kind": "image"})
    if not images:
        raise ProtocolError("token plan image response has no image")
    return {"status": "succeeded", "result": {"images": images}, "usage": obj(payload.get("usage"))}


def parse_token_plan_tts(payload):
    output = obj(payload.get("output")) or {}
    audio = obj(output.get("audio")) or {}
    url = first_string(audio, "url")
    if url == "":
        raise ProtocolError("token plan tts response has no audio url")
    return {"status": "succeeded", "result": {"audios": [{"url": url, "kind": "audio"}]},
            "usage": obj(payload.get("usage"))}


def parse_token_plan_video_create(payload):
    output = obj(payload.get("output")) or {}
    tid = first_string(output, "task_id", "taskId") or first_string(payload, "task_id", "request_id")
    if tid == "":
        raise ProtocolError("token plan video response has no task id")
    return {"taskId": tid, "status": "pending"}


def parse_token_plan_video_poll(c, payload):
    output = obj(payload.get("output")) or {}
    status = normalize_status(first_string(output, "task_status", "status"))
    if status == "":
        status = "processing"
    video_url = first_string(output, "video_url")
    result = None
    if status == "succeeded" and video_url != "":
        result = {"videos": [{"url": video_url, "kind": "video"}]}
    message = first_string(payload, "message", "code")
    if message == "":
        message = first_string(output, "message")
    return {"taskId": default_value(first_string(output, "task_id"), c.get("taskId", "")),
            "status": status, "result": result, "message": message}


def _dashscope_token_plan_image_adapter():
    info = _metadata(TOKEN_PLAN_IMAGE_PROTOCOL, "阿里云 Token Plan 图片", "阿里云百炼", "image",
                     "POST " + TOKEN_PLAN_IMAGE_PATH, "", "application/json")

    def create(r):
        body = {"model": (r.get("model") or "").strip(),
                "input": {"messages": [{"role": "user", "content": [{"text": (r.get("prompt") or "").strip()}]}]},
                "parameters": {"n": 1}}
        size = token_plan_image_size(r.get("size")) or "1024*1024"
        body["parameters"]["size"] = size
        return json_spec("POST", TOKEN_PLAN_IMAGE_PATH, body)

    return {"info": info, "create": create, "parseCreate": parse_token_plan_image}


def _dashscope_token_plan_video_adapter():
    info = _metadata(TOKEN_PLAN_VIDEO_PROTOCOL, "阿里云 Token Plan 视频", "阿里云百炼", "video",
                     "POST " + TOKEN_PLAN_VIDEO_PATH, "GET /api/v1/tasks/{task_id}", "application/json")

    def create(r):
        body = {"model": (r.get("model") or "").strip(),
                "input": {"prompt": (r.get("prompt") or "").strip()},
                "parameters": {"size": _token_plan_size(r.get("size"), "1920*1080")}}
        spec = json_spec("POST", TOKEN_PLAN_VIDEO_PATH, body)
        # 网关只接受异步任务：缺这个头会回 403「不支持同步调用」。
        spec["headers"] = {"X-DashScope-Async": "enable"}
        return spec

    def poll(c):
        tid = quote(c.get("taskId", ""), safe="")
        return {"method": "GET", "path": TOKEN_PLAN_TASK_PATH + tid}

    return {"info": info, "create": create, "parseCreate": parse_token_plan_video_create,
            "poll": poll, "parsePoll": parse_token_plan_video_poll}


def _dashscope_token_plan_tts_adapter():
    info = _metadata(TOKEN_PLAN_TTS_PROTOCOL, "阿里云 Token Plan 语音", "阿里云百炼", "audio",
                     "POST " + TOKEN_PLAN_TTS_PATH, "", "application/json")

    def create(r):
        voice = (r.get("voice") or "").strip() or TOKEN_PLAN_DEFAULT_VOICE
        body = {"model": (r.get("model") or "").strip(),
                "input": {"text": (r.get("prompt") or "").strip(), "voice": voice,
                          "format": (r.get("format") or "wav").strip().lower()}}
        spec = json_spec("POST", TOKEN_PLAN_TTS_PATH, body)
        return spec

    return {"info": info, "create": create, "parseCreate": parse_token_plan_tts}


def _normalize_agnes_v25_resolution(value):
    s = (value or "").strip().lower()
    if s in ("", "auto", "720", "720p"):
        return "720P"
    if s in ("960", "960p"):
        return "960P"
    if s in ("2k", "1440", "1440p"):
        return "2K"
    raise ProtocolError("Agnes Video 2.5 分辨率必须是 720P、960P 或 2K")


def _normalize_agnes_v25_aspect_ratio(value):
    normalized = (value or "").strip().lower().replace("×", "x")
    if normalized in ("", "auto"):
        return "16:9"
    ratios = ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
    if normalized in ratios:
        return normalized
    dimensions = normalized.split("x")
    if len(dimensions) == 2:
        try:
            width, height = int(dimensions[0]), int(dimensions[1])
        except ValueError:
            width = height = 0
        if 0 < width <= 1_000_000 and 0 < height <= 1_000_000:
            for ratio in ratios:
                rw, rh = (int(p) for p in ratio.split(":"))
                if width * rh == height * rw:
                    return ratio
    raise ProtocolError("Agnes Video 2.5 画幅必须是 21:9、16:9、4:3、1:1、3:4 或 9:16")


def _build_agnes_v25_body(r):
    frames, references, _ = split_video_images(_images(r))
    if frames and (references or _videos(r) or _audios(r)):
        raise ProtocolError("Agnes 2.5 不能同时混用首尾帧和角色、视频或音频参考素材")
    extra = r.get("extra") or {}
    mode = first_string(extra, "mode")
    if mode == "":
        op = (r.get("operation") or "").strip()
        if op in ("reference_to_video", "audio_to_video"):
            mode = "reference"
        elif op == "image_to_video":
            mode = "keyframe"
        elif _videos(r) or _audios(r) or references:
            mode = "reference"
        elif frames:
            mode = "keyframe"
        elif len(_images(r)) > 2:
            mode = "reference"
        elif _images(r):
            mode = "keyframe"
        else:
            mode = "text"
    if mode not in ("text", "keyframe", "reference"):
        raise ProtocolError("Agnes 2.5 mode 必须是 text、keyframe 或 reference")
    seconds = default_int(r.get("duration", 0), 5)
    size = _normalize_agnes_v25_resolution(default_value(r.get("resolution", ""), first_string(extra, "size")))
    aspect_ratio = _normalize_agnes_v25_aspect_ratio(default_value(r.get("aspectRatio", ""), first_string(extra, "aspect_ratio")))
    if r.get("model") == "agnes-video-2.5-flash":
        if size != "720P":
            raise ProtocolError("Agnes Video 2.5 Flash 仅支持 720P")
        if len(_images(r)) > 5:
            raise ProtocolError("Agnes Video 2.5 Flash 最多支持 5 张参考图")
        if _videos(r):
            raise ProtocolError("Agnes Video 2.5 Flash 不支持参考视频")
    elif size not in ("720P", "960P", "2K"):
        raise ProtocolError("Agnes Video 2.5 size 必须是 720P、960P 或 2K")
    body = {"model": r.get("model", ""), "prompt": r.get("prompt", ""), "mode": mode, "seconds": str(seconds),
            "size": size, "aspect_ratio": aspect_ratio, "n": 1}
    if "seed" in extra:
        body["seed"] = extra["seed"]
    if mode == "text":
        if _images(r) or _videos(r) or _audios(r):
            raise ProtocolError("Agnes 2.5 text 模式不接受参考媒体")
    elif mode == "keyframe":
        if not _images(r) or len(_images(r)) > 2 or _videos(r) or _audios(r):
            raise ProtocolError("Agnes 2.5 keyframe 模式需要 1 到 2 张图片，且不接受音视频参考")
        _, refs, _ = split_video_images(_images(r))
        if refs:
            raise ProtocolError("Agnes 2.5 keyframe 模式不能混用角色或风格参考图")
        frame_images = ordered_frame_images(_images(r))
        if not frame_images:
            raise ProtocolError("Agnes 2.5 keyframe 模式缺少首帧图片")
        body["first_frame"] = media_value(frame_images[0])
        if len(frame_images) > 1:
            body["last_frame"] = media_value(frame_images[1])
    elif mode == "reference":
        if not (_images(r) or _videos(r) or _audios(r)):
            raise ProtocolError("Agnes 2.5 reference 模式至少需要一种参考媒体")
        if _images(r):
            body["images"] = media_values(_images(r))
        if _audios(r):
            body["audios"] = media_values(_audios(r))
        if _videos(r):
            body["videos"] = [{"url": media_value(v)} for v in _videos(r)]
    return compact_map(body)


def _build_agnes_v20_body(r):
    if _videos(r) or _audios(r):
        raise ProtocolError("Agnes Video V2.0 不支持参考视频或音频")
    _, references, _ = split_video_images(_images(r))
    if r.get("operation") == "reference_to_video" or references:
        raise ProtocolError("Agnes Video V2.0 不支持角色或风格参考图模式，请改用 Agnes Video 2.5")
    extra = r.get("extra") or {}
    body = {"model": r.get("model", ""), "prompt": r.get("prompt", "")}
    merge_extra(body, extra, "mode", "width", "height", "num_frames", "frame_rate", "num_inference_steps", "seed", "negative_prompt")
    if r.get("duration", 0) > 0:
        frame_rate = 24
        fr = extra.get("frame_rate")
        if isinstance(fr, (int, float)) and not isinstance(fr, bool) and 1 <= fr <= 60:
            frame_rate = int(fr)
        if "frame_rate" not in extra:
            body["frame_rate"] = frame_rate
        if "num_frames" not in extra:
            target = r["duration"] * frame_rate
            frames = ((target - 1 + 4) // 8) * 8 + 1
            if frames > 441:
                frames = 441
            body["num_frames"] = frames
    ordered_images = ordered_frame_images(_images(r))
    if len(ordered_images) == 1:
        body["image"] = media_value(ordered_images[0])
    elif len(ordered_images) > 1:
        extra_body = dict(obj(extra.get("extra_body")) or {})
        extra_body["image"] = media_values(ordered_images)
        extra_body["mode"] = "keyframes"
        body["extra_body"] = extra_body
    elif obj(extra.get("extra_body")) is not None:
        body["extra_body"] = extra["extra_body"]
    return compact_map(body)


def _agnes_adapter():
    info = _metadata("agnes-video", "Agnes 视频", "Agnes AI", "video", "POST /v1/videos", "GET /agnesapi?video_id={id}&model_name={model}", "application/json")
    info["version"] = "1.2.0"

    def create(r):
        model = (r.get("model") or "").strip()
        if model == "agnes-video-v2.0":
            return json_spec("POST", "/v1/videos", _build_agnes_v20_body(r))
        if model in ("agnes-video-2.5", "agnes-video-2.5-flash"):
            return json_spec("POST", "/v1/videos", _build_agnes_v25_body(r))
        raise ProtocolError(f'Agnes 不支持模型 "{model}"')

    def poll(c):
        model = (c.get("model") or "").strip() or (c.get("request", {}).get("model") or "").strip()
        path = "/agnesapi?video_id=" + quote_plus(c.get("taskId", ""))
        if model != "":
            path += "&model_name=" + quote_plus(model)
        return {"method": "GET", "path": path, "originPath": True}

    return {"info": info, "create": create, "parseCreate": parse_agnes_create, "poll": poll, "parsePoll": parse_agnes_poll}

# ---- 处理类协议：AI 超分（fal）与视频去字幕（火山 MediaKit） ----
# 这些协议只做「处理」不做「生成」：它们的模型不出现在普通生成选择器里，
# 只在超分/去字幕入口按「渠道 + 模型」列出（见 domains/media/processing.py）。
# 插件包（plugin-packages/fal-upscale、volcengine-mediakit-subtitle-erase）负责声明
# 协议元数据与推荐模型，这里负责真正的请求构造与响应解析。

FAL_UPSCALE_IMAGE_PROTOCOL = "fal-upscale-image"
FAL_UPSCALE_VIDEO_PROTOCOL = "fal-upscale-video"
VOLCENGINE_SUBTITLE_ERASE_STANDARD_PROTOCOL = "volcengine-subtitle-erase-standard"
VOLCENGINE_SUBTITLE_ERASE_PRO_PROTOCOL = "volcengine-subtitle-erase-pro"

VOLCENGINE_SUBTITLE_ERASE_TASK_PATH = "/api/v1/tasks/"


def parse_fal_queue_create(payload):
    """fal 队列提交：只回 request_id 与排队状态，产物在轮询响应里。"""
    request_id = first_string(payload, "request_id", "requestId", "id")
    if request_id == "":
        raise ProtocolError("fal 队列提交响应没有 request_id")
    return {"taskId": request_id, "status": "pending"}


def parse_fal_queue_poll(c, payload):
    """fal 队列轮询：IN_QUEUE/IN_PROGRESS/COMPLETED/FAILED，产物在 response 里。"""
    status = (first_string(payload, "status") or "").strip().upper()
    response = obj(payload.get("response")) or {}
    message = first_string(payload, "message")
    failure = obj(payload.get("error"))
    if failure is not None:
        message = default_value(first_string(failure, "message", "detail", "code"), message)
    task_id = default_value(first_string(payload, "request_id", "requestId", "id"), c.get("taskId", ""))
    if status in ("COMPLETED", "SUCCEEDED", "SUCCEED"):
        images = media_from_array(response.get("images"), "image")
        videos = media_from_array(response.get("videos"), "video")
        if not videos:
            video = obj(response.get("video"))
            if video is not None:
                videos = media_from_array([video], "video")
        result = {}
        if images:
            result["images"] = images
        if videos:
            result["videos"] = videos
        if not result:
            return {"taskId": task_id, "status": "failed", "message": "fal 任务已完成但没有返回产物"}
        return {"taskId": task_id, "status": "succeeded", "result": result}
    if status in ("FAILED", "ERROR"):
        return {"taskId": task_id, "status": "failed", "message": message or "fal 任务失败"}
    return {"taskId": task_id, "status": "processing", "message": message}


def parse_volcengine_subtitle_create(payload):
    """火山 MediaKit 提交：返回 task_id，任务状态靠轮询。"""
    task_id = first_string(payload, "task_id", "taskId", "id")
    if task_id == "":
        raise ProtocolError("火山 MediaKit 提交响应没有 task_id")
    return {"taskId": task_id, "status": "pending"}


def parse_volcengine_subtitle_poll(c, payload):
    """火山 MediaKit 轮询：running/completed/failed，成功产物在 result.video_url。"""
    status = (first_string(payload, "status") or "").strip().lower()
    task_id = default_value(first_string(payload, "task_id", "taskId", "id"), c.get("taskId", ""))
    result = obj(payload.get("result")) or {}
    video_url = first_string(result, "video_url", "url")
    message = first_string(payload, "message")
    failure = obj(payload.get("error"))
    if failure is not None:
        message = default_value(first_string(failure, "message", "detail", "code"), message)
    if status in ("completed", "succeeded", "success"):
        if video_url == "":
            return {"taskId": task_id, "status": "failed", "message": "火山 MediaKit 任务完成但没有返回视频"}
        return {"taskId": task_id, "status": "succeeded", "result": {"videos": [{"url": video_url, "kind": "video"}]}}
    if status in ("failed", "error", "cancelled", "canceled"):
        return {"taskId": task_id, "status": "failed", "message": message or "火山 MediaKit 任务失败"}
    return {"taskId": task_id, "status": "processing", "message": message}


def _fal_upscale_adapter(protocol, media_kind):
    label = "fal Topaz 图片超分" if media_kind == "image" else "fal Topaz 视频超分"
    info = _metadata(protocol, label, "fal", media_kind,
                     "POST /{model}", "GET /{model}/requests/{task_id}", "application/json")

    def create(r):
        model = (r.get("model") or "").strip()
        if model == "":
            raise ProtocolError("fal 超分缺少模型")
        source = first_string(r, "sourceURL")
        if source == "":
            raise ProtocolError("fal 超分缺少素材链接")
        body = {"model": model}
        if media_kind == "image":
            body["image_url"] = source
        else:
            body["video_url"] = source
        factor = r.get("upscaleFactor")
        if isinstance(factor, (int, float)) and not isinstance(factor, bool) and 1 <= factor <= 4:
            body["upscale_factor"] = int(factor)
        # fal 的模型 ID 含斜杠（fal-ai/topaz/upscale/image），路径必须原样拼接，不能转义。
        return json_spec("POST", "/" + model, body)

    def poll(c):
        model = (c.get("model") or "").strip()
        return {"method": "GET", "path": "/" + model + "/requests/" + quote(c.get("taskId", ""), safe="")}

    return {"info": info, "create": create, "parseCreate": parse_fal_queue_create,
            "poll": poll, "parsePoll": parse_fal_queue_poll,
            "auth": {"type": "bearer", "prefix": "Key "},
            "operations": ["upscale"], "mediaType": media_kind}


def _volcengine_subtitle_erase_adapter(protocol, pro):
    path = "/api/v1/tools/erase-video-subtitle-pro" if pro else "/api/v1/tools/erase-video-subtitle"
    label = "火山 MediaKit 视频去字幕（专业版）" if pro else "火山 MediaKit 视频去字幕"
    info = _metadata(protocol, label, "Volcengine MediaKit", "video",
                     "POST " + path, "GET /api/v1/tasks/{task_id}", "application/json")

    def create(r):
        source = first_string(r, "sourceURL")
        if source == "":
            raise ProtocolError("火山 MediaKit 去字幕缺少素材链接")
        body = {"video_url": source}
        version = (r.get("modelVersion") or "").strip()
        if pro and version != "":
            body["model_version"] = version
        return json_spec("POST", path, body)

    def poll(c):
        return {"method": "GET", "path": VOLCENGINE_SUBTITLE_ERASE_TASK_PATH + quote(c.get("taskId", ""), safe="")}

    return {"info": info, "create": create, "parseCreate": parse_volcengine_subtitle_create,
            "poll": poll, "parsePoll": parse_volcengine_subtitle_poll,
            "auth": {"type": "bearer", "prefix": "Bearer "},
            "operations": ["subtitleErase"], "mediaType": "video"}


PROCESSING_ADAPTERS = {
    FAL_UPSCALE_IMAGE_PROTOCOL: _fal_upscale_adapter(FAL_UPSCALE_IMAGE_PROTOCOL, "image"),
    FAL_UPSCALE_VIDEO_PROTOCOL: _fal_upscale_adapter(FAL_UPSCALE_VIDEO_PROTOCOL, "video"),
    VOLCENGINE_SUBTITLE_ERASE_STANDARD_PROTOCOL: _volcengine_subtitle_erase_adapter(VOLCENGINE_SUBTITLE_ERASE_STANDARD_PROTOCOL, False),
    VOLCENGINE_SUBTITLE_ERASE_PRO_PROTOCOL: _volcengine_subtitle_erase_adapter(VOLCENGINE_SUBTITLE_ERASE_PRO_PROTOCOL, True),
}


def processing_adapter(protocol):
    """按协议 ID 取处理类适配器；不是处理类协议时返回 None。"""
    return PROCESSING_ADAPTERS.get((protocol or "").strip())


def builtins():
    adapters = [_chat_adapter(), _responses_adapter(), _claude_adapter(), _newapi_adapter(),
                _newapi_channel1_adapter(), _newapi_channel2_adapter(), _xai_adapter(), _ark_adapter(),
                _jimeng_adapter(), _gemini_veo_adapter(), _novita_adapter(), _minimax_adapter(), _agnes_adapter(),
                _modelscope_image_adapter(), _modelscope_video_adapter(), _modelscope_audio_adapter(),
                _dashscope_token_plan_image_adapter(), _dashscope_token_plan_video_adapter(),
                _dashscope_token_plan_tts_adapter()]
    adapters.extend(PROCESSING_ADAPTERS.values())
    return {a["info"]["id"]: a for a in adapters}


def resolve(registry, aid):
    aid = (aid or "").strip()
    if aid in registry:
        return registry[aid]
    for adapter in registry.values():
        info = adapter["info"]
        candidates = [info["id"]]
        if info["id"] == "gemini-generate-content":
            candidates.append("google-gemini-generate-content")
        candidates += info.get("legacyAliases", [])
        if aid in candidates:
            return adapter
    return None