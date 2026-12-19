"""参考素材对象存储（S3 兼容上传 + 公网可达性校验）。

桌面桥 ReferenceStorageSettings / SaveReferenceStorage / UploadReferenceMedia /
ReferenceUploadStatus / TestReferenceStorage 的执行端。

磁盘上是 localcrypto 信封（与模型配置同一把 .settings-key），明文含 Secret Key，
所以只在 0600 临时文件里落一次再 rename；不对目录做 fsync。
上传走 AWS SigV4（path-style 与 virtual-hosted 两种拼法），PUT 成功后必须再用
**匿名** Range GET 证明公网地址真能读到，否则不能把链接交给模型。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import tempfile
import time
import zlib
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx

from ..kernel.json_wire import canonical_json, canonical_ordered
from ..kernel.errors import type_label, value_type_name
from . import localcrypto, outbound
from .uploads import _detect_content_type

CONFIG_FILE = "reference-storage.json"
# FIELDS 的顺序就是磁盘明文与响应 JSON 的键序，序列化时不能排序。
FIELDS = ("enabled", "endpoint", "bucket", "region", "accessKeyId", "secretAccessKey", "publicBaseURL")
KEY_PREFIX = "opendesign/references/"
SAMPLE_BYTES = 512
UPLOAD_TIMEOUT = 600.0
CHECK_TIMEOUT = 60.0
CLEANUP_TIMEOUT = 15.0
# 上传进度回报的节流窗口：避免每 32KB 就刷一次进度。
OBSERVE_INTERVAL = 0.3
CHUNK_BYTES = 1 << 15

_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_VIRTUAL_HOSTED_ONLY_SUFFIXES = (".myqcloud.com", ".aliyuncs.com")
_ADDRESS_INVALID = "对象存储端点和公网地址须为可访问的地址，不含认证信息或查询参数"
_ADDRESS_HTTPS_ONLY = ("对象存储端点和公网地址须为 HTTPS；仅本机、局域网或 CGNAT 地址可使用 HTTP。"
                       "云端模型无法拉取局域网链接")
# 路径段的转义放行集：unreserved 字符再加 $&+,/:;=@（? 在路径里必须转义）。
_PATH_SAFE = "-._~$&+,/:;=@"
_PATH_ALLOWED = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" + _PATH_SAFE)


class ReferenceStorageError(Exception):
    """面向用户的业务文案，桥层原样回传，前端直接展示。"""


def zero_config():
    """配置缺省值（区域同样是空串）：只有「文件不存在」这条路径会补成 auto。"""
    return {"enabled": False, "endpoint": "", "bucket": "", "region": "",
            "accessKeyId": "", "secretAccessKey": "", "publicBaseURL": ""}


def empty_config():
    config = zero_config()
    config["region"] = "auto"
    return config


def bind_config(raw):
    """桥入参/磁盘明文 → Config（结构体反序列化语义：缺字段/null 取零值，类型不符即失败）。"""
    if raw is None:
        return zero_config()
    if not isinstance(raw, dict):
        raise ReferenceStorageError("参考配置必须是 JSON 对象，实际是"
                                    + value_type_name(raw))
    config = zero_config()
    for name in FIELDS:
        value = raw.get(name)
        if value is None:
            continue
        want = "bool" if name == "enabled" else "string"
        ok = isinstance(value, bool) if want == "bool" else isinstance(value, str)
        if not ok:
            raise ReferenceStorageError(f"字段 {name} 期望{type_label(want)}，"
                                        f"实际是{value_type_name(value)}")
        config[name] = value
    return config


def public(config):
    return {"enabled": bool(config["enabled"]), "endpoint": config["endpoint"], "bucket": config["bucket"],
            "region": config["region"], "accessKeyId": config["accessKeyId"],
            "hasSecret": config["secretAccessKey"] != "", "publicBaseURL": config["publicBaseURL"]}


def load(data_dir):
    path = os.path.join(data_dir, CONFIG_FILE)
    try:
        with open(path, "rb") as handle:
            body = handle.read()
    except FileNotFoundError:
        return empty_config()
    except OSError as error:
        raise ReferenceStorageError(str(error)) from error
    try:
        envelope = json.loads(body)
        encrypted = envelope.get("encryptedConfig") if isinstance(envelope, dict) else None
    except ValueError:
        encrypted = None
    if not isinstance(encrypted, str) or encrypted == "":
        raise ReferenceStorageError("对象存储配置损坏")
    try:
        plain = localcrypto.decrypt(data_dir, encrypted)
    except localcrypto.CryptoError:
        raise ReferenceStorageError("对象存储配置无法解密")
    try:
        raw = json.loads(plain)
    except ValueError as error:
        raise ReferenceStorageError(f"json: {error}") from error
    return bind_config(raw)


def save(data_dir, config):
    try:
        previous = load(data_dir)
    except ReferenceStorageError:
        # 读不回来时只有在「不启用」或「用户重填了 Secret」时才允许继续。
        if config["enabled"] and not config["secretAccessKey"].strip():
            raise ReferenceStorageError("原对象存储配置无法读取，请重新填写 Secret Key 后保存")
        previous = empty_config()
    if config["secretAccessKey"] == "":
        if previous["accessKeyId"] != config["accessKeyId"] and previous["secretAccessKey"] != "":
            raise ReferenceStorageError("更换 Access Key 后请填写对应 Secret Key")
        config["secretAccessKey"] = previous["secretAccessKey"]
    config["endpoint"] = config["endpoint"].strip()
    config["bucket"] = config["bucket"].strip()
    config["publicBaseURL"] = config["publicBaseURL"].strip().rstrip("/")
    if config["region"] == "":
        config["region"] = "auto"
    if config["enabled"]:
        validate(config)
    plain = canonical_ordered({name: config[name] for name in FIELDS})
    body = canonical_json({"encryptedConfig": localcrypto.encrypt(data_dir, plain)}).encode("utf-8")
    target = os.path.join(data_dir, CONFIG_FILE)
    fd, staging = tempfile.mkstemp(prefix=".reference-storage-", dir=data_dir)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(staging, target)
    except OSError as error:
        raise ReferenceStorageError(str(error)) from error
    finally:
        if os.path.exists(staging):
            os.unlink(staging)
    return public(config)


def validate(config):
    if (not _BUCKET_NAME.match(config["bucket"]) or config["accessKeyId"] == ""
            or config["secretAccessKey"] == "" or config["region"] == ""):
        raise ReferenceStorageError("请填写存储桶、区域和完整访问密钥")
    for address in (config["endpoint"], config["publicBaseURL"]):
        try:
            parsed = outbound.validate_outbound_url(address)
        except Exception:
            # 地址校验的任何失败都收敛成同一句话，不把具体原因透给用户。
            parsed = None
        if parsed is None or parsed.query or parsed.fragment:
            raise ReferenceStorageError(_ADDRESS_INVALID)
        if parsed.scheme == "https":
            continue
        if parsed.scheme == "http" and parsed.hostname and outbound.host_allows_local_http(parsed.hostname):
            continue
        raise ReferenceStorageError(_ADDRESS_HTTPS_ONLY)


def _is_hex(text):
    return len(text) == 2 and all(char in "0123456789abcdefABCDEF" for char in text)


def _path_clean(value):
    """按 POSIX 规则清理路径段：绝对路径下 ``..`` 直接吞噬、相对路径保留 ``..``，尾斜杠保留。"""
    if value == "":
        return "."
    rooted = value.startswith("/")
    stack = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if stack and stack[-1] != "..":
                stack.pop()
            elif not rooted:
                stack.append("..")
            continue
        stack.append(part)
    joined = "/".join(stack)
    if joined == "":
        return "/" if rooted else "."
    if rooted:
        joined = "/" + joined
    return joined + "/" if value.endswith("/") else joined


def _path_join(*parts):
    """拼接路径段：先丢空段再清理，并且**去掉**尾斜杠（清理保留尾斜杠，拼接不保留）。"""
    kept = [part for part in parts if part != ""]
    if not kept:
        return ""
    joined = _path_clean("/".join(kept))
    if joined != "/" and joined.endswith("/"):
        joined = joined[:-1]
    return joined


def _valid_encoded(value):
    """判断原始路径是否已是合法转义形式：除合法 %XX 与路径放行字符外都算「没转义过」。"""
    index = 0
    while index < len(value):
        char = value[index]
        if char == "%":
            if not _is_hex(value[index + 1:index + 3]):
                return False
            index += 3
            continue
        if char not in _PATH_ALLOWED:
            return False
        index += 1
    return True


def _escape_path(value):
    return quote(value, safe=_PATH_SAFE)


def _parse_base(base):
    """urlsplit 的补漏：开头是冒号时 urlsplit 当成相对路径，这里按「缺少协议」报错。"""
    if base.startswith(":"):
        raise ReferenceStorageError(f'parse "{base}": missing protocol scheme')
    return urlsplit(base)


def join_path(base, *elements):
    """按 URL 路径规则把基址与若干元素段拼成一个地址。

    四条不显眼的规则：空段先丢再 Clean；尾斜杠只在**最后一个元素**带斜杠时保留；
    相对基址去掉前导斜杠；拼好的路径若本身就是合法转义形式就原样输出（不再二次转义），
    否则按 Path 重新转义——所以 "a b" 变 "a%20b" 而 "%41" 保持 "%41"。
    """
    parsed = _parse_base(base)
    segments = [parsed.path or ""] + list(elements)
    relative = not segments[0].startswith("/")
    if relative:
        segments[0] = "/" + segments[0]
    joined = _path_join(*segments)
    if segments[-1].endswith("/") and not joined.endswith("/"):
        joined += "/"
    if relative:
        joined = joined[1:] if joined not in ("", "/") else ""
    path = joined if _valid_encoded(joined) else _escape_path(unquote(joined))
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def object_endpoint_url(config, key):
    parsed = _parse_base(config["endpoint"])
    host = (parsed.hostname or "").lower()
    if host.startswith(config["bucket"].lower() + "."):
        return join_path(config["endpoint"], key)
    if (any(host.endswith(suffix) for suffix in _VIRTUAL_HOSTED_ONLY_SUFFIXES)
            and parsed.path in ("", "/")):
        port = f":{parsed.port}" if parsed.port else ""
        promoted = f"{config['bucket']}.{parsed.hostname}{port}"
        return join_path(urlunsplit((parsed.scheme, promoted, parsed.path, parsed.query, parsed.fragment)), key)
    return join_path(config["endpoint"], config["bucket"], key)


def _host_header(parsed):
    """签名用的 host 取自 netloc（去掉 userinfo）：**端口参与签名**、大小写原样。"""
    return parsed.netloc.rsplit("@", 1)[-1]


def _canonical_query(query):
    if not query:
        return ""
    pairs = []
    for part in query.split("&"):
        if not part:
            continue
        name, _, value = part.partition("=")
        pairs.append((quote(unquote(name), safe=""), quote(unquote(value), safe="")))
    return "&".join(f"{name}={value}" for name, value in sorted(pairs))


def sign_request(method, url, headers, payload_sha, region, access_key, secret_key, when=None):
    """AWS SigV4 签名（路径段不做额外转义），返回要写到线上的头。

    参与签名的头集合固定：content-length **仅在 body 非空时**参与、content-type 仅在设置时参与、
    host 取 netloc（带端口）。这三条参与规则任一变动都会让签名失效，改动前务必重算。
    """
    moment = when or datetime.now(timezone.utc)
    parsed = urlsplit(url)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = moment.strftime("%Y%m%d")
    signing = dict(headers)
    signing["host"] = _host_header(parsed)
    signing["x-amz-content-sha256"] = payload_sha
    signing["x-amz-date"] = amz_date
    names = sorted(signing)
    canonical_headers = "".join(f"{name}:{' '.join(signing[name].split())}\n" for name in names)
    canonical_request = "\n".join([method.upper(), parsed.path or "/", _canonical_query(parsed.query),
                                   canonical_headers, ";".join(names), payload_sha])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()])

    def chain(key, value):
        return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()

    signing_key = chain(chain(chain(chain(("AWS4" + secret_key).encode("utf-8"), date_stamp), region),
                              "s3"), "aws4_request")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-Amz-Date": amz_date,
        "Authorization": (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                          f"SignedHeaders={';'.join(names)}, Signature={signature}"),
    }


def _client(timeout):
    return httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)


def _body_chunks(path, total, observer):
    """流式上传时对外的进度回报：写满一块、读到结尾、或跨过 300ms 节流窗口时各回报一次。"""
    loaded = 0
    last = time.monotonic()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK_BYTES)
            if not chunk:
                break
            loaded += len(chunk)
            if observer and (loaded == total or time.monotonic() - last >= OBSERVE_INTERVAL):
                last = time.monotonic()
                observer(loaded, total, "processing" if loaded == total else "transferring")
            yield chunk


def upload_with_client(config, path, client, observer=None):
    if not config["enabled"]:
        raise ReferenceStorageError("尚未启用参考素材对象存储")
    validate(config)
    size = os.path.getsize(path)
    if observer:
        observer(0, size, "preparing")
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    payload_sha = digest.hexdigest()
    with open(path, "rb") as handle:
        sample = handle.read(SAMPLE_BYTES)
    key = KEY_PREFIX + payload_sha
    endpoint = object_endpoint_url(config, key)
    content_type = _detect_content_type(sample)
    to_sign = {"content-type": content_type}
    if size > 0:
        to_sign["content-length"] = str(size)
    signed = sign_request("PUT", endpoint, to_sign, payload_sha, config["region"],
                          config["accessKeyId"], config["secretAccessKey"])
    request_headers = {"Content-Type": content_type, "X-Amz-Content-Sha256": payload_sha, **signed}
    if size > 0:
        # 显式给出 Content-Length，httpx 才不会改用 chunked 传输。
        request_headers["Content-Length"] = str(size)
    try:
        with client.stream("PUT", endpoint, headers=request_headers,
                           content=_body_chunks(path, size, observer)) as response:
            response.read()
            status = response.status_code
    except httpx.HTTPError as error:
        raise ReferenceStorageError("对象存储上传失败，请检查端点和网络") from error
    if not 200 <= status < 300:
        raise ReferenceStorageError(f"对象存储拒绝上传（HTTP {status}），请检查区域、密钥和存储桶权限")
    if observer:
        observer(size, size, "processing")
    public_url = join_path(config["publicBaseURL"], key)
    try:
        # 匿名探测：PUT 成功不代表无凭证能读。
        probe = client.get(public_url, headers={"Range": "bytes=0-511"})
    except httpx.HTTPError as error:
        raise ReferenceStorageError("素材已上传，但公网地址无法访问，请检查公开读取设置") from error
    if probe.status_code not in (200, 206):
        raise ReferenceStorageError(
            f"素材已上传，但公网地址不可读取（HTTP {probe.status_code}），请检查公开读取设置")
    if not sample:
        raise ReferenceStorageError("参考素材文件为空")
    if probe.content[:len(sample)] != sample:
        raise ReferenceStorageError("公网地址未返回上传的素材，请检查地址与存储桶的对应关系")
    return public_url


def upload(config, path, observer=None):
    client = _client(UPLOAD_TIMEOUT)
    try:
        return upload_with_client(config, path, client, observer)
    finally:
        client.close()


def _check_png():
    """8×8 随机 RGBA 的 PNG：只用标准库（zlib + struct）手搓，不引图像依赖。"""
    raw = bytearray()
    for _ in range(8):
        raw.append(0)  # filter: none
        raw.extend(secrets.token_bytes(8 * 4))
    body = zlib.compress(bytes(raw), 9)

    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    header = struct.pack(">2I", 8, 8) + bytes([8, 6, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def _delete_object(config, key, client):
    endpoint = object_endpoint_url(config, key)
    payload_sha = hashlib.sha256(b"").hexdigest()
    signed = sign_request("DELETE", endpoint, {}, payload_sha, config["region"],
                          config["accessKeyId"], config["secretAccessKey"])
    try:
        response = client.request("DELETE", endpoint,
                                  headers={"X-Amz-Content-Sha256": payload_sha, **signed})
    except httpx.HTTPError:
        return "存储测试文件未能清理，请检查网络和删除权限"
    if response.status_code != 404 and not 200 <= response.status_code < 300:
        return f"存储测试文件未能清理（HTTP {response.status_code}），请检查删除权限"
    return ""


def check_with_client(config, temp_dir, client):
    """传一枚一次性 PNG、验匿名可读，然后删掉它——绝不碰用户素材。"""
    if not config["enabled"]:
        raise ReferenceStorageError("请先启用参考素材对象存储")
    validate(config)
    content = _check_png()
    key = KEY_PREFIX + hashlib.sha256(content).hexdigest()
    staging = os.path.join(temp_dir, f"reference-storage-check-{secrets.token_hex(6)}.png")
    try:
        with open(staging, "wb") as handle:
            handle.write(content)
    except OSError as error:
        raise ReferenceStorageError("无法创建存储测试文件，请检查本地磁盘") from error
    failure = ""
    try:
        try:
            upload_with_client(config, staging, client)
        except ReferenceStorageError as error:
            failure = str(error)
    finally:
        try:
            os.unlink(staging)
        except OSError:
            pass
        # PUT 可能已成功而读校验失败：清理一定要跑，并受独立的 15s 超时约束。
        cleanup = _delete_object(config, key, _client(CLEANUP_TIMEOUT))
        failure = f"{failure}；{cleanup}" if failure and cleanup else (failure or cleanup)
    if failure:
        raise ReferenceStorageError(failure)


def check(config, temp_dir):
    client = _client(CHECK_TIMEOUT)
    try:
        check_with_client(config, temp_dir, client)
    finally:
        client.close()
