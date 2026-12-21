"""本机凭据：owner token 文件与客户端登记表（0600 权限、常量时间比较）。"""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path

LAST_USED_THROTTLE_S = 60.0


def owner_token_path(data_dir: str) -> Path:
    return Path(data_dir) / "agent_owner_token"


def client_registry_path(data_dir: str) -> Path:
    return Path(data_dir) / "agent_clients.json"


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cred-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.chmod(tmp, 0o600)
            fh.write(raw)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def ensure_owner_token(data_dir: str) -> str:
    path = owner_token_path(data_dir)
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_hex(32)
    _atomic_write(path, token.encode())
    return token


def owner_token_matches(data_dir: str, presented: str) -> bool:
    if not presented:
        return False
    try:
        expected = ensure_owner_token(data_dir)
    except OSError:
        return False
    return hmac.compare_digest(expected.encode(), presented.encode())


def host_token_path(data_dir: str) -> Path:
    return Path(data_dir) / "agent_host_token"


def host_token_matches(data_dir: str, presented: str) -> bool:
    """校验内置助手宿主身份令牌。

    取值顺序必须与宿主侧一致（显式 env 优先，其次数据目录文件），否则两边会悄悄对不上。
    与 owner token 不同：**不自动生成**，没有宿主就是没有这个身份。
    """
    presented = (presented or "").strip()
    if not presented:
        return False
    expected = (os.environ.get("OPENDESIGN_AGENT_HOST_TOKEN") or "").strip()
    if not expected:
        if not (data_dir or "").strip():
            return False
        try:
            expected = host_token_path(data_dir).read_text(encoding="utf-8").strip()
        except OSError:
            return False
    if not expected or len(expected) != len(presented):
        return False
    return hmac.compare_digest(expected.encode(), presented.encode())


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ClientRegisterError(Exception):
    def __init__(self, reason: str, message: str, status: int = 400):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.status = status


def _parse_ts(raw):
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


class ClientRegistry:
    def __init__(self, data_dir: str):
        self.path = client_registry_path(data_dir)

    def _load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def register(self, kind: str, label: str, mode: str = "", approval_mode: str = "", origin: str = ""):
        """登记客户端来源：mode/approvalMode 校验、kind 归一、
        token 只回一次（服务端存哈希）。返回 (登记, 明文 token)。"""
        mode = mode or "read-write"
        if mode not in ("read-only", "read-write"):
            raise ClientRegisterError("invalid_mode", "mode 必须是 read-only 或 read-write")
        approval = (approval_mode or "").strip().lower()
        if approval in ("", "caller"):
            approval = "caller"
        elif approval not in ("ask", "auto"):
            raise ClientRegisterError("invalid_approval_mode", "approvalMode 必须是 ask、caller 或 auto")
        normalized_kind = (kind or "").strip().lower()
        if normalized_kind not in ("codex", "claude", "claude-desktop", "cursor"):
            normalized_kind = "other"
        token = secrets.token_hex(16)
        now = datetime.now(timezone.utc)
        reg = {"id": "client-" + secrets.token_hex(8),
               "label": label if (label or "").strip() else normalized_kind,
               "kind": normalized_kind,
               "mode": mode, "approvalMode": approval, "tokenHash": hash_token(token),
               "createdAt": now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"}
        # origin 为空时不写这个键，保持登记记录的形状一致。
        if (origin or "").strip():
            reg["origin"] = origin.strip()
        items = self._load()
        items.append(reg)
        _atomic_write(self.path, json.dumps(items, ensure_ascii=False, indent=2).encode())
        return reg, token

    def list_live(self):
        return [item for item in self._load() if not item.get("revokedAt")]

    def revoke(self, client_id: str):
        client_id = (client_id or "").strip()
        if not client_id:
            raise ClientRegisterError("missing_client_id", "缺少客户端 ID", 400)
        items = self._load()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        for item in items:
            if item.get("id") != client_id or item.get("revokedAt"):
                continue
            item["revokedAt"] = now
            _atomic_write(self.path, json.dumps(items, ensure_ascii=False, indent=2).encode())
            return
        raise ClientRegisterError("client_not_found", "没有这个客户端登记", 404)

    def lookup(self, client_id: str, token: str):
        if not client_id.strip() or not token.strip():
            return None
        items = self._load()
        want = hash_token(token)
        for index, item in enumerate(items):
            if item.get("id") != client_id or item.get("revokedAt"):
                continue
            if not hmac.compare_digest(item.get("tokenHash", ""), want):
                continue
            now = datetime.now(timezone.utc)
            last = _parse_ts(item.get("lastUsedAt"))
            if last is None or (now - last).total_seconds() >= LAST_USED_THROTTLE_S:
                items[index]["lastUsedAt"] = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
                try:
                    _atomic_write(self.path, json.dumps(items, ensure_ascii=False).encode())
                except OSError:
                    pass
            return items[index]
        return None