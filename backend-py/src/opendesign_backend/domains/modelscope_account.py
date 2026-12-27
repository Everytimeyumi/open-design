"""ModelScope 账号直连：校验用户访问令牌并读取账号信息。

只被 /api/ai/modelscope/verify 调用：服务端固定访问 ModelScope OpenAPI 的 users/me，
不接受用户提供的 URL；错误消息绝不拼接令牌明文。
"""
import json

from ..kernel.errors import AppError
from . import outbound

USERS_ME_URL = "https://modelscope.cn/openapi/v1/users/me"
MAX_TOKEN_LEN = 4096
MAX_RESPONSE_BYTES = 64 * 1024
_MAX_USERNAME_LEN = 128
_MAX_AVATAR_URL_LEN = 2048

_BINDING_ISSUES = (
    ("bind your alibaba cloud account",
     ("modelscope_alibaba_cloud_unbound", "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。")),
    ("email verification",
     ("modelscope_email_unverified", "该魔搭账号尚未验证邮箱，验证后才能使用模型。")),
)


def _err(status, reason, msg):
    return AppError(status, msg, reason=reason)


def binding_issue_from_body(body):
    """从上游错误响应正文识别绑定类问题；必须早于 401/403 通用鉴权失败判断。"""
    text = (body or "").lower()
    for keyword, issue in _BINDING_ISSUES:
        if keyword in text:
            return issue
    return None


def normalize_token(raw):
    """规整并校验令牌：非空字符串、长度受限、不允许空白或控制字符。"""
    if not isinstance(raw, str):
        raise _err(400, "invalid_argument", "访问令牌格式错误")
    token = raw.strip()
    if not token or len(token) > MAX_TOKEN_LEN:
        raise _err(400, "invalid_argument", "访问令牌格式错误")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in token):
        raise _err(400, "invalid_argument", "访问令牌格式错误")
    return token


async def verify_modelscope_token(token, *, url=None, timeout=15):
    """向 ModelScope users/me 校验令牌，返回 {username, avatarUrl}。

    失败统一抛 AppError：reason 区分令牌无效 / 绑定或邮箱未验证 / 网络失败，
    前端据此驱动连接卡状态与绑定指引。
    """
    import httpx

    target = url or USERS_ME_URL
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": outbound.DEFAULT_OUTBOUND_USER_AGENT,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            response = await client.get(target, headers=headers)
    except httpx.TimeoutException as e:
        raise _err(504, "modelscope_timeout", "网络不通，请重试") from e
    except httpx.HTTPError as e:
        raise _err(502, "modelscope_network_failed", "网络不通，请重试") from e

    content = response.content or b""
    if len(content) > MAX_RESPONSE_BYTES:
        raise _err(502, "modelscope_upstream_failed", "魔搭账号服务暂不可用，请稍后重试")
    if response.status_code < 200 or response.status_code >= 300:
        issue = binding_issue_from_body(content.decode("utf-8", "replace"))
        if issue is not None:
            raise _err(502, issue[0], issue[1])
        if response.status_code == 401:
            raise _err(502, "modelscope_token_invalid", "令牌无效或已被重置，请重新复制")
        if response.status_code == 403:
            raise _err(502, "modelscope_forbidden", "该令牌无权访问魔搭 OpenAPI，请检查令牌权限")
        raise _err(502, "modelscope_upstream_failed", "魔搭账号服务暂不可用，请稍后重试")

    try:
        payload = json.loads(content)
    except (ValueError, TypeError) as e:
        raise _err(502, "modelscope_upstream_invalid", "魔搭返回的账号信息不完整") from e
    data = payload.get("data") if isinstance(payload, dict) else None
    username = data.get("username") if isinstance(data, dict) else None
    if not isinstance(username, str) or not username.strip():
        raise _err(502, "modelscope_upstream_invalid", "魔搭返回的账号信息不完整")
    avatar = data.get("avatar_url")
    avatar_url = ""
    if isinstance(avatar, str) and avatar.startswith("https://") and len(avatar) <= _MAX_AVATAR_URL_LEN:
        avatar_url = avatar
    return {"username": username.strip()[:_MAX_USERNAME_LEN], "avatarUrl": avatar_url}
