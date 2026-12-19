"""protocol 声明式 manifest 适配器。

用表达式引擎求值插件 manifest 的 create/poll/response 模板。GenerationRequest 用 dict。
"""
import re
from urllib.parse import quote, urlparse

from .expression import (
    ManifestError, evaluate_manifest_value, interpolate_manifest_string,
    manifest_array, manifest_float, manifest_int, manifest_object,
    manifest_path_value, manifest_string, manifest_truthy,
)
from .helpers import (
    ProtocolError, apply_image_sequential_body_fields, apply_manifest_task_options,
    apply_seedance_body_fields, attach_last_frame_metadata, data_mime, data_payload,
    decode_object, default_value, first_string, normalize_status,
)

_VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
_HTML_VIDEO = re.compile(r"<video[^>]+src=['\"]([^'\"]+)['\"]", re.IGNORECASE)


def manifest_raw_model_id(request):
    model_id = (request.get("model") or "").strip()
    separator = model_id.rfind("::")
    if separator >= 0:
        model_id = model_id[separator + 2:].strip()
    return model_id


def _request_as_manifest_value(value):
    import json
    return json.loads(json.dumps(value, ensure_ascii=False))


def _media_source_type(value):
    if value.get("dataUrl"):
        return "data"
    if value.get("url"):
        return "url"
    return "unknown"


def manifest_media_values(values):
    result = []
    for index, value in enumerate(values or []):
        order = value.get("order", 0)
        if order == 0 and index > 0:
            order = index
        resolved = default_value(value.get("url", ""), value.get("dataUrl", ""))
        result.append({
            "id": value.get("id", ""), "url": value.get("url", ""), "dataUrl": value.get("dataUrl", ""),
            "value": resolved, "kind": value.get("kind", ""), "role": value.get("role", ""),
            "mimeType": value.get("mimeType", ""), "name": value.get("name", ""), "order": order,
            "weight": value.get("weight", 0), "metadata": value.get("metadata"),
            "source": {"type": _media_source_type(value), "value": resolved, "mimeType": value.get("mimeType", "")},
            "ephemeral": value.get("ephemeral", False),
        })
    return result


def _has_system_message(messages):
    return any((m.get("role") or "").strip() == "system" for m in messages or [])


def manifest_request_values(request):
    provider_options = _request_as_manifest_value(request.get("providerOptions") or {})
    user_content = []
    if (request.get("prompt") or "").strip() != "":
        user_content.append({"type": "text", "text": request["prompt"]})
    for img in request.get("images") or []:
        val = default_value(img.get("url", ""), img.get("dataUrl", ""))
        if val != "":
            user_content.append({"type": "image_url", "image_url": {"url": val}})
    for vid in request.get("videos") or []:
        val = default_value(vid.get("url", ""), vid.get("dataUrl", ""))
        if val != "":
            user_content.append({"type": "video_url", "video_url": {"url": val}})
    for aud in request.get("audios") or []:
        val = default_value(aud.get("url", ""), aud.get("dataUrl", ""))
        if val != "":
            user_content.append({"type": "audio_url", "audio_url": {"url": val}})
    messages = []
    instructions = (request.get("instructions") or "").strip()
    if instructions != "" and not _has_system_message(request.get("messages")):
        messages.append({"role": "system", "content": instructions})
    for message in request.get("messages") or []:
        if (message.get("role") or "").strip() == "" or message.get("content") is None:
            continue
        messages.append({"role": message["role"], "content": message["content"]})
    if user_content:
        content = user_content
        media_count = len(request.get("images") or []) + len(request.get("videos") or []) + len(request.get("audios") or [])
        if len(user_content) == 1 and media_count == 0:
            content = request.get("prompt", "")
        messages.append({"role": "user", "content": content})
    inputs = request.get("inputs") or []
    if not inputs:
        inputs = (request.get("images") or []) + (request.get("videos") or []) + (request.get("audios") or [])
    output = dict(request.get("output") or {})
    if output.get("count", 0) == 0:
        output["count"] = request.get("imageCount", 0)
    if output.get("duration", 0) == 0:
        output["duration"] = request.get("duration", 0)
    if not output.get("aspectRatio"):
        output["aspectRatio"] = request.get("aspectRatio", "")
    if not output.get("resolution"):
        output["resolution"] = request.get("resolution", "")
    if not output.get("quality"):
        output["quality"] = request.get("quality", "")
    output["generateAudio"] = output.get("generateAudio", False) or request.get("generateAudio", False)
    output["watermark"] = output.get("watermark", False) or request.get("watermark", False)
    return {
        "capability": request.get("capability", ""), "model": manifest_raw_model_id(request),
        "prompt": request.get("prompt", ""), "instructions": request.get("instructions", ""),
        "messages": messages, "inputs": manifest_media_values(inputs),
        "images": manifest_media_values(request.get("images")), "videos": manifest_media_values(request.get("videos")),
        "audios": manifest_media_values(request.get("audios")), "imageCount": request.get("imageCount", 0),
        "duration": request.get("duration", 0), "aspectRatio": request.get("aspectRatio", ""),
        "resolution": request.get("resolution", ""), "quality": request.get("quality", ""),
        "generateAudio": request.get("generateAudio", False), "watermark": request.get("watermark", False),
        "operation": request.get("operation", ""), "output": _request_as_manifest_value(output),
        "providerOptions": provider_options, "extra": request.get("extra") or {},
    }


