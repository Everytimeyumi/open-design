"""outbound 出站安全边界：自定义渠道 URL 授权、出站头规范化与路径/方法守卫。

自定义渠道 URL SSRF 校验（DNS+IP 黑名单）+ 出站头规范化/解码 + 路径/方法/格式守卫。
"""
import base64
import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit, urlunsplit, parse_qsl, unquote

from ..kernel.errors import AppError

MAX_OUTBOUND_HEADER_COUNT = 32
MAX_OUTBOUND_HEADER_BYTES = 16 << 10
DEFAULT_OUTBOUND_USER_AGENT = "OpenDesign/1.0"
CUSTOM_RELAY_HEADERS_HEADER = "X-Canvas-Upstream-Headers"

_BLOCKED_CUSTOM_RELAY_PREFIXES = [
    ipaddress.ip_network("0.0.0.0/8"), ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"), ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.18.0.0/15"), ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"), ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("100::/64"), ipaddress.ip_network("2001:db8::/32"),
]
_CGNAT = ipaddress.ip_network("100.64.0.0/10")

_GEMINI_RELAY_PATH = re.compile(r"(?:^|/)models/[^/:]+:(generateContent|streamGenerateContent|predictLongRunning)$")
_VIDEO_TASK_PATH = re.compile(r"(?:^|/)video/generations/[^/]+$")
_XAI_VIDEO_TASK_PATH = re.compile(r"(?:^|/)videos/[^/]+$")
_VIDEO_CONTENT_PATH = re.compile(r"(?:^|/)videos/[^/]+/content$")
_ARK_VIDEO_TASK_PATH = re.compile(r"(?:^|/)contents/generations/tasks/[^/]+$")
_GEMINI_OPERATION_PATH = re.compile(r"(?:^|/)(?:models/[^/]+/)?operations/[^/]+$")
_NOVITA_TASK_RESULT_PATH = re.compile(r"(?:^|/)async/task-result$")
_MINIMAX_TASK_PATH = re.compile(r"(?:^|/)v2/query/video_generation/[^/]+$")


def _bad(msg):
    return AppError(400, msg, reason="invalid_argument")


def _forbid(msg):
    return AppError(403, msg, reason="forbidden")


def normalize_outbound_host(host):
    return (host or "").strip().lower().rstrip(".")


def allow_private_upstreams():
    return os.environ.get("CANVAS_ALLOW_PRIVATE_UPSTREAMS", "").strip().lower() not in ("0", "false", "no")


def allowed_private_upstream_host(host):
    host = normalize_outbound_host(host)
    if not host:
        return False
    for configured in os.environ.get("CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS", "").split(","):
        if normalize_outbound_host(configured) == host:
            return True
    return False


def _blocked_link_local_or_special(ip):
    return (ip.is_link_local or ip.is_multicast or ip.is_unspecified
            or ip in ipaddress.ip_network("169.254.0.0/16") or ip in ipaddress.ip_network("fe80::/10"))


# 这里不用 ipaddress 的 is_private：它还把 192.0.2/24、198.51.100/24、100.64/10 等算作私有，
# 直接拿来用会把本该放行的地址拦成「内网」，故显式列出 RFC1918 与 IPv6 ULA 四段。
_PRIVATE_NETS = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
                    ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7"))


