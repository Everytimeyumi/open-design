"""B3 素材传输门单测（media_preflight 策略逻辑；resource:/对象存储运行时分支不走 HTTP 路由）。"""
import pytest

from opendesign_backend.domains.media import preflight as mp
from opendesign_backend.kernel.errors import AppError


def _input(interface_type="newapi-video", refs=None, transport=None, mode="image"):
    config = {"interfaceType": interface_type}
    if transport is not None:
        config["referenceMediaTransport"] = transport
    return {"mode": mode, "config": config, "referenceImages": refs or []}


def test_no_references_fast_path():
    mp.validate_task_media_transport(None, "u", {"mode": "image", "config": {"interfaceType": "newapi-video"}})


def test_managed_connection_nil():
    mp.validate_media_transport({"mode": "image", "config": {"credentialRef": "opendesign", "interfaceType": "newapi-video"},
                                 "referenceImages": [{"storageKey": "resource:a"}]})


def test_bad_transport_value():
    with pytest.raises(AppError) as ei:
        mp.validate_media_transport(_input(refs=[{"storageKey": "resource:a"}], transport={"image": "bogus"}))
    assert ei.value.reason == "invalid_reference_transport"


def test_requires_url_local_resource():
    with pytest.raises(AppError) as ei:
        mp.validate_media_transport(_input(refs=[{"storageKey": "resource:a"}]))
    assert ei.value.reason == "reference_media_requires_url"
    assert ei.value.details == {"requiredReferences": [{"kind": "image", "index": 0, "mask": False}]}


def test_https_url_ok():
    mp.validate_media_transport(_input(refs=[{"url": "https://cdn.example.com/a.png"}]))


def test_inline_transport_ok():
    mp.validate_media_transport(_input(refs=[{"storageKey": "resource:a"}], transport={"image": "inline"}))


def test_openai_image_no_require_url():
    # openai-image 不在 RequireURL 协议集 → 本地 resource 不拒。
    mp.validate_media_transport(_input(interface_type="openai-image", refs=[{"storageKey": "resource:a"}]))
