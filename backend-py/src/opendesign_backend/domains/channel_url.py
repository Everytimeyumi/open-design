"""渠道 Base URL 与接口路径拼接的唯一实现。

生成任务、模型目录与内置助手都从这里取请求地址，同一渠道在两处不能拼出不同版本前缀。
"""
from urllib.parse import urlparse

API_PREFIXES = ["/api/plan/v3", "/api/v3", "/api/v1", "/v1beta", "/v1", "/v2", "/v3", "/v4"]

_TOKEN_PLAN_HOST = "token-plan.cn-beijing.maas.aliyuncs.com"
_TOKEN_PLAN_HOST_SUFFIX = ".maas.aliyuncs.com"


def is_token_plan_base(value):
    """判断渠道 Base URL 是否指向阿里云百炼 Token Plan / 工作区 MaaS 网关（忽略大小写）。"""
    try:
        host = (urlparse(clean_base(value)).hostname or "").lower()
    except ValueError:
        return False
    return host == _TOKEN_PLAN_HOST or host.endswith(_TOKEN_PLAN_HOST_SUFFIX)


def token_plan_native_base(value):
    """把 Token Plan 渠道地址还原为原生媒体接口所在的站点根地址。

    用户常把 OpenAI 兼容地址 .../compatible-mode/v1 填进渠道，原生 DashScope 路径
    /api/v1/services/... 挂在站点根下；直接拼接会得到 .../compatible-mode/api/v1/...
    这样的无效路径。非 Token Plan 地址（含本地 mock 与第三方中转）按原样清理返回。
    """
    clean = clean_base(value)
    if not is_token_plan_base(clean):
        return clean
    parsed = urlparse(clean)
    return f"{parsed.scheme}://{parsed.netloc}"


def is_raw_base(value):
    """末尾单个 `#` 表示按原样使用基础路径，不自动补默认版本前缀。"""
    trimmed = (value or "").strip()
    return trimmed.endswith("#") and "#" not in trimmed[:-1]


def clean_base(value):
    trimmed = (value or "").strip()
    if is_raw_base(trimmed):
        trimmed = trimmed[:-1]
    if "?" in trimmed or "#" in trimmed:
        return trimmed
    return trimmed.rstrip("/")


def normalize_base(value):
    clean = clean_base(value)
    if clean == "":
        return ""
    return clean + "#" if is_raw_base(value) else clean


def base_prefix(value):
    lower = clean_base(value).lower()
    for prefix in API_PREFIXES:
        if lower == prefix or lower.endswith(prefix):
            return prefix
    return ""


def _request_api_path_prefix(value):
    lower = value.lower()
    for prefix in API_PREFIXES:
        if lower == prefix or lower.startswith(prefix + "/") or lower.startswith(prefix + "?") or lower.startswith(prefix + "#"):
            return prefix
    return ""


def _unversioned_endpoint_candidates(rest):
    candidates = []

    def add(path):
        if path in ("", "/"):
            return
        candidates.append(path)
        slash = path[1:].find("/")
        if slash > 0:
            candidates.append(path[:1 + slash])

    add(rest)
    if rest.startswith("/query/"):
        add(rest[len("/query"):])
    return candidates


def _matched_request_path_overlap(base, full_request_path):
    path_only = full_request_path
    for index, char in enumerate(path_only):
        if char in "?#":
            path_only = path_only[:index]
            break
    path_only = path_only.rstrip("/")
    if path_only in ("", "/"):
        return 0
    lower_base = base.lower()
    lower_path = path_only.lower()
    if lower_base.endswith(lower_path):
        return len(path_only)
    prefix = _request_api_path_prefix(lower_path)
    if prefix != "" and len(lower_path) > len(prefix) + 1:
        rest = lower_path[len(prefix):]
        for endpoint in _unversioned_endpoint_candidates(rest):
            if lower_base.endswith(prefix + endpoint):
                return len(prefix) + len(endpoint)
            for version_prefix in API_PREFIXES:
                if lower_base.endswith(version_prefix + endpoint):
                    return len(version_prefix) + len(endpoint)
            if lower_base.endswith(endpoint):
                return len(endpoint)
    return 0


def join(base_url, path, default_prefix):
    raw = is_raw_base(base_url)
    base = clean_base(base_url)
    request_path = (path or "").strip()
    if request_path == "":
        return base
    if not request_path.startswith("/"):
        request_path = "/" + request_path

    request_prefix = _request_api_path_prefix(request_path)
    if raw:
        unversioned = request_path[len(request_prefix):] if request_prefix else request_path
        if unversioned == "":
            return base
        if unversioned.startswith("/"):
            overlap = _matched_request_path_overlap(base, unversioned)
            if overlap > 0:
                return base[:len(base) - overlap] + unversioned
        return base + unversioned

    base_pre = base_prefix(base)
    if request_prefix != "":
        if base_pre == request_prefix:
            return base + request_path[len(request_prefix):]
        trimmed_base = base[:-len(base_pre)] if base_pre and base.endswith(base_pre) else base
        overlap = _matched_request_path_overlap(trimmed_base, request_path)
        if overlap > 0:
            return trimmed_base[:len(trimmed_base) - overlap] + request_path
        return trimmed_base + request_path
    if base_pre != "":
        overlap = _matched_request_path_overlap(base, request_path)
        if overlap > 0:
            return base[:len(base) - overlap] + request_path
        return base + request_path
    prefixed_path = default_prefix + request_path
    overlap = _matched_request_path_overlap(base, prefixed_path)
    if overlap > 0:
        return base[:len(base) - overlap] + prefixed_path
    overlap = _matched_request_path_overlap(base, request_path)
    if overlap > 0:
        return base[:len(base) - overlap] + request_path
    return base + prefixed_path


def api_url(base_url, path):
    return join(base_url, path, "/v1")


def gemini_url(base_url, path):
    return join(base_url, path, "/v1beta")