def manifest_workflow_values(manifest, request):
    model_id = manifest_raw_model_id(request)
    if model_id == "":
        return None
    provider_id = (manifest.get("metadata", {}).get("id") or "").strip()
    for workflow in manifest.get("contributes", {}).get("workflows") or []:
        if provider_id != "" and workflow.get("providerId") != provider_id:
            continue
        if not workflow.get("capability"):
            continue
        if request.get("capability") and workflow["capability"] != request["capability"]:
            continue
        categories = manifest.get("metadata", {}).get("categories") or []
        if categories and workflow["capability"] not in categories:
            continue
        if workflow.get("id") != model_id:
            continue
        values = {}
        params = []
        for param in workflow.get("parameters") or []:
            param_values = list(param.get("values") or [])
            entry = {"name": param.get("name", ""), "type": param.get("type", ""), "required": param.get("required", False),
                     "description": param.get("description", ""), "values": param_values, "mapping": param.get("mapping", "")}
            if param.get("min") is not None:
                entry["min"] = param["min"]
            if param.get("max") is not None:
                entry["max"] = param["max"]
            params.append(entry)
            name = (param.get("name") or "").strip()
            if name:
                values[name] = param_values
            mapping = (param.get("mapping") or "").strip()
            if mapping:
                values[mapping] = param_values
        return {"id": workflow["id"], "label": workflow.get("label", ""), "providerId": workflow.get("providerId", ""),
                "capability": workflow["capability"], "parameters": params, "values": values,
                "defaults": _request_as_manifest_value(workflow.get("defaults") or {})}
    return None


def manifest_request_variables(bindings, request, workflow=None):
    values = {}
    env = {"request": manifest_request_values(request), "vars": values}
    if workflow is not None:
        env["workflow"] = workflow
    for binding in bindings or []:
        name = binding.get("name", "")
        if not _VARIABLE_NAME.match(name):
            raise ManifestError("provider variable requires a simple name")
        if name in values:
            raise ManifestError(f'duplicate provider variable "{name}"')
        try:
            value = evaluate_manifest_value(binding.get("value"), env)
        except ManifestError as e:
            raise ManifestError(f"provider variable {name}: {e}")
        values[name] = value
    return values


def validate_manifest_request(rules, request, variables=None, workflow=None):
    draft_task_id = (request.get("extra") or {}).get("draft_task_id")
    if not rules or (isinstance(draft_task_id, str) and draft_task_id.strip() != ""):
        return
    env = {"request": manifest_request_values(request)}
    if variables is not None:
        env["vars"] = variables
    if workflow is not None:
        env["workflow"] = workflow
    for rule in rules:
        try:
            value = evaluate_manifest_value(rule.get("assert"), env)
        except ManifestError as e:
            raise ManifestError(f"协议参数校验表达式错误：{e}")
        if not manifest_truthy(value):
            raise ManifestError((rule.get("message") or "").strip())


def normalize_manifest_value(value):
    if isinstance(value, dict):
        if not value:
            return value
        if all(str(i) in value for i in range(len(value))):
            return [normalize_manifest_value(value[str(i)]) for i in range(len(value))]
        return {k: normalize_manifest_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_manifest_value(v) for v in value]
    return value


def _is_relative_path(path):
    try:
        parsed = urlparse(path.strip())
    except ValueError:
        return False
    return (parsed.path != "" and parsed.path.startswith("/") and not parsed.path.startswith("//")
            and parsed.hostname is None and parsed.username is None and parsed.scheme == "")


