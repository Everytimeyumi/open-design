"""JSON 序列化：区分「内容摘要」与「响应输出」两条路径。

摘要路径（canonical_json / canonical_ordered / compact_json）产出的字节会被 sha256 后
落库（creation_runs.create_hash、generation 提案哈希）或直接写入文本列
（canvas_projects.payload_json），改动键序或转义规则会让存量幂等记录判定为冲突。
其中键排序是相等比较稳定性的前提：等价 payload 的 dict 插入顺序不保证一致，
按声明序比较会产生假阴性，因此此处不跟随默认的插入序。

面向 HTTP 响应的序列化在 api.serialization，直接用 ORJSONResponse（orjson）：保持声明序、
不转义 HTML 字符。
"""
import json
import math
import re
from datetime import datetime
from decimal import Decimal

__all__ = [
    "canonical_json",
    "canonical_ordered",
    "compact_json",
    "dump_document",
    "encode_number",
    "encode_string",
    "object_entries",
]


def _escape_html(text: str) -> str:
    """把 < > & 与 U+2028/29 写成转义形式，避免 JSON 文本嵌入 HTML 上下文时改变语义。"""
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def encode_string(value: str) -> str:
    return _escape_html(json.dumps(value, ensure_ascii=False))


def compact_json(raw: bytes | str) -> str:
    data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
    out = bytearray()
    in_string = False
    escaped = False
    i = 0
    while i < len(data):
        c = data[i]
        if c in (0x3C, 0x3E, 0x26):
            out += b"\\u00%02x" % c
            i += 1
            continue
        if c == 0xE2 and i + 2 < len(data) and data[i + 1] == 0x80 and data[i + 2] in (0xA8, 0xA9):
            out += b"\\u2028" if data[i + 2] == 0xA8 else b"\\u2029"
            i += 3
            continue
        if in_string:
            out.append(c)
            if escaped:
                escaped = False
            elif c == 0x5C:
                escaped = True
            elif c == 0x22:
                in_string = False
        elif c in (0x20, 0x09, 0x0D, 0x0A):
            pass
        else:
            out.append(c)
            if c == 0x22:
                in_string = True
        i += 1
    return out.decode("utf-8")


def encode_number(value: float) -> str:
    """数值文本：整数值不带小数点，其余用十进制定点形式，保证写回后可稳定还原。"""
    if math.isnan(value) or math.isinf(value):
        raise ValueError("无法序列化为 JSON 数值")
    absolute = abs(value)
    if absolute != 0 and (absolute < 1e-6 or absolute >= 1e21):
        return re.sub(r"e([+-])0+(\d)", r"e\1\2", repr(value))
    if value == int(value):
        return str(int(value))
    return format(Decimal(repr(value)), "f")


def canonical_json(value: object) -> str:
    """稳定序序列化：对象键按升序，用于内容摘要与落库文本。字节参与 sha256，勿改键序。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return encode_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return encode_number(value)
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(encode_string(key) + ":" + canonical_json(value[key])
                              for key in sorted(value)) + "}"
    raise ValueError("无法序列化为 JSON")


def canonical_ordered(value: object) -> str:
    """声明序序列化：字段按插入顺序输出，不排序键；嵌套对象仍由调用方决定。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return encode_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return encode_number(value)
    if isinstance(value, datetime):
        from .timestamps import format_ts
        return encode_string(format_ts(value))
    if isinstance(value, list):
        return "[" + ",".join(canonical_ordered(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(encode_string(key) + ":" + canonical_ordered(value[key])
                              for key in value) + "}"
    raise ValueError("无法序列化为 JSON")


def object_entries(text: str) -> dict[str, str]:
    """把 JSON 对象拆成 key→原始值文本。

    这里逐键取出的是**未重新解析的原文**，因此数字字面量的精度与写法得以保留
    （重解析会把 1.0 变成 1、超长整数变成近似值），调用方据此只改写字典中的部分键。
    重复键取最后一个。
    """
    decoder = json.JSONDecoder()

    def skip(pos):
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
        return pos

    pos = skip(0)
    if pos >= len(text) or text[pos] != "{":
        raise ValueError("不是 JSON 对象")
    pos = skip(pos + 1)
    entries = {}
    if pos < len(text) and text[pos] == "}":
        return entries
    while True:
        key, end = decoder.raw_decode(text, pos)
        if not isinstance(key, str):
            raise ValueError("对象键不合法")
        pos = skip(end)
        if pos >= len(text) or text[pos] != ":":
            raise ValueError("缺少冒号")
        pos = skip(pos + 1)
        _, end = decoder.raw_decode(text, pos)
        entries[key] = text[pos:end]
        pos = skip(end)
        if pos >= len(text):
            raise ValueError("对象未闭合")
        if text[pos] == "}":
            return entries
        if text[pos] != ",":
            raise ValueError("缺少逗号")
        pos = skip(pos + 1)


def dump_document(entries: dict[str, str]) -> str:
    return "{" + ",".join(encode_string(key) + ":" + compact_json(entries[key])
                          for key in sorted(entries)) + "}"
