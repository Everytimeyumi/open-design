"""自定义渠道模型目录：地址派生 + 请求校验 + 上游响应解析/归一化/序列化。

覆盖文本接口地址派生、目录请求校验、上游响应解析与归一化、
视频能力叠加与请求 URL 列表。
"""
import json
from urllib.parse import urljoin

from ..kernel.errors import AppError
from . import channel_url, outbound, providerpreset
from .catalog_video_capability import normalize_catalog_video_capability
from .failure.classify import classify_http
from .modelconfig import CHANNEL_ID, CREDENTIAL_REF

_MAX_RESPONSE_BYTES = 64 << 20
_MAX_REDIRECTS = 5

_ABSENT = object()

_TEXT_PATHS = {"chat-completion": "/chat/completions", "openai-response": "/responses",
               "claude-api": "/messages"}
_TEXT_ALIASES = {"anthropic-messages": "claude-api", "claude-messages": "claude-api"}


def _err(status, reason, msg):
    return AppError(status, msg, reason=reason)


def normalize_catalog_api_format(api_format):
    normalized = (api_format or "").strip().lower() or "openai"
    if normalized not in ("openai", "gemini"):
        raise _err(400, "invalid_argument", "接口协议不支持拉取模型")
    return normalized


def catalog_base_url(base_url):
    return channel_url.normalize_base(base_url)


def channel_catalog_url(base_url, api_format):
    if api_format == "gemini":
        if channel_url.is_raw_base(base_url):
            return channel_url.gemini_url(base_url, "/models")
        if not base_url.lower().endswith("/v1beta"):
            base_url += "/v1beta"
        return base_url + "/models"
    return channel_url.api_url(base_url, "/models")


def _host_text_interface(api_format, interface_type):
    requested = (interface_type or "").strip()
    if requested == "":
        return "claude-api" if (api_format or "").strip() == "claude" else "chat-completion"
    canonical = _TEXT_ALIASES.get(requested, requested)
    return canonical if canonical in _TEXT_PATHS else ""


def text_request_url(base_url, interface_type):
    path = _TEXT_PATHS.get(interface_type, "")
    if path == "" or channel_url.clean_base(base_url) == "":
        return ""
    return channel_url.api_url(base_url, path)


def text_request_url_for(base_url, api_format, interface_type):
    resolved = _host_text_interface(api_format, interface_type)
    if resolved == "":
        return ""
    return text_request_url(base_url, resolved)


def channel_request_urls(base_url, api_format, protocols):
    text = {}
    normalized_base = catalog_base_url(base_url)
    if normalized_base == "":
        return {"catalog": "", "text": text}
    for protocol in protocols:
        if (protocol or "").strip() == "" and (api_format or "").strip().lower() == "gemini":
            continue
        url = text_request_url_for(normalized_base, api_format, protocol)
        if url != "":
            text[protocol] = url
    catalog = ""
    try:
        catalog = channel_catalog_url(normalized_base, normalize_catalog_api_format(api_format))
    except AppError:
        catalog = ""
    return {"catalog": catalog, "text": text}


def validate_catalog_request(base_url, api_key, api_format):
    base_url = catalog_base_url(base_url)
    api_key = (api_key or "").strip()
    if base_url == "":
        raise _err(400, "invalid_argument", "请填写 Base URL")
    if api_key == "":
        raise _err(400, "invalid_argument", "请填写 API Key")
    return base_url, api_key, normalize_catalog_api_format(api_format)


def _first_non_empty_trim(*values):
    for value in values:
        text = value.strip() if isinstance(value, str) else ""
        if text != "":
            return text
    return ""


def _normalize_model_type(value):
    normalized = (value or "").strip().lower() if isinstance(value, str) else ""
    return normalized if normalized in ("text", "image", "video", "audio") else ""


def _normalize_endpoint_types(values):
    if not isinstance(values, list):
        return []
    result, seen = [], set()
    for value in values:
        item = value.strip() if isinstance(value, str) else ""
        if item == "" or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _normalize_options(options):
    if not isinstance(options, list):
        return []
    result, seen = [], set()
    for option in options:
        if not isinstance(option, dict):
            continue
        value = (option.get("value") or "").strip() if isinstance(option.get("value"), str) else ""
        if value == "" or value in seen:
            continue
        seen.add(value)
        label = (option.get("label") or "").strip() if isinstance(option.get("label"), str) else ""
        result.append({"value": value, "label": label})
    return result


def _opt_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _version_ptr(item, raw_key, version_key):
    version = item.get(version_key)
    version = version.strip() if isinstance(version, str) else ""
    if version != "" or raw_key in item:
        return version
    return None


