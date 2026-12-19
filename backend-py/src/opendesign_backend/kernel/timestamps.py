"""时间序列化：DB 内部存储串 ↔ 对外 JSON 时间戳。

format_ts / parse_ts 负责 DB 存储串的往返；format_rfc3339 输出对外时间戳：
统一转成 UTC、固定 9 位小数秒、以 Z 结尾，宽度恒定，便于下游按定宽解析。
"""
from datetime import datetime, timedelta, timezone

ZERO_TIME = "0001-01-01T00:00:00Z"


def format_rfc3339(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{dt.microsecond:06d}000Z"


def parse_ts(raw):
    if not raw:
        return None
    return datetime.fromisoformat(raw)


def format_ts(dt):
    if dt is None:
        return ZERO_TIME
    base = (f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
            f"T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}")
    frac = f"{dt.microsecond:06d}".rstrip("0")
    if frac:
        base += "." + frac
    off = dt.utcoffset()
    if off is None or off == timedelta(0):
        return base + "Z"
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{base}{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n == 0:
        return "0"
    neg = n < 0
    n = abs(n)
    out = []
    while n:
        n, rem = divmod(n, 36)
        out.append(digits[rem])
    return ("-" if neg else "") + "".join(reversed(out))