def _set_map_path(target, path, value):
    parts = path.strip(".").split(".")
    current = target
    for part in parts[:-1]:
        nxt = current.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            current[part] = nxt
        current = nxt
    if parts:
        current[parts[-1]] = value


def _apply_manifest_transform(value, transform, request):
    transform = transform.strip().lower()
    if transform in ("bool", "boolean"):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            s = value.strip().lower()
            return s in ("true", "1", "yes")
        if isinstance(value, (int, float)):
            return value != 0
        return False
    if transform in ("int", "integer"):
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                return 0
        return 0
    if transform == "omit_zero":
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
            return None
        if isinstance(value, str) and value.strip() in ("0", ""):
            return None
    clean_model = manifest_raw_model_id(request).lower()
    for prefix, keep in (("omit_unless_model_contains:", True), ("omit_if_model_contains:", False),
                         ("omit_unless_model_equals:", True), ("omit_if_model_equals:", False)):
        if transform.startswith(prefix):
            needle = transform[len(prefix):].strip().lower()
            if "equals" in prefix:
                match = clean_model == needle
            else:
                match = needle in clean_model
            if keep and (needle == "" or not match):
                return None
            if not keep and needle != "" and match:
                return None
    if not isinstance(value, str):
        return value
    text = value
    if transform == "omit_empty" and text.strip() == "":
        return None
    if transform == "omit_auto" and (text.strip() == "" or text.strip().lower() in ("auto", "default")):
        return None
    if transform == "trim":
        return text.strip()
    if transform in ("lower", "lowercase"):
        return text.lower()
    if transform in ("upper", "uppercase"):
        return text.upper()
    if transform == "resolution_p":
        return text.strip() + "p" if re.match(r"^\d+$", text.strip()) else text
    if transform in ("video-resolution", "video_resolution", "videoresolution"):
        normalized = text.strip().lower()
        if normalized == "":
            return ""
        return normalized + "p" if normalized.isdigit() else normalized
    return value


def _manifest_expression_value(expression, request, task_id):
    expression = expression.strip()
    source = expression
    transforms = []
    separator = expression.find("|")
    if separator >= 0:
        source = expression[:separator].strip()
        transforms = expression[separator + 1:].split("|")
    if source == "taskId":
        value = task_id
    elif source.startswith("request."):
        value = manifest_path_value(manifest_request_values(request), source[len("request."):])
    else:
        value = source
    for transform in transforms:
        value = _apply_manifest_transform(value, transform, request)
        if value is None:
            break
    return value


def _eval_string_map(values, env):
    if not values:
        return None
    result = {}
    for key, template in values.items():
        text = manifest_string(evaluate_manifest_value(template, env)).strip()
        if text != "":
            result[key] = text
    return result


def _eval_query(values, env):
    if not values:
        return None
    result = {}
    for key, template in values.items():
        value = evaluate_manifest_value(template, env)
        for item in manifest_array(value):
            text = manifest_string(item).strip()
            if text != "":
                result.setdefault(key, []).append(text)
    return result


def _inline_media_mime(kind, format_hint):
    hint = (format_hint or "").strip().lower()
    if hint in ("image/png", "image/jpeg", "image/webp", "image/gif", "audio/mpeg", "audio/wav", "audio/ogg", "video/mp4", "video/webm"):
        return hint
    mapping = {"image/jpg": "image/jpeg", "audio/mp3": "audio/mpeg", "png": "image/png", "jpeg": "image/jpeg",
               "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif", "mp3": "audio/mpeg", "mpeg": "audio/mpeg",
               "wav": "audio/wav", "mp4": "video/mp4", "webm": "video/webm"}
    if hint in mapping:
        return mapping[hint]
    k = (kind or "").strip().lower()
    if k == "audio":
        return "audio/mpeg"
    if k == "video":
        return "video/mp4"
    return "image/png"


def _normalize_inline_data_url(value, kind, format_hint):
    value = (value or "").strip()
    if value == "" or value.startswith("data:"):
        return value
    return "data:" + _inline_media_mime(kind, format_hint) + ";base64," + value


