"""channel_url 拼接规则。"""
import pytest

from opendesign_backend.domains.channel_url import (
    api_url, base_prefix, clean_base, is_raw_base, join, normalize_base,
)


@pytest.mark.parametrize("value,expected", [
    ("http://127.0.0.1#", True),
    ("  http://127.0.0.1:8000/custom/# ", True),
    ("http://127.0.0.1", False),
    ("http://127.0.0.1#frag", False),
    ("http://127.0.0.1##", False),
    ("http://127.0.0.1/#/", False),
    ("http://127.0.0.1/#//", False),
])
def test_is_raw_base(value, expected):
    assert is_raw_base(value) is expected


def test_normalize_base_idempotent_for_fragments():
    for invalid in ["http://127.0.0.1", "http://127.0.0.1#frag", "http://127.0.0.1##",
                    "http://127.0.0.1/#/", "http://127.0.0.1/#//"]:
        first = normalize_base(invalid)
        assert first == normalize_base(first)
        assert not is_raw_base(first)


def test_clean_and_normalize():
    assert clean_base(" http://127.0.0.1:8000/custom/# ") == "http://127.0.0.1:8000/custom"
    assert normalize_base(" http://127.0.0.1:8000/custom/# ") == "http://127.0.0.1:8000/custom#"
    assert normalize_base(" # ") == ""


@pytest.mark.parametrize("base,path,want", [
    ("http://127.0.0.1#", "/models", "http://127.0.0.1/models"),
    ("http://127.0.0.1#", "/chat/completions", "http://127.0.0.1/chat/completions"),
    ("http://127.0.0.1#", "/v1/videos", "http://127.0.0.1/videos"),
    ("http://127.0.0.1/#", "/v1/video/generations", "http://127.0.0.1/video/generations"),
    ("http://127.0.0.1:8000/custom#", "/v1/images/generations", "http://127.0.0.1:8000/custom/images/generations"),
    ("http://127.0.0.1/v2#", "/v1/videos", "http://127.0.0.1/v2/videos"),
    ("http://127.0.0.1/videos#", "/v1/videos", "http://127.0.0.1/videos"),
    ("https://gateway.example.com#", "/v1beta/models/gemini:generateContent", "https://gateway.example.com/models/gemini:generateContent"),
    ("https://host", "/v1/chat/completions", "https://host/v1/chat/completions"),
    ("https://host/api/v1", "/v1/chat/completions", "https://host/v1/chat/completions"),
])
def test_join_raw_and_versioned(base, path, want):
    assert join(base, path, "/v1") == want


@pytest.mark.parametrize("base,path,want", [
    ("https://api.example.com", "/chat/completions", "https://api.example.com/v1/chat/completions"),
    ("https://api.example.com/v1", "/chat/completions", "https://api.example.com/v1/chat/completions"),
    ("https://api.example.com/v1/", "/v2/videos", "https://api.example.com/v2/videos"),
    ("https://api.example.com/api/v3", "/videos", "https://api.example.com/api/v3/videos"),
    ("https://api.minimaxi.com/v1/video_generation", "/video_generation", "https://api.minimaxi.com/v1/video_generation"),
    ("https://api.minimaxi.com/v1/video_generation", "/v2/video_generation", "https://api.minimaxi.com/v2/video_generation"),
    ("https://api.minimaxi.com/v1/video_generation", "/v2/query/video_generation/task-1", "https://api.minimaxi.com/v2/query/video_generation/task-1"),
    ("https://api.minimaxi.com/v1/video_generation", "/v1/query/video_generation?task_id=task-1", "https://api.minimaxi.com/v1/query/video_generation?task_id=task-1"),
    ("https://api.minimaxi.com/v2/video_generation", "/v2/video_generation", "https://api.minimaxi.com/v2/video_generation"),
    ("https://api.minimaxi.com/v2/video_generation", "/v2/video_generation/task-1", "https://api.minimaxi.com/v2/video_generation/task-1"),
    ("https://api.minimaxi.com/v2/video_generation", "/v2/query/video_generation/task-1", "https://api.minimaxi.com/v2/query/video_generation/task-1"),
    ("https://open.bigmodel.cn/api/paas", "/v4/images/generations", "https://open.bigmodel.cn/api/paas/v4/images/generations"),
    ("https://open.bigmodel.cn/api/paas", "/v4/async-result/abc", "https://open.bigmodel.cn/api/paas/v4/async-result/abc"),
    ("https://open.bigmodel.cn/api/paas/v4", "/chat/completions", "https://open.bigmodel.cn/api/paas/v4/chat/completions"),
    ("https://open.bigmodel.cn/api/paas/v4", "/v4/videos/generations", "https://open.bigmodel.cn/api/paas/v4/videos/generations"),
    ("https://api.deepseek.com", "/chat/completions", "https://api.deepseek.com/v1/chat/completions"),
    ("http://127.0.0.1#", "/models", "http://127.0.0.1/models"),
    ("http://127.0.0.1#", "/chat/completions", "http://127.0.0.1/chat/completions"),
    ("http://127.0.0.1#", "/v1/videos", "http://127.0.0.1/videos"),
])
def test_api_url(base, path, want):
    assert api_url(base, path) == want


def test_base_prefix_order():
    assert base_prefix("https://host/api/v1") == "/api/v1"
    assert base_prefix("https://host/v1") == "/v1"
    assert base_prefix("https://host") == ""
