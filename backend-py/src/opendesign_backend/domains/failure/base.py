"""失败分类基础：脱敏、模式表与 Failure 结论对象。"""
import html as html_lib
import json
import re
from datetime import datetime



REQUEST_NOT_SENT = "请求尚未提交"


CONTENT_MODERATION_CODE = "sensitive_words_detected"


_HTML_BODY = re.compile(r"^\s*(?:<!doctype|<html|<head|<body)", re.I | re.S)


_HTTP_STATUS = re.compile(r"(?:HTTP\s+|status(?:\s+code)?\s*[:：]?\s*)(\d{3})\b", re.I)


_WRAPPED_HTTP_STATUS = re.compile(r"Request failed with status code\s+(\d{3})", re.I)


_URL = re.compile(r"(?:https?://|data:[a-z0-9.+-]+/[^;]+;base64,)[^\s\"'<>]+", re.I)


_HTTP_VERB_QUOTE = re.compile(r"\b(?:get|post|put|head|delete|patch|options)\s+(?:\"\"|''|[\"'])(?:\s*:)?\s*", re.I)


_SECRET = re.compile(
    r"(?:\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|password)\b[\"']?\s*[=:：]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)|\bbearer\s+[^\s,;]+|\bsk-[A-Za-z0-9_-]+|\beyJ[A-Za-z0-9_.-]{20,})", re.I)


_CREDENTIAL_HEADER = re.compile(r"\b(?:authorization|proxy-authorization|cookie|set-cookie)[\"']?\s*[=:：][^\r\n]*", re.I | re.M)


_PROMPT_ECHO = re.compile(r"(?:\b(?:prompt|input|query)|提示词|输入内容)[\"']?\s*[=:：].*", re.I | re.S)


_SIGNED_QUERY = re.compile(r"(?:[?&](?:signature|x-amz-signature|x-oss-signature|token|key)=)[^\s&]+", re.I)


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{5,127}$")


_PROVIDER_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]*$")


_UNSAFE_ID = re.compile(r"secret|token|password|apikey|api-key|bearer|sk-", re.I)


_GATEWAY_REQUEST_ID_SUFFIX = re.compile(
    r"\s*\((?:request\s*id|请求编号|請求編號)\s*[:：]\s*([A-Za-z0-9._:-]{6,127})\)\s*$", re.I)


_EMBEDDED_REQUEST_ID = re.compile(r"(?:\brequest\s*id|请求编号|請求編號)\s*[:：]\s*([A-Za-z0-9._:-]{6,127})\b", re.I)


_LOCAL_DATABASE_ERROR = re.compile(
    r"(?:^|:\s*)(?:table\s+[a-z0-9_]+\s+has no column named\s+[a-z0-9_]+|no such (?:column|table):\s*[a-z0-9_.]+|"
    r"(?:UNIQUE|NOT NULL|CHECK) constraint failed:\s*\S+|FOREIGN KEY constraint failed|"
    r"database (?:is locked|is malformed)|database disk image is malformed|"
    r"attempt to write a readonly database|disk I/O error)(?:\b|$)", re.I)


_DURATION_RANGE = re.compile(
    r"\bduration\s+(?:must\s+be|should\s+be|is\s+required\s+to\s+be)\s+"
    r"(?:between\s+([0-9]+(?:\.[0-9]+)?)\s*(?:seconds?|secs?|s)?\s+and\s+([0-9]+(?:\.[0-9]+)?)"
    r"|in\s+(?:the\s+)?range\s*\[?([0-9]+(?:\.[0-9]+)?)\s*[,–-]\s*([0-9]+(?:\.[0-9]+)?)\]?)\s*(?:seconds?|secs?|s)\b", re.I)


_WIDTH_RANGE = re.compile(r"\bwidth\s+(?:must\s+be|should\s+be)\s+between\s+(\d+)\s*(?:px|pixels?)?\s+and\s+(\d+)\s*(?:px|pixels?)", re.I)


