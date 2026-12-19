"""实例 nonce 与公开证明。

父进程生成 16 随机字节 hex32 经 env 注入；子进程对每个请求常量时间校验
X-Opendesign-Instance-Nonce，/health 只回 sha256(nonce) 前 8 字节的 hex16 作为证明。
**nonce 本身绝不进 health JSON、响应或日志**——父进程靠 proof 确认拉起的确实是自己的子进程。
"""
import hashlib
import hmac
import secrets

INSTANCE_HEADER = "x-opendesign-instance-nonce"


def random_nonce() -> str:
    return secrets.token_hex(16)


def instance_proof(nonce: str) -> str:
    if not nonce:
        return ""
    return hashlib.sha256(nonce.encode()).hexdigest()[:16]


def nonce_matches(expected: str, presented: str) -> bool:
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected.encode(), presented.encode())