def media_references_from_manifest_value(value, kind, ephemeral):
    result = []
    for item in manifest_array(value):
        if isinstance(item, str):
            trimmed = item.strip()
            if trimmed == "":
                continue
            reference = {"kind": kind, "ephemeral": ephemeral}
            if trimmed.startswith("data:"):
                reference["dataUrl"] = trimmed
            else:
                reference["url"] = trimmed
            result.append(reference)
        elif isinstance(item, dict):
            typed = item
            if kind == "video" and isinstance(typed.get("video"), dict):
                typed = typed["video"]
            reference = {
                "id": manifest_string(typed.get("id")), "url": manifest_string(typed.get("url")),
                "dataUrl": manifest_string(typed.get("dataUrl")), "kind": default_value(manifest_string(typed.get("kind")), kind),
                "role": manifest_string(typed.get("role")), "mimeType": manifest_string(typed.get("mimeType")),
                "name": manifest_string(typed.get("name")), "order": manifest_int(typed.get("order")),
                "weight": manifest_float(typed.get("weight")), "ephemeral": ephemeral or manifest_truthy(typed.get("ephemeral")),
            }
            if isinstance(typed.get("metadata"), dict):
                reference["metadata"] = typed["metadata"]
            if reference["url"] == "":
                reference["url"] = first_string(typed, "file_url", "fileUrl", "image_url", "imageUrl", "video_url", "videoUrl", "audio_url", "audioUrl", "uri")
            if reference["dataUrl"] == "":
                reference["dataUrl"] = first_string(typed, "data_url", "b64_json")
                if kind == "video" and reference["dataUrl"] == "":
                    reference["dataUrl"] = first_string(typed, "bytesBase64Encoded")
            reference["dataUrl"] = _normalize_inline_data_url(reference["dataUrl"], reference["kind"], first_string(typed, "output_format", "mime_type", "mimeType"))
            if reference["url"] != "" or reference["dataUrl"] != "":
                result.append(reference)
    return result


def _eval_files(parts, env):
    result = []
    for part in parts or []:
        source = evaluate_manifest_value(part.get("source"), env)
        filename = evaluate_manifest_value(part.get("filename"), env)
        mime_type = evaluate_manifest_value(part.get("mimeType"), env)
        for index, value in enumerate(manifest_array(source)):
            for reference in media_references_from_manifest_value(value, "file", False):
                name = manifest_string(filename).strip() or reference.get("name", "")
                if name == "":
                    name = f"{part.get('name', '')}-{index + 1}"
                content_type = manifest_string(mime_type).strip() or reference.get("mimeType", "")
                result.append({"name": part.get("name", ""), "filename": name, "mimeType": content_type, "reference": reference})
    return result


def build_manifest_operation(operation, auth, request, task_id, variables=None, workflow=None):
    request_values = manifest_request_values(request)
    env = {"request": request_values, "taskId": task_id}
    if variables is not None:
        env["vars"] = variables
    if workflow is not None:
        env["workflow"] = workflow
    body = None
    if operation.get("body") is not None:
        body = normalize_manifest_value(evaluate_manifest_value(operation["body"], env))
    elif operation.get("fields"):
        legacy_body = {}
        for key, expression in operation["fields"].items():
            value = _manifest_expression_value(expression, request, task_id)
            if value is None:
                continue
            _set_map_path(legacy_body, key, value)
        body = normalize_manifest_value(legacy_body)
    path_value = operation.get("pathTemplate") if operation.get("pathTemplate") is not None else operation.get("path", "")
    evaluated_path = evaluate_manifest_value(path_value, env)
    path = manifest_string(evaluated_path).replace("{{taskId}}", quote(task_id, safe=""))
    path = path.replace("{{model}}", quote(manifest_raw_model_id(request), safe=""))
    path = interpolate_manifest_string(path, env)
    if not _is_relative_path(path):
        raise ManifestError(f'evaluated request path must be relative: "{path}"')
    headers = _eval_string_map(operation.get("headers"), env)
    query = _eval_query(operation.get("query"), env)
    files = _eval_files(operation.get("files"), env)
    content_type_value = operation.get("contentTypeTemplate") if operation.get("contentTypeTemplate") is not None else operation.get("contentType", "")
    content_type = default_value(manifest_string(evaluate_manifest_value(content_type_value, env)), "application/json")
    spec = {"method": (operation.get("method") or "").upper(), "path": path,
            "defaultPathPrefix": operation.get("defaultPathPrefix", ""), "originPath": operation.get("originPath", False),
            "contentType": content_type, "headers": headers, "query": query, "body": body, "files": files, "auth": auth}
    return spec


