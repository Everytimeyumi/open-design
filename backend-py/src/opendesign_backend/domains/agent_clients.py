"""外部 Agent 客户端管理投影。

server profile 无随包 CLI（随包 CLI 路径 available=False），POST 恒回 cli_unavailable；
integrations 仅桌面 profile（server 省略）。客户端视图归一 kind/approvalMode、createdAt RFC3339。
"""
import os
import sys
from datetime import datetime, timezone

from ..kernel.errors import AppError, error_response
from ..runtime import credentials


def _normalize_kind(kind):
    k = (kind or "").strip().lower()
    return k if k in ("codex", "claude", "claude-desktop", "cursor") else "other"


def _normalize_approval(raw):
    v = (raw or "").strip().lower()
    if v in ("", "caller"):
        return "caller"
    if v in ("ask", "auto"):
        return v
    return "caller"


def _rfc3339(raw):
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _integration_origin(kind):
    return {"claude": "one-click:claude", "codex": "one-click:codex"}.get(kind, "")


def client_view(item):
    kind = _normalize_kind(item.get("kind"))
    view = {"id": item.get("id"), "label": item.get("label"), "kind": kind,
            "mode": item.get("mode"), "approvalMode": _normalize_approval(item.get("approvalMode")),
            "createdAt": _rfc3339(item.get("createdAt")), "lastUsedAt": None}
    origin = (item.get("origin") or "").strip()
    expected = _integration_origin(kind)
    if expected and origin == expected:
        view["desktopIntegration"] = True
    if item.get("lastUsedAt"):
        view["lastUsedAt"] = _rfc3339(item.get("lastUsedAt"))
    return view


def client_views(items):
    return [client_view(item) for item in items]


def bundled_cli_path():
    name = "opendesign.exe" if sys.platform == "win32" else "opendesign"
    executable = os.path.realpath(sys.executable)
    candidate = os.path.join(os.path.dirname(executable), "cli", name)
    available = (os.path.isfile(candidate) and os.path.getsize(candidate) > 0
                 and (sys.platform == "win32" or os.access(candidate, os.X_OK)))
    return candidate, available


def desktop_ui_trust(request, data_dir):
    """桌面 UI 信任校验：无客户端头 + 本机同源 + owner/显式引导/桌面信任。"""
    from .assistant_engine import assistant_ui_session
    if (request.headers.get("x-opendesign-client") or "").strip():
        return error_response(AppError(403, "外部客户端不能管理客户端凭据"))
    if not assistant_ui_session.is_loopback_request(
            request.headers.get("host", ""),
            request.client.host if request.client else "",
            request.headers.get("origin", ""),
            bool((request.scope.get("state") or {}).get("desktop_authenticated"))):
        return error_response(AppError(403, "只接受本机同源请求"))
    owner_ok = credentials.owner_token_matches(data_dir, (request.headers.get("x-opendesign-owner") or "").strip())
    dev_bootstrap = os.environ.get("OPENDESIGN_UI_BOOTSTRAP", "").strip() == "1"
    desktop_shell = bool((request.scope.get("state") or {}).get("desktop_authenticated"))
    if not owner_ok and not dev_bootstrap and not desktop_shell:
        return error_response(AppError(403, "管理客户端凭据需要 owner 凭据或桌面界面"))
    return None