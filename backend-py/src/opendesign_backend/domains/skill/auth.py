"""技能投稿账号 device-code OAuth。

authorization.json 存于 dataDir/skill-market/<sha256(user)>/，0700 目录 0600 文件，
temp+fsync+rename 写入；读取校验常规文件/≤1MiB/权限。token 闸门要求 endpoint 等于
当前 hub base 且未过期。
"""
import hashlib
import json
import os
import stat
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from ...kernel.errors import AppError
from ..skillmarket import HubError, _hub_base, _hub_json


def market_user_dir(data_dir, user):
    digest = hashlib.sha256(user.encode("utf-8")).hexdigest()
    return os.path.join(data_dir, "skill-market", digest)


def write_market_json(file, value):
    os.makedirs(os.path.dirname(file), mode=0o700, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False).encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=os.path.dirname(file))
    try:
        with os.fdopen(fd, "wb") as fh:
            os.chmod(temporary, 0o600)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, file)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def read_market_json(file):
    try:
        info = os.lstat(file)
    except OSError as e:
        raise FileNotFoundError(file) from e
    if not stat.S_ISREG(info.st_mode) or info.st_size > (1 << 20):
        raise AppError(400, "投稿文件无效，请重新连接账号")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise AppError(400, "投稿文件权限异常，请重新连接账号")
    with open(file, "rb") as fh:
        return json.loads(fh.read())


def _website_url():
    parsed = urlparse(_hub_base())
    return f"{parsed.scheme}://{parsed.netloc}/skills"


def _auth_file(data_dir, user):
    return os.path.join(market_user_dir(data_dir, user), "authorization.json")


def _read_auth(data_dir, user):
    try:
        return read_market_json(_auth_file(data_dir, user))
    except (FileNotFoundError, AppError, ValueError):
        return None


def _expired(expires_at):
    try:
        dt = datetime.fromisoformat(expires_at)
    except (ValueError, TypeError):
        return True
    return datetime.now(timezone.utc) > dt


def market_token(data_dir, user):
    auth = _read_auth(data_dir, user)
    if (not auth or not auth.get("accessToken") or auth.get("endpoint") != _hub_base()
            or _expired(auth.get("expiresAt"))):
        raise HubError(401, "publishing_authorization_required", "请先连接技能投稿账号")
    return auth["accessToken"]


def market_authorization(data_dir, user, start):
    base = _hub_base()
    website = _website_url()
    file = _auth_file(data_dir, user)
    if start:
        authorization = _hub_json("POST", "authorizations", input_value={"clientName": "OpenDesign 创作助手"})
        expires_at = datetime.now(timezone.utc).timestamp() + (authorization.get("expiresIn") or 0)
        write_market_json(file, {"endpoint": base, "deviceCode": authorization.get("deviceCode", ""),
                                 "expiresAt": datetime.fromtimestamp(expires_at, timezone.utc).isoformat()})
        return {"userCode": authorization.get("userCode", ""), "verificationUrl": authorization.get("verificationUrl", ""),
                "expiresIn": authorization.get("expiresIn", 0), "interval": authorization.get("interval", 0),
                "websiteUrl": website}
    try:
        market_token(data_dir, user)
        return {"connected": True, "websiteUrl": website}
    except HubError:
        pass
    auth = _read_auth(data_dir, user)
    if not auth or not auth.get("deviceCode") or auth.get("endpoint") != base or _expired(auth.get("expiresAt")):
        return {"connected": False, "websiteUrl": website}
    try:
        token = _hub_json("POST", "authorizations/token", input_value={"deviceCode": auth["deviceCode"]})
    except HubError as e:
        if e.reason in ("authorization_pending", "slow_down"):
            return {"connected": False, "pending": True, "reason": e.reason, "websiteUrl": website}
        raise
    if not token.get("accessToken") or (token.get("expiresIn") or 0) <= 0:
        raise AppError(400, "投稿授权未完成")
    expires_at = datetime.now(timezone.utc).timestamp() + token["expiresIn"]
    write_market_json(file, {"endpoint": base, "accessToken": token["accessToken"],
                             "expiresAt": datetime.fromtimestamp(expires_at, timezone.utc).isoformat()})
    return {"connected": True, "websiteUrl": website}


def market_disconnect(data_dir, user):
    try:
        token = market_token(data_dir, user)
    except HubError:
        token = None
    if token:
        _hub_json("POST", "authorizations/revoke", token=token, input_value={})
    try:
        os.remove(_auth_file(data_dir, user))
    except FileNotFoundError:
        return None
    return None