def _media_path_values(payload, path):
    value = manifest_path_value(payload, path)
    if isinstance(value, str) and value.strip() != "":
        trimmed = value.strip()
        matches = _MD_IMAGE.findall(trimmed)
        if matches:
            res = [m for m in matches if m]
            if res:
                return res
        matches = _HTML_VIDEO.findall(trimmed)
        if matches:
            res = [m for m in matches if m]
            if res:
                return res
        return [trimmed]
    if not isinstance(value, list):
        return []
    values = []
    for item in value:
        if isinstance(item, str) and item.strip() != "":
            values.append(item.strip())
        elif isinstance(item, dict):
            url = first_string(item, "url", "file_url", "fileUrl", "video_url", "videoUrl", "image_url", "imageUrl")
            if url != "":
                values.append(url)
    return values


def _manifest_code_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return ""
    if isinstance(value, float):
        from .expression import _fmt_float
        return _fmt_float(value)
    if isinstance(value, int):
        return str(value)
    return ""


def _value_in_success_codes(value, success_codes):
    if not success_codes:
        return False
    text = _manifest_code_text(value)
    if text == "":
        return False
    return any(_manifest_code_text(code) == text for code in success_codes)


def manifest_error(payload, paths, success_codes):
    for path in paths or []:
        value = manifest_path_value(payload, path)
        if _value_in_success_codes(value, success_codes):
            continue
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip().lower() in ("", "0", "ok", "success", "succeeded", "true"):
                continue
            return True
        if isinstance(value, bool):
            return True
        if isinstance(value, (int, float)):
            if value == 0:
                continue
            return True
        return True
    return False


def _manifest_text_path_values(value, parts):
    if not parts:
        if isinstance(value, str) and value.strip() != "":
            return [value]
        return []
    if parts[0] == "*":
        values = []
        for item in manifest_array(value):
            values += _manifest_text_path_values(item, parts[1:])
        return values
    return _manifest_text_path_values(manifest_path_value(value, parts[0]), parts[1:])


def manifest_first_path_value(payload, *paths):
    for path in paths:
        if "*" in path:
            text = "".join(_manifest_text_path_values(payload, path.split(".")))
            if text.strip() != "":
                return text.strip()
            continue
        value = manifest_path_value(payload, path)
        if isinstance(value, str) and value.strip() != "":
            return value.strip()
    return ""


def _response_string(template, env):
    if template is None:
        return ""
    try:
        value = evaluate_manifest_value(template, env)
    except ManifestError:
        return ""
    parts = [manifest_string(item).strip() for item in manifest_array(value)]
    return "".join(p for p in parts if p != "")


def _response_media(template, env, kind, ephemeral):
    if template is None:
        return []
    try:
        value = evaluate_manifest_value(template, env)
    except ManifestError:
        return []
    return media_references_from_manifest_value(value, kind, ephemeral)


def parse_manifest_response(manifest, payload, c):
    response = manifest.get("response") or {}
    env = {"response": payload, "taskId": c.get("taskId", ""), "request": manifest_request_values(c.get("request") or {})}
    tid = _response_string(response.get("taskId"), env) or manifest_first_path_value(payload, *(response.get("taskIdPaths") or [])) or c.get("taskId", "")
    status_text = _response_string(response.get("status"), env) or manifest_first_path_value(payload, *(response.get("statusPaths") or []))
    status = normalize_status(status_text) or "pending"
    message = _response_string(response.get("message"), env) or manifest_first_path_value(payload, *(response.get("messagePaths") or []))
    if manifest_error(payload, response.get("errorPaths"), response.get("successCodes")):
        status = "failed"
    text = _response_string(response.get("text"), env) or manifest_first_path_value(payload, *(response.get("textPaths") or []))
    reasoning = _response_string(response.get("reasoning"), env) or manifest_first_path_value(payload, *(response.get("reasoningPaths") or []))
    ephemeral = response.get("resultEphemeral", False)
    images = _response_media(response.get("images"), env, "image", ephemeral)
    videos = _response_media(response.get("videos"), env, "video", ephemeral)
    audios = _response_media(response.get("audios"), env, "audio", ephemeral)
    if manifest.get("metadata", {}).get("id") == "newapi-channel-1" and not videos:
        for item in manifest_array(payload.get("data")):
            if isinstance(item, dict):
                value = first_string(item, "url", "video_url", "videoUrl")
                if value != "":
                    videos.append({"url": value, "kind": "video", "ephemeral": ephemeral})
    usage = None
    if response.get("usage") is not None:
        try:
            usage = manifest_object(evaluate_manifest_value(response["usage"], env))
        except ManifestError:
            usage = None
    paths = (response.get("resultUrlPaths") or []) + (response.get("resultPaths") or [])
    result_kind = response.get("resultKind", "")
    for path in paths:
        for value in _media_path_values(payload, path):
            item = {"url": value, "kind": result_kind, "ephemeral": ephemeral}
            if result_kind == "image":
                images.append(item)
            elif result_kind == "audio":
                audios.append(item)
            else:
                videos.append(item)
    attach_last_frame_metadata(videos, payload)
    if status == "pending" and (text != "" or images or videos or audios):
        status = "succeeded"
    result = {"text": text, "reasoning": reasoning, "images": images, "videos": videos, "audios": audios, "usage": usage}
    if text == "" and reasoning == "" and not images and not videos and not audios:
        result = None
    return {"taskId": tid, "status": status, "result": result, "message": message}