_HEIGHT_RANGE = re.compile(r"\bheight\s+(?:must\s+be|should\s+be)\s+between\s+(\d+)\s*(?:px|pixels?)?\s+and\s+(\d+)\s*(?:px|pixels?)", re.I)


_ASPECT_RANGE = re.compile(r"\baspect(?:\s*ratio)?\s+(?:must\s+be|should\s+be)\s+between\s+(\d+(?:\.\d+)?)\s+and\s+(\d+(?:\.\d+)?)", re.I)


_PIXEL_RANGE = re.compile(r"(?:pixel(?:s)?(?:\s+count)?|total\s+pixels)\s+(?:must\s+be|should\s+be)\s+between\s+(\d+)\s+and\s+(\d+)", re.I)


_REQUEST_TOO_LARGE = re.compile(r"(?:request\s+(?:body|entity|payload)|payload)\s+(?:is\s+)?too\s+large|(?:request|payload).{0,24}(?:exceeds?|larger than)", re.I)


_SINGLE_FILE_TOO_LARGE = re.compile(r"(?:file|image|video|audio)\s+too\s+large|(?:file|image|video|audio).{0,24}(?:exceeds?|larger than)\s+\d+", re.I)


_INFRASTRUCTURE_TEXT = re.compile(
    r"(?:接口请求失败|Request failed with status code|status(?:[_\s]+code)?\s*[:=]|Bad Gateway|Service Unavailable|"
    r"Gateway Timeout|upstream_error|素材转换失败:|无可用渠道|暂无可用渠道)", re.I)


_PERSISTED_REFERENCE_ITEM_PREFIX = re.compile(r"^参考(?:图片|图|视频|音频|素材) \d+：")


_NETWORK_TEXT = re.compile(
    r"\b(?:dial tcp|connection refused|connection reset|forcibly closed by the remote host|"
    r"software caused connection abort|connection was aborted by the software in your host machine|"
    r"wsaeconnreset|wsaeconnaborted|no such host|i/o timeout|network error|failed to fetch|fetch failed|"
    r"socket hang up|econnrefused|econnreset|etimedout|连接模型服务失败)\b", re.I)


_MALFORMED_TEXT = re.compile(r"(?:接口返回非 JSON|没有返回有效 JSON|invalid character|unexpected end of json|<!doctype|<html)", re.I)


_DIAGNOSTIC_LOCAL_PATH = re.compile(
    r"(?:\b[a-z]:[\\/]|\\\\|/+(?:Users|home|private|tmp|var|Volumes|mnt|media|run|root|opt|srv|etc|data|app|"
    r"workspace|usr|proc|sys|dev|lib|bin|sbin)/)[^\r\n:\"'<>]+", re.I)


_DIAGNOSTIC_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")


_MODERATION_CODE = re.compile(
    r"^(input|output)(text|image|video|audio)(?:sensitivecontentdetected|riskdetection)"
    r"(?:\.(policyviolation|privacyinformation|deepfake))?$")


_MODERATION_SUBJECT = re.compile(r"\b(input|output|reference)\s+(text|image|video|audio)\b")


_MODERATION_MESSAGE = re.compile(
    r"may contain sensitive information|includes sensitive content|content (?:safety|policy)|safety policy|"
    r"copyright restrictions|may contain real person|counterfeit documents or credentials")


_AUDIO_DURATION_ERROR = re.compile(
    r"^reference audio (\d+) is (\d+(?:\.\d+)?) seconds; use audio between (\d+(?:\.\d+)?) and (\d+(?:\.\d+)?) seconds", re.I)


_AUDIO_TOTAL_ERROR = re.compile(
    r"^reference audio is (\d+(?:\.\d+)?) seconds in total; this model accepts at most (\d+(?:\.\d+)?) seconds of reference audio", re.I)


_AUDIO_TOTAL_PERSISTED = re.compile(r"^参考音频总时长为 (\d+(?:\.\d+)?) 秒[。，](?:该|当前)模型最多支持 (\d+(?:\.\d+)?) 秒")