def parse_channel_model_catalog(data, api_format):
    api_format = normalize_catalog_api_format(api_format)
    try:
        payload = json.loads(data)
    except (ValueError, TypeError) as e:
        raise _err(502, "catalog_response_invalid",
                   "模型目录响应格式不兼容，需要 OpenAI data 数组或 Gemini models 数组") from e
    if not isinstance(payload, dict):
        raise _err(502, "catalog_response_invalid",
                   "模型目录响应格式不兼容，需要 OpenAI data 数组或 Gemini models 数组")
    error = payload.get("error")
    if isinstance(error, dict) and (error.get("message") or "").strip() != "":
        raise _err(502, "catalog_upstream_rejected", "模型服务返回失败，请检查渠道配置")
    code = payload.get("code")
    if isinstance(code, int) and not isinstance(code, bool) and code != 0:
        raise _err(502, "catalog_upstream_rejected", "模型服务返回失败，请检查渠道配置")
    items = payload.get("models") if api_format == "gemini" else payload.get("data")
    if items is None:
        raise _err(502, "catalog_response_invalid",
                   "模型目录响应格式不兼容，需要 OpenAI data 数组或 Gemini models 数组")
    seen, catalog = set(), []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = _first_non_empty_trim(item.get("id"), item.get("name")).removeprefix("models/")
        if name == "" or name in seen:
            continue
        seen.add(name)
        params = item.get("default_parameters") or {}
        options = item.get("options") or {}
        supports = item.get("supports_images")
        catalog.append({
            "id": name,
            "displayName": (item.get("display_name") or "").strip() if isinstance(item.get("display_name"), str) else "",
            "modelType": _normalize_model_type(item.get("model_type")),
            "supportedEndpointTypes": _normalize_endpoint_types(item.get("supported_endpoint_types")),
            "defaultParameters": {
                "aspectRatio": (params.get("aspect_ratio") or "").strip() if isinstance(params.get("aspect_ratio"), str) else "",
                "durationSeconds": (params.get("duration_seconds") or "").strip() if isinstance(params.get("duration_seconds"), str) else "",
                "resolution": (params.get("resolution") or "").strip() if isinstance(params.get("resolution"), str) else "",
            },
            "options": {
                "aspectRatio": _normalize_options(options.get("aspect_ratio")),
                "durationSeconds": _normalize_options(options.get("duration_seconds")),
                "resolution": _normalize_options(options.get("resolution")),
            },
            "supportsImages": supports if isinstance(supports, bool) else None,
            "minImages": _opt_int(item.get("min_images")),
            "maxImages": _opt_int(item.get("max_images")),
            "imageCapabilities": item.get("image_capabilities", _ABSENT),
            "imageCapabilitiesVersion": _version_ptr(item, "image_capabilities", "image_capabilities_version"),
            "videoCapabilities": item.get("video_capabilities", _ABSENT),
            "videoCapabilitiesVersion": _version_ptr(item, "video_capabilities", "video_capabilities_version"),
            "videoPricing": item.get("video_pricing", _ABSENT),
            "mediaCapabilities": item.get("media_capabilities", _ABSENT),
            "mediaCapabilitiesVersion": _version_ptr(item, "media_capabilities", "media_capabilities_version"),
        })
    catalog.sort(key=lambda entry: entry["id"])
    return catalog


def overlay_catalog_video_capabilities(items):
    for item in items:
        raw = item["videoCapabilities"]
        normalized, ok = normalize_catalog_video_capability(None if raw is _ABSENT else raw)
        version = item["videoCapabilitiesVersion"]
        if ok and version is not None and version.strip() != "":
            item["videoCapabilities"] = normalized
            item["videoCapabilitiesVersion"] = version.strip()
        else:
            item["videoCapabilities"] = _ABSENT
            item["videoCapabilitiesVersion"] = None
    return items


def _marshal_options(options):
    out = []
    for option in options:
        entry = {"value": option["value"]}
        if option["label"]:
            entry["label"] = option["label"]
        out.append(entry)
    return out


def marshal_catalog_item(item):
    out = {"id": item["id"]}
    if item["displayName"]:
        out["displayName"] = item["displayName"]
    if item["modelType"]:
        out["modelType"] = item["modelType"]
    if item["supportedEndpointTypes"]:
        out["supportedEndpointTypes"] = item["supportedEndpointTypes"]
    out["defaultParameters"] = {key: value for key, value in item["defaultParameters"].items() if value}
    out["options"] = {key: _marshal_options(value) for key, value in item["options"].items() if value}
    if item["supportsImages"] is not None:
        out["supportsImages"] = item["supportsImages"]
    if item["minImages"] is not None:
        out["minImages"] = item["minImages"]
    if item["maxImages"] is not None:
        out["maxImages"] = item["maxImages"]
    for raw_key, version_key in (("imageCapabilities", "imageCapabilitiesVersion"),
                                 ("videoCapabilities", "videoCapabilitiesVersion")):
        if item[raw_key] is not _ABSENT:
            out[raw_key] = item[raw_key]
        if item[version_key] is not None:
            out[version_key] = item[version_key]
    if item["videoPricing"] is not _ABSENT:
        out["videoPricing"] = item["videoPricing"]
    if item["mediaCapabilities"] is not _ABSENT:
        out["mediaCapabilities"] = item["mediaCapabilities"]
    if item["mediaCapabilitiesVersion"] is not None:
        out["mediaCapabilitiesVersion"] = item["mediaCapabilitiesVersion"]
    return out


