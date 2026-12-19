"""本地工作区加密：AES-256-GCM，密文形如 enc:v1: + 无填充标准 Base64(nonce12‖ct+tag)。

密钥 .settings-key 32 字节裸文件 0600；解密绝不创建替代密钥。
"""
import base64
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
_NONCE_SIZE = 12


class CryptoError(Exception):
    pass


def _read_key(path):
    try:
        with open(path, "rb") as handle:
            key = handle.read()
    except FileNotFoundError:
        raise FileNotFoundError(path)
    if len(key) != 32:
        raise CryptoError("工作区密钥长度无效")
    return key


def key(data_dir):
    path = os.path.join(data_dir, ".settings-key")
    try:
        return _read_key(path)
    except FileNotFoundError:
        pass
    os.makedirs(data_dir, 0o700, exist_ok=True)
    fresh = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read_key(path)
    try:
        os.write(fd, fresh)
        os.fsync(fd)
    finally:
        os.close(fd)
    return fresh


def encrypt(data_dir, value):
    if value == "":
        return ""
    aes = AESGCM(key(data_dir))
    nonce = secrets.token_bytes(_NONCE_SIZE)
    sealed = aes.encrypt(nonce, value.encode("utf-8"), None)
    return PREFIX + base64.b64encode(nonce + sealed).rstrip(b"=").decode("ascii")


def decrypt(data_dir, value):
    if value == "":
        return ""
    if not value.startswith(PREFIX):
        raise CryptoError("本地密钥密文格式无效")
    payload_b64 = value[len(PREFIX):]
    try:
        payload = base64.b64decode(payload_b64 + "=" * (-len(payload_b64) % 4), validate=True)
    except (ValueError, TypeError):
        raise CryptoError("本地密钥密文格式无效")
    path = os.path.join(data_dir, ".settings-key")
    key_bytes = _read_key(path)
    if len(payload) < _NONCE_SIZE:
        raise CryptoError("本地密钥密文长度无效")
    try:
        plain = AESGCM(key_bytes).decrypt(payload[:_NONCE_SIZE], payload[_NONCE_SIZE:], None)
    except Exception:
        raise CryptoError("本地密钥解密失败，请检查工作区密钥")
    return plain.decode("utf-8")

def decrypt_value(value, data_dir):
    # 递归解密：headers[].value 与 apiKey/secretKey 只处理带密文前缀的项，明文原样保留。
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "headers":
                if isinstance(child, list):
                    for header in child:
                        if isinstance(header, dict):
                            text = header.get("value")
                            if isinstance(text, str) and text.startswith(PREFIX):
                                header["value"] = decrypt(data_dir, text)
                continue
            if key in ("apiKey", "secretKey"):
                if isinstance(child, str) and child.startswith(PREFIX):
                    value[key] = decrypt(data_dir, child)
                continue
            decrypt_value(child, data_dir)
    elif isinstance(value, list):
        for child in value:
            decrypt_value(child, data_dir)


def decrypt_input_json(raw, data_dir):
    # 空串或不含密文前缀时原样返回，避免为无密文的输入做一次解析和重新序列化。
    import json
    if not (raw or "").strip() or PREFIX not in raw:
        return raw
    value = json.loads(raw)
    decrypt_value(value, data_dir)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
