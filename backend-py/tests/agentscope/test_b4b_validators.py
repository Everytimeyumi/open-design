"""B4b 边缘分支单测：smart-erase 归一化 / seedream 尺寸 / OpenDesign 图片契约 / portrait 报价归一化。"""
import pytest

from opendesign_backend.domains import providerpreset as pp, smart_erase
from opendesign_backend.domains.task import capability as tc
from opendesign_backend.kernel.errors import AppError


# ---- smart-erase ----

def test_smart_erase_label_mapping():
    assert smart_erase.resolve_smart_erase_spec(None, "video-watermark-erase")["prompt"] == "视频去水印"
    assert smart_erase.resolve_smart_erase_spec(None, "video-privacy-protect")["prompt"] == "视频隐私打码"
    assert smart_erase.resolve_smart_erase_spec(None, "video-subtitle-erase")["prompt"] == "视频去字幕"
    assert smart_erase.resolve_smart_erase_spec({"eraseType": "watermark"}, "x")["prompt"] == "视频去水印"


def test_smart_erase_bad_type():
    with pytest.raises(RuntimeError, match="智能擦除类型仅支持"):
        smart_erase.normalize_smart_erase_options({"eraseType": "bogus"})


def test_smart_erase_watermark_ok():
    out = smart_erase.normalize_smart_erase_options({"eraseType": "watermark"})
    assert out["eraseType"] == "watermark" and out["eraseMethod"] == "auto" and out["watermarkModel"] == "advanced"


def test_smart_erase_watermark_rejects_subtitle_params():
    with pytest.raises(RuntimeError, match="去水印模式不支持字幕或隐私打码参数"):
        smart_erase.normalize_smart_erase_options({"eraseType": "watermark", "subtitleModel": "standard"})


def test_smart_erase_privacy_targets():
    out = smart_erase.normalize_smart_erase_options({"eraseType": "privacy", "privacyTargets": ["license_plate", "face", "face"]})
    assert out["privacyTargets"] == ["plate", "face"]
    with pytest.raises(RuntimeError, match="隐私保护目标仅支持人脸或车牌"):
        smart_erase.normalize_smart_erase_options({"eraseType": "privacy", "privacyTargets": ["dog"]})


def test_smart_erase_mega_restrictions():
    out = smart_erase.normalize_smart_erase_options({"subtitleModel": "mega"})
    assert out["subtitleModel"] == "mega" and out["eraseMethod"] == "auto"
    with pytest.raises(RuntimeError, match="大模型精擦仅支持全画面自动识别"):
        smart_erase.normalize_smart_erase_options({"subtitleModel": "mega", "eraseMethod": "custom"})


def test_smart_erase_region_required():
    with pytest.raises(RuntimeError, match="框选区域模式必须指定区域坐标"):
        smart_erase.normalize_smart_erase_options({"eraseMethod": "custom"})
    with pytest.raises(RuntimeError, match="擦除区域超出视频画面范围"):
        smart_erase.normalize_smart_erase_options({"eraseMethod": "custom", "region": {"x": 0.9, "y": 0, "width": 0.5, "height": 0.5}})


def test_smart_erase_translate_lang():
    with pytest.raises(RuntimeError, match="不支持该目标翻译语种"):
        smart_erase.normalize_smart_erase_options({"ocrExtract": True, "translate": True, "translateDstLang": "xx"})


# ---- seedream size ----

def test_seedream_ratio_and_tier():
    assert pp.resolve_seedream_size("lite", "16:9", False) == "2560x1440"
    assert pp.resolve_seedream_size("lite", "2k", False) == "2K"
    assert pp.resolve_seedream_size("lite", "", False) == "2K"
    assert pp.resolve_seedream_size("lite", "16:9", True) == "2K"


def test_seedream_bad_tier():
    with pytest.raises(ValueError, match="没有 3K 档位"):
        pp.resolve_seedream_size("5.5", "3K", False)


def test_seedream_pixel_bounds():
    with pytest.raises(ValueError, match="至少要"):
        pp.resolve_seedream_size("lite", "100x100", False)
    assert pp.resolve_seedream_size("lite", "2560x1440", False) == "2560x1440"


def test_seedream_unknown_family():
    assert pp.resolve_seedream_size("", "9999x9999", False) == "9999x9999"


# ---- OpenDesign image contract ----

def test_contract_pixel_size():
    hy = pp.opendesign_image_contract("hy-image-v3")[0]
    assert pp.contract_pixel_size(hy, "16:9") == "1280x720"
    assert pp.contract_pixel_size(hy, "") == "1024x1024"
    with pytest.raises(ValueError, match="宽高须在"):
        pp.contract_pixel_size(hy, "4000x4000")


def test_contract_mj_prompt():
    mj = pp.opendesign_image_contract("midjourney-v8.2")[0]
    assert pp.contract_generation_prompt(mj, "a cat --ar 16:9", "16:9").endswith("--ar 16:9")
    with pytest.raises(ValueError, match="--ar/--aspect 与宽高比选项冲突"):
        pp.contract_generation_prompt(mj, "a cat --ar 1:1", "16:9")
    with pytest.raises(ValueError, match="仅支持原生标准档"):
        pp.contract_generation_prompt(mj, "a cat --hd", "1:1")


# ---- portrait pricing normalization ----

def test_portrait_pricing_valid_tokens():
    pricing, ok = tc._normalize_catalog_video_pricing(
        {"currency": "CNY", "mode": "tokens", "rates": {"720p": {"output": 0.5, "reference_video": 0.2}}})
    assert ok and pricing["mode"] == "tokens" and "720p" in pricing["rates"]


def test_portrait_pricing_invalid():
    assert tc._normalize_catalog_video_pricing({"currency": "USD", "mode": "tokens", "rates": {"720p": {"output": 1, "reference_video": 1}}})[1] is False
    assert tc._normalize_catalog_video_pricing({"currency": "CNY", "mode": "tokens", "rates": {"720p": {"output": 1, "reference_video": 0}}})[1] is False
    assert tc._normalize_catalog_video_pricing(None)[1] is False


def test_portrait_non_portrait_noop():
    tc.validate_portrait_task_quote({"config": {"model": "seedream"}}, None)