def load_channel_model_catalog(data, api_format):
    items = parse_channel_model_catalog(data, api_format)
    items = overlay_catalog_video_capabilities(items)
    return [marshal_catalog_item(item) for item in items]


def lookup_opendesign_credential(read_local_config):
    """官方算力通道已下线：托管凭据不再可解析。

    保留这个入口是为了给仍带着托管配置的历史数据一个明确原因，
    而不是内部错误；新配置一律走用户自己的渠道。
    """
    return "", "", _err(503, "managed_channel_retired", "官方算力通道已下线，请改用你自己的模型渠道")


def resolve_channel_models_request(input_dict, read_local_config):
    if input_dict is None:
        return
    credential_ref = (input_dict.get("credentialRef") or "").strip()
    channel_id = (input_dict.get("channelId") or "").strip()
    explicit_managed = credential_ref == CREDENTIAL_REF or channel_id == CHANNEL_ID
    if not explicit_managed:
        return
    api_key, base_url, err = lookup_opendesign_credential(read_local_config)
    if err is not None:
        raise err
    input_dict["apiKey"] = api_key
    input_dict["baseUrl"] = base_url
    input_dict["credentialRef"] = CREDENTIAL_REF


_CATALOG_BINDING_ISSUES = (
    ("bind your alibaba cloud account",
     ("catalog_alibaba_cloud_unbound", "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。")),
    ("email verification",
     ("catalog_email_unverified", "该魔搭账号尚未验证邮箱，验证后才能使用模型。")),
)


def catalog_binding_issue(body):
    """识别魔搭绑定/邮箱未验证类错误；必须早于 401/403 通用鉴权失败判断。"""
    text = (body or "").lower()
    for keyword, issue in _CATALOG_BINDING_ISSUES:
        if keyword in text:
            return issue
    return None


def _http_catalog_error(status, data):
    body = data.decode("utf-8", "replace") if isinstance(data, bytes) else (data or "")
    issue = catalog_binding_issue(body)
    if issue is not None:
        return _err(502, issue[0], issue[1])
    if status in (401, 403):
        return _err(502, "catalog_auth_failed", "模型服务鉴权失败，请检查 API Key 或服务商访问权限")
    if status == 404:
        return _err(502, "catalog_unsupported", "模型服务未提供此模型目录接口，请核对地址或手动添加模型")
    if status in (405, 501):
        return _err(502, "catalog_unsupported", "模型服务不支持读取模型目录，请手动添加模型")
    if status == 429:
        return _err(502, "catalog_rate_limited", "模型服务请求过于频繁或额度不足")
    return _err(502, "catalog_upstream_failed", classify_http(status, body).user_message())


async def fetch_channel_model_catalog_bytes(base_url, api_format, api_key, headers):
    import httpx

    target = channel_catalog_url(base_url, api_format)
    try:
        outbound.validate_outbound_url(target)
    except AppError as e:
        raise _err(400, "catalog_address_invalid", e.message) from e
    auth = {"x-goog-api-key": api_key} if api_format == "gemini" else {"Authorization": "Bearer " + api_key}
    request_headers = outbound.apply_outbound_headers(auth, headers)
    if not (request_headers.get("User-Agent") or "").strip():
        request_headers["User-Agent"] = outbound.DEFAULT_OUTBOUND_USER_AGENT
    url = target
    try:
        async with httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                response = await client.get(url, headers=request_headers)
                location = response.headers.get("location")
                if response.status_code in (301, 302, 303, 307, 308) and location:
                    next_url = urljoin(url, location)
                    try:
                        outbound.validate_outbound_url(next_url)
                    except AppError as e:
                        raise _err(400, "catalog_address_invalid", e.message) from e
                    url = next_url
                    continue
                break
            else:
                raise _err(502, "catalog_network_failed", "连接模型服务失败，请检查渠道地址和网络")
            data = response.content
            if len(data) > _MAX_RESPONSE_BYTES:
                raise _err(502, "catalog_network_failed", "连接模型服务失败，请检查渠道地址和网络")
            if response.status_code < 200 or response.status_code >= 300:
                raise _http_catalog_error(response.status_code, data)
            return data
    except httpx.TimeoutException as e:
        raise _err(504, "catalog_timeout", "读取模型目录超时，请检查渠道地址和网络后重试") from e
    except AppError:
        raise
    except httpx.HTTPError as e:
        raise _err(502, "catalog_network_failed", "连接模型服务失败，请检查渠道地址和网络") from e
