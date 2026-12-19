"""内置 UI 会话凭据与助手入口身份门。

短期限、限定用户的独立凭据，由后端签发给可信 UI；CSRF 层（loopback/同源）只防跨站，
不能替代身份层。会话只存内存：进程重启即失效，前端会重新签发。
"""
import hmac
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from ...runtime import credentials

TTL_S = 30 * 60
REASON_NO_CREDENTIAL = "缺少内置 UI 会话凭据或已登记客户端凭据"
REASON_UNKNOWN_CLIENT = "未登记或凭据无效的 Agent 客户端"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_DESKTOP_ORIGINS = {"opendesign://app"}


class UiSessionStore:
    """内存 UI 会话表：24 字节 hex token、30 分钟 TTL、签发时清理过期项。"""

    def __init__(self, ttl_s: float = TTL_S, now=time.monotonic):
        self._ttl = ttl_s
        self._now = now
        self._sessions: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, user_id: str) -> dict:
        token = secrets.token_hex(24)
        now = self._now()
        expires = now + self._ttl
        with self._lock:
            for old, (_, exp) in list(self._sessions.items()):
                if now >= exp:
                    del self._sessions[old]
            self._sessions[token] = (user_id, expires)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=self._ttl)
        return {"token": token, "expiresAt": expires_at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"}

    def verify(self, token: str, user_id: str) -> bool:
        token = (token or "").strip()
        if not token:
            return False
        with self._lock:
            item = self._sessions.get(token)
        if item is None or self._now() >= item[1]:
            return False
        return hmac.compare_digest(item[0].encode(), user_id.encode())


def _is_loopback_host(host: str) -> bool:
    name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if host.startswith("["):
        name = host.split("]")[0].lstrip("[")
    return name.strip("[]").lower() in _LOOPBACK_HOSTS


def is_loopback_request(host_header: str, remote_addr: str, origin: str,
                        desktop_authenticated: bool = False) -> bool:
    """是否本机同源请求：主机名、来源地址、Origin 三者都须指向本机。"""
    if not _is_loopback_host(host_header or ""):
        return False
    if not _is_loopback_host(remote_addr or ""):
        return False
    origin = (origin or "").strip()
    if desktop_authenticated and origin in _DESKTOP_ORIGINS:
        return True
    if origin == "":
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.netloc.lower() == (host_header or "").lower():
        return True
    allowed = os.environ.get("OPENDESIGN_ALLOWED_ORIGINS", "").strip()
    for item in allowed.split(","):
        if item.strip() and item.strip().rstrip("/").lower() == origin.rstrip("/").lower():
            return True
    return False


def resolve_capability(headers, user_id: str, data_dir: str, clients, ui: UiSessionStore):
    """解析助手入口能力：登记客户端优先，其次内置 UI 会话；其他一律未认证。

    返回 (read_only, identity, authed, reason)。客户端分支内先认宿主身份，
    宿主令牌通过即直接放行，再回落到客户端登记表。
    """
    client_id = (headers.get("x-opendesign-client") or "").strip()
    if client_id:
        if credentials.host_token_matches(data_dir, headers.get("x-opendesign-agent-token") or ""):
            return False, "assistant-host", True, ""
        bearer = (headers.get("authorization") or "").removeprefix("Bearer ").strip()
        reg = clients.lookup(client_id, bearer)
        if not reg:
            return True, "", False, REASON_UNKNOWN_CLIENT
        return reg.get("mode") == "read-only", reg.get("label") or "", True, ""
    if ui.verify(headers.get("x-opendesign-ui-session") or "", user_id):
        return False, "ui-session", True, ""
    return True, "", False, REASON_NO_CREDENTIAL