def _operation_summary(operation):
    if not operation:
        return ""
    path = (operation.get("path") or "").replace("{{model}}", "{model}").replace("{{taskId}}", "{task_id}")
    return (operation.get("method") or "").upper() + " " + path


def load_provider_adapter(manifest_json, index=0):
    contributes = manifest_json.get("contributes") or {}
    providers = contributes.get("providers") or []
    provider = providers[index]
    metadata = {
        "id": provider.get("id", ""), "version": manifest_json.get("version", ""),
        "name": provider.get("label", ""), "vendor": manifest_json.get("author", ""),
        "categories": provider.get("capabilities") or [], "scopes": provider.get("scopes") or [],
        "create": _operation_summary(provider.get("create")), "poll": _operation_summary(provider.get("poll")),
        "contentType": (provider.get("create") or {}).get("contentType", ""),
        "baseUrl": (provider.get("baseUrl") or "").strip(), "enabled": True, "installable": True,
        "legacyAliases": provider.get("legacyAliases") or [],
    }
    manifest = {
        "metadata": metadata, "contributes": contributes, "runtime": manifest_json.get("runtime") or {},
        "create": provider.get("create") or {}, "poll": provider.get("poll"), "cancel": provider.get("cancel"),
        "resultOperation": provider.get("result"), "response": provider.get("response") or {},
        "auth": provider.get("auth") or {}, "validations": provider.get("validations") or [],
        "variables": provider.get("variables") or [],
    }

    def build_create(request):
        request = apply_manifest_task_options(metadata["id"], request)
        if not providers:
            raise ManifestError(f"plugin {metadata['id']} does not provide a provider")
        workflow = manifest_workflow_values(manifest, request)
        variables = manifest_request_variables(manifest["variables"], request, workflow)
        validate_manifest_request(manifest["validations"], request, variables, workflow)
        spec = build_manifest_operation(manifest["create"], manifest["auth"], request, "", variables, workflow)
        body = spec.get("body")
        if isinstance(body, dict):
            if request.get("capability") == "video" or metadata["id"] in ("volcengine-ark-seedance", "volcengine-ark-video", "volcengine-ark-agent-plan-video", "seedance-videos-compatible"):
                apply_seedance_body_fields(body, request)
            elif request.get("capability") == "image":
                apply_image_sequential_body_fields(body, request)
        return spec

    def build_operation(operation, request, task_id):
        workflow = manifest_workflow_values(manifest, request)
        variables = manifest_request_variables(manifest["variables"], request, workflow)
        return build_manifest_operation(operation, manifest["auth"], request, task_id, variables, workflow)

    def build_poll(c):
        if manifest["poll"] is None:
            raise ManifestError(f"protocol {metadata['id']} has no poll operation")
        request = dict(c.get("request") or {})
        request["model"] = c.get("model", "")
        return build_operation(manifest["poll"], request, c.get("taskId", ""))

    def parse_create(body):
        payload = decode_object(body)
        return parse_manifest_response(manifest, payload, {})

    def parse_poll(c, body):
        payload = decode_object(body)
        return parse_manifest_response(manifest, payload, c)

    return {"info": metadata, "create": build_create, "parseCreate": parse_create,
            "poll": build_poll, "parsePoll": parse_poll, "manifest": manifest}