_AUDIO_NUMBER_ERROR = re.compile(r"^reference audio (\d+)(?::| requires| exceeds)", re.I)


_AUDIO_ISSUE_PERSISTED = re.compile(r"^(第 \d+ 段参考音频|参考音频)(无法下载|的格式或时长无法读取|文件过大|不符合模型要求)。")


_REFERENCE_DEBUG_IDS = re.compile(r"。排查编号：([^。]+)。?$")


_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002a6df\U0002a700-\U0002ebef\U00030000-\U000323af]")


_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


_ARK_POLICY_REJECTED = re.compile(
    r"^(?:input|output)(?:text|image|video|audio|media)(?:sensitivecontentdetected|riskdetection|copyrightrestricted|sensitivecontent)")


def _first_non_empty(*values):
    for value in values:
        if (value or "").strip():
            return value.strip()
    return ""


def _truncate_runes(value, limit):
    if limit <= 0 or not value:
        return ""
    if len(value) <= limit:
        return value
    return value[:limit]


def _normalize_code(value):
    return (value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _sanitize_debug_id(value):
    value = (value or "").strip()
    if not value or len(value) > 80:
        return ""
    if not _SAFE_ID.match(value) or _UNSAFE_ID.search(value):
        return ""
    return value


def _sanitize_provider_code(value):
    value = (value or "").strip()
    if not value:
        return ""
    if not _PROVIDER_CODE.match(value) or len(value) > 80:
        return ""
    normalized = _normalize_code(value)
    if normalized in PROVIDER_CODE_CATEGORIES or normalized in CATEGORY_COPIES:
        return value
    if _UNSAFE_ID.search(value):
        return ""
    return value


def _sanitize_provider_text(value):
    value = html_lib.unescape((value or "").strip())
    if not value:
        return ""
    if _HTML_BODY.match(value):
        return ""
    value = _URL.sub("", value)
    value = _HTTP_VERB_QUOTE.sub("", value)
    value = _SIGNED_QUERY.sub("", value)
    value = _CREDENTIAL_HEADER.sub("[已隐藏]", value)
    value = _SECRET.sub("", value)
    value = _PROMPT_ECHO.sub("[已隐藏]", value)
    value = _DIAGNOSTIC_LOCAL_PATH.sub("[路径已隐藏]", value)
    value = " ".join(value.split())
    if value.startswith("{") or value.startswith("<"):
        return ""
    return _truncate_runes(value, 240)


def _diagnostic_token(value):
    value = value or ""
    if not _DIAGNOSTIC_TOKEN.match(value) or _UNSAFE_ID.search(value) \
            or _DIAGNOSTIC_LOCAL_PATH.search(value) or "://" in value:
        return ""
    return value


def _diagnostic_summary(message):
    if (message or "").strip().startswith("["):
        return ""
    return _sanitize_provider_text(message)


def _is_local_disk_full_message(message):
    text = (message or "").lower()
    local = ("write local resource" in text or "生成内容写入资源存储失败" in text
             or "database or disk is full" in text or "本地磁盘空间不足" in text)
    full = ("no space left on device" in text or "not enough space on the disk" in text
            or "disk full" in text or "database or disk is full" in text or "本地磁盘空间不足" in text)
    return local and full


CATEGORY_COPIES = {
    "local_disk_full": ("本地磁盘空间不足，无法保存数据", "请清理 OpenDesign 数据目录所在磁盘；已有生成结果请优先取回原任务，不要重复生成"),
    "local_credential": ("本地算力凭据读取失败", "请检查工作区数据目录并重新连接算力账号；不要删除工作区密钥"),
    "auth": ("模型服务鉴权失败", "请检查 API Key 后重试"),
    "permission": ("当前渠道没有使用该模型的权限", "请更换模型或检查渠道权限"),
    "quota_user": ("当前账号可用额度不足", "请检查账号余额，补充额度或调整令牌、套餐额度后重试"),
    "quota_upstream": ("模型供应商拒绝了计费或额度相关请求", "请到供应商核对账单与额度后，再决定是否重试"),
    "quota_unknown": ("模型服务拒绝了计费或额度相关请求", "请到当前渠道或模型供应商核对账单与额度后，再决定是否重试"),
    "quota_limit": ("模型调用已达到设置的用量上限", "请检查当前渠道的用量或预算限制，调整后再试"),
    "moderation_input": ("提示词或参考素材未通过内容安全审核", "请调整提示词或参考素材后重新生成"),
    "moderation_reference": ("参考素材未通过内容安全审核", "请检查并更换参考素材后重新生成"),
    "moderation_output": ("生成结果未通过内容安全审核", "请调整提示词或参考素材后重新生成"),
    "invalid_params": ("模型不接受当前参数", "请检查模型、尺寸、时长、格式或数量后重试"),
    "local_storage": ("本地数据库无法读写", "请重启应用；若仍失败，请保留排查信息并联系支持，不要重复生成"),
    "context_too_long": ("输入内容超出模型长度限制", "请缩短提示词或减少参考内容后重试"),
    "input_inaccessible": ("参考素材无法读取", "请检查素材后重试"),
    "input_too_large": ("参考素材过大", "请压缩或更换参考素材后重试"),
    "model_missing": ("当前模型或接口不可用", "请检查模型名称和渠道配置"),
    "throttled": ("请求过于频繁", "请稍后再试"),
    "concurrency": ("同时进行的生成过多", "请等待已有任务完成后再试"),
    "provider_unavailable": ("模型服务暂时不可用", "请稍后重试"),
    "network": ("网络连接失败", "请检查网络并核对原任务状态后，再决定是否重新生成"),
    "request_not_sent": ("未能连接服务，本次请求尚未提交", "请检查网络或代理后重试"),
    "timeout": ("模型服务响应超时", "请稍后查询原任务，不要立即重新提交"),
    "submission_uncertain": ("提交结果尚未确认，上游任务可能仍在执行", "请先查询原任务状态，不要立即重新提交"),
    "async_failed": ("生成任务没有完成", "请查看详情后决定是否重试"),
    "cancelled": ("任务已取消", "可按原输入重新提交"),
    "partial_success": ("部分结果已生成，其余失败", "请查看已有结果后再决定是否补做"),
    "download_failed": ("生成结果下载失败", "请稍后重新加载，不要立即重新提交"),
    "delivery_failed": ("视频已生成，但暂时无法取回", "请联系支持恢复成片，恢复后点击「取回结果」；无需重新付费生成"),
    "results_missing": ("任务结束但没有可用结果", "请查看详情后再决定是否重试"),
    "malformed_response": ("模型服务返回了无法解析的内容", "请查看详情并核对原任务状态后，再决定是否重新生成"),
    "unknown": ("生成失败", "请查看详情后再决定是否重试"),
}

REFERENCE_PREPARATION_COPIES = {
    "image_reference_upload_failed": ("参考图片上传失败，本次尚未开始生成", "请稍后重试"),
    "reference_media_upload_failed": ("参考素材上传失败，本次尚未开始生成", "请检查对象存储配置和公开读取权限后重试"),
    "reference_preupload_failed": ("参考素材上传失败，本次尚未开始生成", "请检查网络或稍后重试"),
}

PROVIDER_CODE_CATEGORIES = {
    "contentmoderationfailed": "moderation_input",
    "invalidparameter.voilationcontent": "moderation_input",
    "invalidparameter.violationcontent": "moderation_input",
    "local_disk_full": "local_disk_full",
    "local_credential_failed": "local_credential",
    "local_storage_failed": "local_storage",
    "contentsecuritydetectionerror": "provider_unavailable",
    "accountoverdueerror": "quota_upstream",
    "operationdenied.serviceoverdue": "quota_upstream",
    "setlimitexceeded": "quota_limit",
    "inflightbatchsizeexceeded": "concurrency",
    "modelnotopen": "permission",
    "operationdenied.servicenotopen": "permission",
    "invalid_api_key": "auth",
    "invalid_authentication": "auth",
    "authentication_error": "auth",
    "unauthenticated": "auth",
    "unauthorized": "auth",
    "invalid_api_key_error": "auth",
    "permission_denied": "permission",
    "forbidden": "permission",
    "access_denied": "permission",
    "model_permission": "permission",
    "channel_excluded": "permission",
    "insufficient_quota": "quota_unknown",
    "insufficient_balance": "quota_unknown",
    "billing_not_active": "quota_unknown",
    "billing_hard_limit_reached": "quota_upstream",
    "arrearage": "quota_upstream",
    "allocationquota": "quota_unknown",
    "quota_exceeded": "quota_unknown",
    "account_deactivated": "quota_upstream",
    "sensitive_words_detected": "moderation_input",
    "content_filter": "moderation_input",
    "content_filter_error": "moderation_input",
    "content_policy_violation": "moderation_input",
    "content_policy": "moderation_input",
    "datainspectionfailed": "moderation_input",
    "prohibited_content": "moderation_input",
    "safety": "moderation_input",
    "blocked_reason_safety": "moderation_input",
    "invalid_request": "invalid_params",
    "invalid_video_parameters": "invalid_params",
    "invalid_reference_image": "invalid_params",
    "invalid_reference_audio": "invalid_params",
    "invalid_reference_video": "invalid_params",
    "invalid_reference_url": "input_inaccessible",
    "invalid_media_format": "invalid_params",
    "media_submission_rejected": "invalid_params",
    "video_reference_upload_invalid": "invalid_params",
    "video_reference_upload_mismatch": "invalid_params",
    "video_reference_upload_incomplete": "invalid_params",
    "video_reference_upload_expired": "invalid_params",
    "video_reference_upload_unavailable": "provider_unavailable",
    "invalid_request_error": "invalid_params",
    "invalid_parameter": "invalid_params",
    "invalidparameter": "invalid_params",
    "invalid_argument": "invalid_params",
    "requestparameteriswrong": "invalid_params",
    "model_capability_not_supported": "invalid_params",
    "invalid_model_selection": "invalid_params",
    "context_length_exceeded": "context_too_long",
    "context_length": "context_too_long",
    "max_tokens": "context_too_long",
    "string_above_max_length": "context_too_long",
    "contentlengthexceeded": "context_too_long",
    "url_error": "input_inaccessible",
    "invalid_image_url": "input_inaccessible",
    "invalid_image": "input_inaccessible",
    "download_error": "input_inaccessible",
    "file_too_large": "input_too_large",
    "payload_too_large": "input_too_large",
    "video_request_body_too_large": "input_too_large",
    "model_not_found": "model_missing",
    "model_not_exist": "model_missing",
    "invalid_model": "model_missing",
    "not_found": "model_missing",
    "model_catalog_mismatch": "model_missing",
    "model_temporarily_unavailable": "provider_unavailable",
    "model_route_unavailable": "provider_unavailable",
    "rate_limit_exceeded": "throttled",
    "rate_limit_error": "throttled",
    "throttling": "throttled",
    "too_many_requests": "throttled",
    "resource_exhausted": "throttled",
    "channel_concurrency_wait_timeout": "concurrency",
    "channel_concurrency_unavailable": "concurrency",
    "unavailable": "provider_unavailable",
    "overloaded": "provider_unavailable",
    "internal_error": "provider_unavailable",
    "server_error": "provider_unavailable",
    "provider_request_failed": "unknown",
    "upstream_timeout": "timeout",
    "deadline_exceeded": "timeout",
    "request_timeout": "timeout",
    "requesttimeout": "timeout",
    "request_cancelled": "cancelled",
    "task_failed": "async_failed",
    "provider_query_failed": "async_failed",
    "provider_submission_unknown": "submission_uncertain",
    "video_submission_unknown": "submission_uncertain",
    "video_delivery_failed": "delivery_failed",
    "image_result_unknown": "submission_uncertain",
    "image_submission_pending": "submission_uncertain",
    "image_result_expired": "submission_uncertain",
    "image_result_unavailable": "submission_uncertain",
    "idempotency_conflict": "submission_uncertain",
    "provider_reference_invalid": "input_inaccessible",
    "rate_limited": "throttled",
    "bad_gateway": "provider_unavailable",
    "internal": "provider_unavailable",
    "failed_precondition": "invalid_params",
    "violation_fee.grok.csam": "moderation_input",
    "count_token_failed": "unknown",
    "model_price_error": "unknown",
    "invalid_api_type": "unknown",
    "json_marshal_failed": "unknown",
    "do_request_failed": "submission_uncertain",
    "get_channel_failed": "provider_unavailable",
    "no_available_channel": "provider_unavailable",
    "gen_relay_info_failed": "unknown",
    "channel:no_available_key": "provider_unavailable",
    "channel:param_override_invalid": "unknown",
    "channel:header_override_invalid": "unknown",
    "channel:model_mapped_error": "unknown",
    "channel:aws_client_error": "provider_unavailable",
    "channel:invalid_key": "provider_unavailable",
    "channel:response_time_exceeded": "timeout",
    "read_request_body_failed": "unknown",
    "convert_request_failed": "unknown",
    "key_site_mismatch": "auth",
    "bad_request_body": "invalid_params",
    "context_media_limit_exceeded": "context_too_long",
    "media_request_capacity_exceeded": "concurrency",
    "read_response_body_failed": "submission_uncertain",
    "bad_response_status_code": "unknown",
    "bad_response": "malformed_response",
    "bad_response_body": "malformed_response",
    "empty_response": "results_missing",
    "aws_invoke_error": "unknown",
    "prompt_blocked": "moderation_input",
    "responses_encrypted_context_mismatch": "invalid_params",
    "query_data_error": "unknown",
    "update_data_error": "unknown",
    "insufficient_user_quota": "quota_user",
    "pre_consume_token_quota_failed": "unknown",
    "upstream_crowded": "throttled",
    "upstream_unavailable": "provider_unavailable",
    "image_reference_upload_failed": "provider_unavailable",
    "reference_media_upload_failed": "provider_unavailable",
    "reference_preupload_failed": "provider_unavailable",
    "reference_unavailable": "input_inaccessible",
    "upscale_unavailable": "provider_unavailable",
    "fal_billing_unavailable": "provider_unavailable",
    "invalid_upscale_source": "invalid_params",
    "invalid_upscale_parameters": "invalid_params",
    "invalid_upscale_model": "model_missing",
    "invalid_upscale_channel": "model_missing",
    "upstream_rejected": "unknown",
    "upstream_error": "unknown",
}

class Failure:
    def __init__(self, category="unknown", reason="", action="", uncertain=False,
                 from_code=False, server_message="", provider_code="", provider_message="",
                 request_id="", task_id="", structured=False, http_status=0, param=""):
        self.category = category
        self.reason = reason
        self.action = action
        self.uncertain = uncertain
        self.from_code = from_code
        self.server_message = server_message
        self.provider_code = provider_code
        self.provider_message = provider_message
        self.request_id = request_id
        self.task_id = task_id
        self.structured = structured
        self.http_status = http_status
        self.param = param
        self.retryable = False

    def is_moderation(self):
        return self.category in ("moderation_input", "moderation_reference", "moderation_output")

    def error_code(self):
        return self.category or "unknown"

    def _display_copy(self):
        if self.reason.strip():
            return self.reason.strip(), self.action.strip()
        return CATEGORY_COPIES.get(self.category, CATEGORY_COPIES["unknown"])

    def _debug_id_line(self):
        parts = []
        task_id = _sanitize_debug_id(self.task_id)
        if task_id:
            parts.append("任务 " + task_id)
        request_id = _sanitize_debug_id(self.request_id)
        if request_id:
            parts.append("请求 " + request_id)
        if not parts:
            return ""
        return "排查编号：" + " · ".join(parts)

    def user_message(self):
        message = "" if self.uncertain else self.server_message.strip()
        if message:
            ids = self._debug_id_line()
            if ids:
                return message.rstrip("。.;；") + "。" + ids + "。"
            return message
        reason, action = self._display_copy()
        message = _join_sentences(reason, action)
        ids = self._debug_id_line()
        if ids:
            message = _join_sentences(message, ids)
        return message

    def blocks_automatic_retry(self):
        if self.provider_code in REFERENCE_PREPARATION_COPIES:
            return True
        if self.uncertain:
            return True
        return self.category not in ("throttled", "concurrency", "provider_unavailable",
                                     "cancelled", "request_not_sent")

    def blocks_manual_retry(self):
        copy = REFERENCE_PREPARATION_COPIES.get(self.provider_code)
        if copy and not self.uncertain and self.category == "provider_unavailable" \
                and self.reason == copy[0] and self.action == copy[1]:
            return False
        return self.blocks_automatic_retry()


def _join_sentences(*parts):
    out = []
    for part in parts:
        part = (part or "").strip()
        if not part:
            continue
        out.append(part.rstrip("。.;；"))
    if not out:
        reason, action = CATEGORY_COPIES["unknown"]
        return reason + "。" + action + "。"
    if len(out) == 1:
        return out[0]
    return "。".join(out) + "。"


def _normalize_failure(failure):
    if not failure.category:
        failure.category = "unknown"
    if failure.is_moderation():
        failure.retryable = False
    if failure.category == "submission_uncertain":
        failure.uncertain = True
    if failure.category in ("throttled", "provider_unavailable", "network", "timeout",
                            "concurrency", "request_not_sent"):
        failure.retryable = not failure.uncertain
    else:
        failure.retryable = False
    message = "" if failure.uncertain else failure.server_message.strip()
    if message:
        failure.reason, failure.action = message, ""
        return failure
    failure.reason, failure.action = failure._display_copy()
    return failure


def _strip_gateway_request_id_suffix(raw):
    match = _GATEWAY_REQUEST_ID_SUFFIX.search(raw)
    if not match:
        return raw, ""
    return raw[:match.start()].strip(), _sanitize_debug_id(match.group(1))


def _persisted_reference_ids(text):
    match = _REFERENCE_DEBUG_IDS.search(text or "")
    if not match:
        return "", ""
    request_id, task_id = "", ""
    for part in match.group(1).split(" · "):
        if part.startswith("请求 "):
            request_id = _sanitize_debug_id(part[len("请求 "):])
        if part.startswith("任务 "):
            task_id = _sanitize_debug_id(part[len("任务 "):])
    return request_id, task_id


def _request_id_from_message(message):
    match = _EMBEDDED_REQUEST_ID.search(_sanitize_provider_text(message))
    if match:
        return _sanitize_debug_id(match.group(1))
    return ""


def _trim_float(value):
    if value == int(value):
        return str(int(value))
    return format(value, "g").strip()


def _allowlisted_string(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return "" if value == 0 else str(value)
    if isinstance(value, float):
        return "" if value == 0 else _trim_float(value)
    return ""


def _map_value(value):
    return value if isinstance(value, dict) else None


def _merge_extracted(primary, fallback):
    return {key: _first_non_empty(primary.get(key, ""), fallback.get(key, ""))
            for key in ("code", "type", "status", "message", "param", "request_id", "task_id")}


def _looks_like_user_facing_chinese(value):
    return bool(_HAN.search(value or ""))


def _valid_rfc3339(value):
    if not value or not _RFC3339.match(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False