def _plain_ip(ip):
    """v4-mapped 地址先降回 v4，再做私网/CGNAT 判定，否则 ::ffff:127.0.0.1 一类会被当外网。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_private_net(ip):
    return any(ip in net for net in _PRIVATE_NETS if net.version == ip.version)


def local_upstream_ip(ip):
    """判定上游 IP 是否允许走明文 HTTP：本机/私网/CGNAT 可以，链路本地与组播一律不行。"""
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    ip = _plain_ip(ip)
    return ip.is_loopback or _is_private_net(ip) or ip in _CGNAT


def host_allows_local_http(host):
    """判定主机是否允许指向本机的明文 HTTP 上游。

    私有上游开关关掉就一律要求 HTTPS，主机白名单**救不回来**；
    解析失败或没有地址同样回 false 而不是抛。
    """
    if not allow_private_upstreams():
        return False
    try:
        addresses = _resolve_outbound_host(host)
    except AppError:
        return False
    return bool(addresses) and all(local_upstream_ip(ip) for ip in addresses)


def _blocked_outbound_ip(ip):
    ip = _plain_ip(ip)
    return _blocked_link_local_or_special(ip) or ip.is_loopback or _is_private_net(ip)


def _blocked_custom_relay_ip(ip):
    if _blocked_outbound_ip(ip):
        return True
    addr = ip
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        addr = ip.ipv4_mapped
    return any(addr in prefix for prefix in _BLOCKED_CUSTOM_RELAY_PREFIXES if addr.version == prefix.version)


def _resolve_custom_relay_host(host):
    host = normalize_outbound_host(host)
    allow_private = allow_private_upstreams() or allowed_private_upstream_host(host)
    if not host:
        raise _bad("外部服务域名无效")
    if not allow_private and (host == "localhost" or host.endswith(".localhost")):
        raise _bad("不允许访问本机或内网地址")
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    except socket.gaierror:
        if allow_private and (host == "localhost" or host.endswith(".localhost")):
            addresses = [ipaddress.ip_address("127.0.0.1")]
        else:
            raise _bad("外部服务域名解析失败")
    if not addresses:
        if allow_private and (host == "localhost" or host.endswith(".localhost")):
            addresses = [ipaddress.ip_address("127.0.0.1")]
        else:
            raise _bad("外部服务域名没有可用地址")
    for ip in addresses:
        if _blocked_link_local_or_special(ip):
            raise _bad("不允许访问链路本地、未指定或组播地址")
        if not allow_private and _blocked_outbound_ip(ip):
            raise _bad("不允许访问本机、内网或链路本地地址")
    if not allow_private:
        for ip in addresses:
            if _blocked_custom_relay_ip(ip):
                raise _bad("不允许访问保留地址或特殊用途地址")
    return addresses


def validate_custom_relay_url(raw_url):
    raw = (raw_url or "").strip()
    if len(raw) > 4096:
        raise _bad("自定义渠道地址过长")
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise _bad("自定义渠道地址无效")
    if not parsed.hostname or not parsed.scheme or not parsed.netloc:
        raise _bad("自定义渠道地址无效")
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise _bad("自定义渠道地址只支持 http/https")
    if scheme == "http" and not (allow_private_upstreams() or allowed_private_upstream_host(parsed.hostname)):
        raise _bad("自定义渠道 HTTP 仅允许访问已配置的可信上游主机")
    if parsed.username is not None or parsed.password is not None:
        raise _bad("自定义渠道地址不允许包含认证信息")
    if parsed.fragment:
        raise _bad("自定义渠道地址不允许包含片段")
    _resolve_custom_relay_host(parsed.hostname)
    return parsed


def _resolve_outbound_host(host):
    host = normalize_outbound_host(host)
    allow_private = allow_private_upstreams() or allowed_private_upstream_host(host)
    if not host:
        raise _bad("外部服务域名无效")
    if not allow_private and (host == "localhost" or host.endswith(".localhost")):
        raise _bad("不允许访问本机或内网地址")
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    except socket.gaierror:
        if allow_private and (host == "localhost" or host.endswith(".localhost")):
            addresses = [ipaddress.ip_address("127.0.0.1")]
        else:
            raise _bad("外部服务域名解析失败")
    if not addresses:
        if allow_private and (host == "localhost" or host.endswith(".localhost")):
            addresses = [ipaddress.ip_address("127.0.0.1")]
        else:
            raise _bad("外部服务域名没有可用地址")
    for ip in addresses:
        if _blocked_link_local_or_special(ip):
            raise _bad("不允许访问链路本地、未指定或组播地址")
        if not allow_private and _blocked_outbound_ip(ip):
            raise _bad("不允许访问本机、内网或链路本地地址")
    return addresses


def validate_outbound_url(raw_url):
    raw = (raw_url or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise _bad("外部服务地址无效")
    if not parsed.hostname:
        raise _bad("外部服务地址无效")
    if parsed.scheme not in ("https", "http"):
        raise _bad("外部服务地址只支持 http/https")
    if parsed.username is not None or parsed.password is not None:
        raise _bad("外部服务地址不允许包含认证信息")
    _resolve_outbound_host(parsed.hostname)
    return parsed


def apply_outbound_headers(headers, normalized):
    merged = dict(headers or {})
    for item in normalized:
        merged[item["name"]] = item["value"]
    return merged


def _valid_header_name(name):
    return bool(name) and all(c.isalnum() or c in "!#$%&'*+-.^_`|~" for c in name)


def _valid_header_value(value):
    return all(c == "\t" or (ord(c) >= 32 and ord(c) != 127) for c in value)


def _canonical_header_key(name):
    return "-".join(part.capitalize() for part in name.split("-"))


def _blocked_outbound_header(lower_name):
    if lower_name in ("authorization", "proxy-authorization", "cookie", "set-cookie", "host",
                      "content-length", "content-type", "accept", "connection", "proxy-connection",
                      "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "forwarded", "x-goog-api-key"):
        return True
    return lower_name.startswith("x-canvas-") or lower_name.startswith("x-forwarded-")


def normalize_outbound_headers(headers):
    if len(headers) > MAX_OUTBOUND_HEADER_COUNT:
        raise _bad(f"自定义请求头最多支持 {MAX_OUTBOUND_HEADER_COUNT} 项")
    seen = set()
    normalized = []
    total = 0
    for item in headers:
        name = (item.get("name") or "").strip()
        value = (item.get("value") or "").strip()
        if name == "" and value == "":
            continue
        if name == "" or not _valid_header_name(name):
            raise _bad("自定义请求头名称无效，请使用标准 HTTP Header 名称")
        name = _canonical_header_key(name)
        lower = name.lower()
        if _blocked_outbound_header(lower):
            raise _bad("请求头 " + name + " 由系统管理，不允许自定义")
        if lower in seen:
            raise _bad("自定义请求头不能重复：" + name)
        if not _valid_header_value(value):
            raise _bad("请求头 " + name + " 的值包含非法控制字符")
        if len(name) > 128 or len(value) > 4096:
            raise _bad("单个自定义请求头名称或值过长")
        total += len(name) + len(value)
        if total > MAX_OUTBOUND_HEADER_BYTES:
            raise _bad("自定义请求头总大小不能超过 16KB")
        seen.add(lower)
        normalized.append({"name": name, "value": value})
    return normalized


def decode_relay_outbound_headers(encoded):
    import json
    if (encoded or "").strip() == "":
        return []
    if len(encoded) > (MAX_OUTBOUND_HEADER_BYTES * 2) + 1024:
        raise _bad("自定义请求头配置过大")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        raise _bad("自定义请求头编码无效")
    try:
        headers = json.loads(data)
    except (ValueError, TypeError):
        raise _bad("自定义请求头格式无效")
    if not isinstance(headers, list):
        raise _bad("自定义请求头格式无效")
    return normalize_outbound_headers(headers)


def _normalized_custom_relay_path(value):
    import posixpath
    if len(value) > 2048:
        raise _forbid("自定义渠道请求路径过长")
    try:
        decoded = unquote(value)
    except (ValueError, UnicodeDecodeError):
        raise _forbid("自定义渠道请求路径无效")
    if "\\" in decoded or "\x00" in decoded:
        raise _forbid("自定义渠道请求路径无效")
    cleaned = posixpath.normpath("/" + decoded.lstrip("/"))
    if cleaned != decoded and cleaned != "/" + decoded.lstrip("/"):
        raise _forbid("自定义渠道请求路径无效")
    return cleaned


def authorize_custom_relay(method, target, api_format, content_type):
    request_path = _normalized_custom_relay_path(target.path or "/")
    try:
        query_pairs = parse_qsl(target.query, keep_blank_values=True)
    except ValueError:
        raise _forbid("自定义渠道查询参数无效")
    query = {}
    for k, v in query_pairs:
        query.setdefault(k, []).append(v)
    for key in query:
        if key.strip().lower() in ("key", "api_key", "access_token", "token"):
            raise _forbid("自定义渠道地址不允许在查询参数中携带密钥")
    api_format = (api_format or "").strip().lower()
    if api_format not in ("openai", "gemini", "claude"):
        raise _forbid("自定义渠道调用格式无效")
    if method == "GET":
        if api_format == "openai" and request_path == "/agnesapi":
            if len(query) == 2 and len(query.get("video_id", [])) == 1 and len(query.get("model_name", [])) == 1 \
                    and query["video_id"][0].strip() and query["model_name"][0].strip():
                return
            raise _forbid("Agnes 视频查询必须提供 video_id 和 model_name")
        if _NOVITA_TASK_RESULT_PATH.search(request_path):
            if len(query) == 1 and len(query.get("task_id", [])) == 1 and query["task_id"][0].strip():
                return
            raise _forbid("自定义渠道不允许访问该上游接口")
        allowed = request_path == "/models" or request_path.endswith("/models")
        if api_format == "openai":
            allowed = allowed or any(p.search(request_path) for p in
                                     (_VIDEO_TASK_PATH, _XAI_VIDEO_TASK_PATH, _VIDEO_CONTENT_PATH, _ARK_VIDEO_TASK_PATH, _MINIMAX_TASK_PATH))
        elif api_format == "gemini":
            allowed = allowed or bool(_GEMINI_OPERATION_PATH.search(request_path))
        if len(query) != 0 or not allowed:
            raise _forbid("自定义渠道不允许访问该上游接口")
        return
    if method != "POST":
        raise _forbid("自定义渠道不允许使用该请求方法")
    media_type = (content_type or "").split(";")[0].strip().lower()
    if not media_type:
        raise _forbid("自定义渠道生成请求类型无效")
    if api_format == "openai":
        multipart_allowed = media_type == "multipart/form-data" and (request_path.endswith("/images/edits") or request_path.endswith("/videos"))
        json_allowed = media_type == "application/json" and any(request_path.endswith(s) for s in
            ("/responses", "/chat/completions", "/images/generations", "/images/edits", "/audio/speech",
             "/video/generations", "/videos/generations", "/videos", "/contents/generations/tasks", "/video/create", "/v2/video_generation"))
        if len(query) != 0 or (not multipart_allowed and not json_allowed):
            raise _forbid("自定义渠道不允许访问该上游接口")
        return
    if api_format == "claude":
        if media_type != "application/json" or not request_path.endswith("/messages"):
            raise _forbid("Claude 自定义渠道只允许 application/json 的 /messages 请求")
        return
    if media_type != "application/json":
        raise _forbid("Gemini 自定义渠道生成请求必须使用 application/json")
    if not _GEMINI_RELAY_PATH.search(request_path):
        raise _forbid("自定义渠道不允许访问该上游接口")
    if len(query) == 0:
        return
    if len(query) == 1 and len(query.get("alt", [])) == 1 and query["alt"][0] == "sse" and request_path.endswith(":streamGenerateContent"):
        return
    raise _forbid("自定义渠道不允许使用该查询参数")