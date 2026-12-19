"""线格式不变量：摘要路径的字节稳定性，与响应路径的原生序列化。

这里断言的是数据完整性契约而不是实现细节：canonical 路径的键序与转义规则一旦变动，
存量 sha256 摘要（creation_runs.create_hash 等）就会与重算结果不符，幂等重试被误判为冲突；
响应路径反过来必须保持 Python 原生行为（声明序、不转义 HTML），否则前端拿到的文本会变。
"""
import hashlib
import json

from opendesign_backend.api.serialization import fail, ok
from opendesign_backend.domains.creation.runs import _hash
from opendesign_backend.kernel.json_wire import (canonical_json, canonical_ordered,
                                                 encode_number, encode_string, object_entries)


def test_canonical_json_sorts_keys_at_every_depth():
    """键升序且与插入顺序无关——这是摘要稳定的前提。"""
    forward = {"zeta": 1, "alpha": {"y": [3, 2, 1], "x": "b"}, "mid": None, "flag": True}
    shuffled = {"mid": None, "flag": True, "alpha": {"x": "b", "y": [3, 2, 1]}, "zeta": 1}
    assert canonical_json(forward) == canonical_json(shuffled)
    assert canonical_json(forward) == '{"alpha":{"x":"b","y":[3,2,1]},"flag":true,"mid":null,"zeta":1}'


def test_canonical_and_ordered_paths_differ_on_key_order():
    """canonical 排序、ordered 保留声明序，两条路径不可混用。"""
    assert canonical_json({"z": 1, "a": 2}) == '{"a":2,"z":1}'
    assert canonical_ordered({"z": 1, "a": 2}) == '{"z":1,"a":2}'


def test_canonical_json_escapes_html_sensitive_characters():
    """落库文本里的 < > & 必须转义，避免被当作 HTML 上下文嵌入时改变语义。"""
    assert encode_string("a<b>&") == '"a\\u003cb\\u003e\\u0026"'
    assert canonical_json({"s": "<tag>"}) == '{"s":"\\u003ctag\\u003e"}'


def test_create_hash_recomputes_identically_for_reordered_payload():
    """_hash 的定义就是 sha256(canonical_json)，且对键序不敏感。"""
    payload = {"command": {"prompt": "a<b>&", "count": 2}}
    digest = _hash(payload)
    assert digest == hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    assert _hash({"command": {"count": 2, "prompt": "a<b>&"}}) == digest


def test_encode_number_drops_fraction_for_integers_and_rejects_non_finite():
    assert encode_number(7) == "7"
    assert encode_number(3.0) == "3"
    assert encode_number(0.5) == "0.5"
    for bad in (float("nan"), float("inf"), float("-inf")):
        try:
            encode_number(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad} 不应被序列化为 JSON 数值")


def test_object_entries_keeps_raw_number_literals():
    """逐键取出未重新解析的原文，数字字面量的写法与精度得以保留。"""
    entries = object_entries('{"a": 1.0, "b": 123456789012345678901234567890, "c": {"d": 2}}')
    assert entries["a"] == "1.0"
    assert entries["b"] == "123456789012345678901234567890"
    assert json.loads(entries["c"]) == {"d": 2}


def test_http_envelope_uses_native_json_without_html_escaping():
    raw = ok({"text": "<b>&"}).body.decode("utf-8")
    assert "<b>&" in raw
    assert json.loads(raw) == {"code": 0, "data": {"text": "<b>&"}, "msg": "ok"}
    response = fail(400, "请求体必须是 JSON 对象", reason="invalid_argument")
    assert response.status_code == 400
    assert json.loads(response.body.decode("utf-8")) == {
        "code": 400, "data": None, "msg": "请求体必须是 JSON 对象",
        "reason": "invalid_argument"}
