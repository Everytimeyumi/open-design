"""providerpreset：Seedream 型号族 + OpenDesign 端点判定 + 图片/视频路由数据。

路由数据直接复用随包嵌入的 image_contracts.json / video_contracts.json（contracts/）。
"""
import json
import os
from pathlib import Path
from urllib.parse import urlparse

_DATA = Path(__file__).parent / "contracts"
VIDEO_CONTRACTS = json.loads((_DATA / "video_contracts.json").read_text(encoding="utf-8"))
IMAGE_CONTRACTS = json.loads((_DATA / "image_contracts.json").read_text(encoding="utf-8"))


def seedream_family(model: str) -> str:
    normalized = model.strip().lower()
    for prefix in ("doubao-", "dola-"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    if not normalized.startswith("seedream-"):
        return ""
    suffix = normalized[len("seedream-"):]
    for prefix, family in (
        ("5-5-", "5.5"), ("5.5", "5.5"), ("5-0-pro-", "pro"), ("5-0-flash-", "flash"),
        ("5-0-", "lite"), ("4-5-", "4.5"), ("4-0-", "4.0"),
    ):
        if suffix.startswith(prefix):
            return family
    return ""


def configured_opendesign_base_url() -> str:
    """Return the explicitly configured managed-service origin, never a built-in production URL."""
    raw = os.environ.get("OPENDESIGN_MEDIA_BASE_URL", "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        port = parsed.port
    except ValueError as error:
        raise RuntimeError("OPENDESIGN_MEDIA_BASE_URL 必须是有效的 HTTPS 地址") from error
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise RuntimeError("OPENDESIGN_MEDIA_BASE_URL 必须是安全的 HTTPS 地址")
    if port is not None and port != 443:
        raise RuntimeError("OPENDESIGN_MEDIA_BASE_URL 必须使用 HTTPS 默认端口")
    return raw.rstrip("/")


def require_opendesign_base_url() -> str:
    base = configured_opendesign_base_url()
    if not base:
        raise RuntimeError("尚未配置 OPENDESIGN_MEDIA_BASE_URL，OpenDesign 托管服务未启用")
    return base


def is_opendesign_endpoint(base_url: str) -> bool:
    configured = configured_opendesign_base_url()
    return bool(configured and (base_url or "").strip().rstrip("/") == configured)


def opendesign_video_contract(model: str):
    model = model.strip().lower()
    for contract in VIDEO_CONTRACTS:
        for name in contract.get("models", []):
            if model == name or (contract.get("allowSuffix") and model.startswith(name + "-")):
                return contract, True
    return None, False


def opendesign_image_contract(model: str):
    target = model.strip().lower()
    for contract in IMAGE_CONTRACTS:
        if target == contract.get("model", "").strip().lower():
            return contract, True
    return None, False

# ---- OpenDesign 图片路由数据的像素尺寸/生成提示词补齐 + Seedream 尺寸解析（B4b） ----

import re as _re

_MJ_RATIO_FLAG = _re.compile(r"(?i)(?:^|\s)--(?:ar|aspect)\b(?:\s+([^\s]+))?")
_MJ_UNSUPPORTED_FLAG = _re.compile(r"(?i)--(?:sd|q|quality|hd|draft|turbo|fast|relax|repeat|r|v|version|niji)(?:\s|=|$)")


def contract_pixel_size(contract, size):
    size = (size or "").strip().lower().replace("×", "x")
    if size == "" or size == "auto":
        size = "1:1"
    sizes = contract.get("sizes") or {}
    if size in sizes:
        size = sizes[size]
    for preset in contract.get("presets") or []:
        if preset.get("size") == size or (preset.get("ratio") == size and preset.get("tier") == "1k"):
            return preset["size"]
    parts = size.split("x")
    if len(parts) != 2:
        raise ValueError(f"当前图片模型不支持尺寸 {size}")
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        raise ValueError(f"当前图片模型宽高须在 {contract['minSide']}～{contract['maxSide']} 之间，总像素不能超过 {contract['maxPixels']}")
    if w < contract["minSide"] or h < contract["minSide"] or w > contract["maxSide"] or h > contract["maxSide"] \
            or w * h > contract["maxPixels"]:
        raise ValueError(f"当前图片模型宽高须在 {contract['minSide']}～{contract['maxSide']} 之间，总像素不能超过 {contract['maxPixels']}")
    return f"{w}x{h}"


def contract_generation_prompt(contract, prompt, size):
    if contract.get("model") != "midjourney-v8.2" or not (contract.get("presets") or []):
        return prompt
    pixels = contract_pixel_size(contract, size)
    selected = None
    for preset in contract["presets"]:
        if preset.get("size") == pixels:
            selected = preset
            break
    if selected is None or not selected.get("size"):
        raise ValueError("当前 Midjourney 不支持所选尺寸")
    for match in _MJ_RATIO_FLAG.finditer(prompt):
        if (match.group(1) or "") != selected["ratio"]:
            raise ValueError("提示词中的 --ar/--aspect 与宽高比选项冲突，请统一后提交")
    if _MJ_UNSUPPORTED_FLAG.search(prompt):
        raise ValueError("当前官方 Midjourney 渠道仅支持原生标准档，不支持 HD、质量、速度、版本或重复参数")
    prompt = _MJ_RATIO_FLAG.sub(" ", prompt)
    if prompt.strip() == "":
        raise ValueError("请输入图片内容描述")
    prompt = prompt.strip()
    if selected["ratio"] != "1:1":
        prompt += " --ar " + selected["ratio"]
    return prompt


_SEEDREAM_RULES = {
    "5.5": {"tiers": ["1K", "1.5K", "2K"], "minPixels": 921600, "maxPixels": 4624220, "minExample": "1280x720", "maxExample": "2048x2048"},
    "pro": {"tiers": ["1K", "1.5K", "2K"], "minPixels": 921600, "maxPixels": 4624220, "minExample": "1280x720", "maxExample": "2048x2048"},
    "flash": {"tiers": ["1K", "1.5K", "2K"], "minPixels": 921600, "maxPixels": 4624220, "minExample": "1280x720", "maxExample": "2048x2048"},
    "lite": {"tiers": ["2K", "3K", "4K"], "minPixels": 3686400, "maxPixels": 16777216, "minExample": "2560x1440", "maxExample": "4096x4096"},
    "4.5": {"tiers": ["2K", "4K"], "minPixels": 3686400, "maxPixels": 16777216, "minExample": "2560x1440", "maxExample": "4096x4096"},
    "4.0": {"tiers": ["1K", "2K", "4K"], "minPixels": 921600, "maxPixels": 16777216, "minExample": "1280x720", "maxExample": "4096x4096"},
}
_SEEDREAM_RATIO_SIZES = {"4:3": "2304x1728", "3:4": "1728x2304", "16:9": "2560x1440", "9:16": "1440x2560",
                         "3:2": "2496x1664", "2:3": "1664x2496", "21:9": "3024x1296"}
_SEEDREAM_DEFAULT_TIER = "2K"


def _seedream_family_label(family):
    return {"pro": "5.0 Pro", "flash": "5.0 Flash", "lite": "5.0 Lite"}.get(family, family)


def _seedream_parse_pixels(raw):
    normalized = (raw or "").strip().lower().replace("×", "x").replace("X", "x")
    parts = normalized.split("x")
    if len(parts) != 2:
        return 0, 0, False
    try:
        return int(parts[0].strip()), int(parts[1].strip()), True
    except ValueError:
        return 0, 0, False


def _seedream_megapixels(pixels):
    return f"{pixels / 10000:.0f} 万像素"


def _seedream_validate_pixels(rule, label, width, height):
    if width <= 0 or height <= 0:
        raise ValueError(f"Seedream {label} 的宽和高要填正整数像素，例如 {rule['minExample']}")
    ratio = width / height
    if ratio < 1.0 / 16 or ratio > 16.0:
        raise ValueError(f"Seedream {label} 支持最宽 16:1、最窄 1:16 的图片，{width}x{height} 超出这个范围")
    pixels = width * height
    if pixels < rule["minPixels"]:
        raise ValueError(f"Seedream {label} 的图片至少要 {rule['minExample']}（{_seedream_megapixels(rule['minPixels'])}），{width}x{height} 只有 {_seedream_megapixels(pixels)}")
    if pixels > rule["maxPixels"]:
        raise ValueError(f"Seedream {label} 的图片最多 {rule['maxExample']}（{_seedream_megapixels(rule['maxPixels'])}），{width}x{height} 有 {_seedream_megapixels(pixels)}")


def resolve_seedream_size(family, raw, layers):
    size = (raw or "").strip()
    if size == "" or size == "1:1":
        size = _SEEDREAM_DEFAULT_TIER
    if size.lower() in _SEEDREAM_RATIO_SIZES:
        pixels = _SEEDREAM_RATIO_SIZES[size.lower()]
        if layers:
            return _SEEDREAM_DEFAULT_TIER
        rule = _SEEDREAM_RULES.get(family)
        if rule is not None:
            width, height, _ = _seedream_parse_pixels(pixels)
            _seedream_validate_pixels(rule, _seedream_family_label(family), width, height)
        return pixels
    if size.lower() == "auto":
        if family in _SEEDREAM_RULES and not layers:
            return _SEEDREAM_DEFAULT_TIER
        return "auto"
    rule = _SEEDREAM_RULES.get(family)
    if rule is None:
        return size
    label = _seedream_family_label(family)
    tier = size.upper()
    if tier in rule["tiers"]:
        return tier
    if layers:
        raise ValueError(f"Seedream {label} 的图层拆分不支持 {size}，请改选 {'、'.join(rule['tiers'])} 档位，或选「跟随原图」")
    if tier in ("1K", "1.5K", "2K", "3K", "4K"):
        raise ValueError(f"Seedream {label} 没有 {size} 档位，请改选 {'、'.join(rule['tiers'])}，或直接填宽x高像素（例如 {rule['minExample']}）")
    width, height, ok = _seedream_parse_pixels(size)
    if not ok:
        raise ValueError(f"Seedream {label} 看不懂尺寸 {size}，请填 {'、'.join(rule['tiers'])} 档位、16:9 这类画布比例，或宽x高像素（例如 {rule['minExample']}）")
    _seedream_validate_pixels(rule, label, width, height)
    return f"{width}x{height}"
