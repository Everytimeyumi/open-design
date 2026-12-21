"""外观域：外观配置的读路径投影。"""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from ..kernel.timestamps import ZERO_TIME, base36, format_ts, parse_ts

ASSETS = json.loads((Path(__file__).parent / "assets" / "appearance_catalog.json").read_text(encoding="utf-8"))
CONST = ASSETS["constants"]
SLOTS = [CONST["assetLogo"], CONST["assetDarkLogo"], CONST["assetVideo"], CONST["assetPoster"]]
SLOT_FIELD = {
    CONST["assetLogo"]: "logoResourceId",
    CONST["assetDarkLogo"]: "darkLogoResourceId",
    CONST["assetVideo"]: "authVideoResourceId",
    CONST["assetPoster"]: "authVideoPosterResourceId",
}
ALLOWED_MIME = {
    CONST["assetVideo"]: {"video/mp4", "video/webm"},
}
DEFAULT_MIME = {"image/png", "image/jpeg", "image/webp"}
BACKFILL = [
    ("switchChecked", "switchChecked", "primary"),
    ("switchCheckedHover", "switchCheckedHover", "primaryHover"),
    ("switchCheckedHandle", "switchCheckedHandle", "primaryForeground"),
    ("switchUnchecked", "switchUnchecked", "controlBorder"),
    ("switchUncheckedHover", "switchUncheckedHover", "controlActive"),
    ("switchUncheckedHandle", "switchUncheckedHandle", "selectedForeground"),
    ("dangerHover", "dangerHover", "danger"),
    ("dangerActive", "dangerActive", "danger"),
    ("dangerForeground", "dangerForeground", "primaryForeground"),
]


def _copy(value):
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _single_line(value):
    return value.replace("\r\n", " ").replace("\r", " ").strip()


def _normalize_mode(mode, fallback):
    for key, fb_key, derived in BACKFILL:
        if (mode.get(key) or "").strip():
            continue
        mode[key] = fallback.get(fb_key) or mode.get(derived) or ""
    for key, value in mode.items():
        if isinstance(value, str):
            mode[key] = value.strip().lower()


def normalize_skin_themes(themes):
    builtins = {s["id"]: s for s in ASSETS["skins"]}
    result = []
    for source in themes:
        skin = json.loads(json.dumps(source))
        skin["id"] = (skin.get("id") or "").strip().lower()
        skin["name"] = (skin.get("name") or "").strip()
        skin["description"] = (skin.get("description") or "").strip()
        skin["locked"] = skin["id"] == CONST["skinId"]
        fallback = builtins.get(skin["id"], {}).get("tokens", {})
        tokens = skin.setdefault("tokens", {})
        for mode in ("light", "dark"):
            _normalize_mode(tokens.setdefault(mode, {}), fallback.get(mode, {}))
        components = tokens.setdefault("components", {})
        components["shadowStyle"] = (components.get("shadowStyle") or "").strip().lower()
        result.append(skin)
    return result


def _default_setting():
    return json.loads(json.dumps(ASSETS["defaultSetting"]))


# 旧内置默认文档的完整规范签名；只匹配完整默认值，不按品牌名模糊替换自定义外观。
_LEGACY_BUILTIN_DEFAULT_SHA256 = "9e2c279e70b3c02b8795b9f186c11a16e7da11c7790d1daaec7e49fdbf22f939"


def _is_legacy_builtin_default(value):
    if not isinstance(value, dict):
        return False
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest() == _LEGACY_BUILTIN_DEFAULT_SHA256


def normalize_document(value):
    if _is_legacy_builtin_default(value):
        value = _default_setting()
    value["schemaVersion"] = CONST["schemaVersion"]
    value["brandName"] = (value.get("brandName") or "").strip() or CONST["brandName"]
    value["brandSlug"] = (value.get("brandSlug") or "").strip().lower() or CONST["brandSlug"]
    value["authHeroTitle"] = _copy(value.get("authHeroTitle") or "") or CONST["heroTitle"]
    value["authHeroDescription"] = _copy(value.get("authHeroDescription") or "")
    value["skinId"] = (value.get("skinId") or "").strip() or CONST["skinId"]
    if not value.get("skinThemes"):
        value["skinThemes"] = json.loads(json.dumps(ASSETS["skins"]))
    value["skinThemes"] = normalize_skin_themes(value["skinThemes"])
    for key in ("seoTitle", "seoKeywords", "footerCopyright", "icpFilingNumber"):
        value[key] = _single_line(value.get(key) or "")
    value["seoDescription"] = _copy(value.get("seoDescription") or "")
    return value


def _resource_available(conn, data_dir, slot, resource_id):
    row = conn.execute(
        "SELECT status, mime_type, kind, provider, object_key FROM resources WHERE id = ?",
        (resource_id,),
    ).fetchone()
    if row is None or row[0] != "ready":
        return False
    mime = (row[1] or "").split(";")[0].strip().lower()
    if mime not in ALLOWED_MIME.get(slot, DEFAULT_MIME):
        return False
    if slot == CONST["assetVideo"]:
        if row[2] != "video":
            return False
    elif row[2] != "image":
        return False
    if row[3] != "local":
        return True
    path = Path(data_dir) / "resources" / row[4]
    return path.is_file()


def _resolve_available(conn, data_dir, value):
    for slot in SLOTS:
        rid = value.get(SLOT_FIELD[slot]) or ""
        if rid and not _resource_available(conn, data_dir, slot, rid):
            value[SLOT_FIELD[slot]] = ""
    return value


def _active_skin(themes, skin_id):
    for skin in themes:
        if skin["id"] == skin_id:
            return skin
    for skin in ASSETS["skins"]:
        if skin["id"] == CONST["skinId"]:
            return skin
    return ASSETS["skins"][0]


def _asset_url(slot, revision):
    from urllib.parse import quote
    return f"/api/public/appearance/assets/{quote(slot, safe='')}?v={quote(revision, safe='')}"


def configured_resource(conn, slot):
    # 取原始配置（不做可用性解析）→ slot 对应 resourceId → 资源行 → 校验类型与就绪状态：
    # 未配置或资源缺失回 404，配置格式/文件类型/未就绪回 400。
    from ..kernel.errors import AppError
    from . import resources as resources_domain
    row = conn.execute("SELECT value_json FROM system_settings WHERE key = ?",
                       (CONST["settingKey"],)).fetchone()
    value = _default_setting()
    if row is not None:
        raw = (row[0] or "").strip()
        if raw:
            try:
                value.update(json.loads(raw))
            except json.JSONDecodeError:
                raise AppError(400, "外观配置格式无效")
    field = SLOT_FIELD.get(slot)
    rid = (value.get(field) or "") if field else ""
    if not rid:
        raise AppError(404, "未配置该外观资源")
    rrow = conn.execute(resources_domain._RESOURCE_SELECT + " WHERE id = ? ORDER BY id LIMIT 1",
                        (rid,)).fetchone()
    if rrow is None:
        raise AppError(404, "外观资源不存在")
    resource = resources_domain._resource_json(rrow)
    resource["_updated_raw"] = rrow[19]
    if resource["status"] != "ready":
        raise AppError(400, "外观资源尚未上传完成")
    mime = (resource["mimeType"] or "").split(";")[0].strip().lower()
    allowed = ALLOWED_MIME.get(slot, DEFAULT_MIME)
    if mime not in allowed:
        raise AppError(400, "外观资源文件类型不受支持")
    if slot == CONST["assetVideo"] and resource["kind"] != "video":
        raise AppError(400, "登录页品牌视频必须是视频资源")
    if slot != CONST["assetVideo"] and resource["kind"] != "image":
        raise AppError(400, "Logo 和视频封面必须是图片资源")
    return resource


def public(conn, data_dir):
    row = conn.execute(
        "SELECT value_json, updated_at FROM system_settings WHERE key = ?", (CONST["settingKey"],)
    ).fetchone()
    setting = None
    if row is None:
        value = _default_setting()
    else:
        setting = row
        value = _default_setting()
        raw = (row[0] or "").strip()
        if not raw:
            raise ValueError("外观配置格式无效")
        try:
            stored = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("外观配置格式无效")
        value.update(stored)
        value = normalize_document(value)
    value = _resolve_available(conn, data_dir, value)
    revision = "builtin"
    updated = ZERO_TIME
    if setting is not None:
        dt = parse_ts(setting[1])
        revision = base36(int(dt.timestamp() * 1_000_000_000))
        updated = format_ts(dt)
    logo_url = CONST["logoUrl"]
    dark_logo_url = CONST["darkLogoUrl"]
    video_url = CONST["videoUrl"]
    poster_url = CONST["posterUrl"]
    logo_configured = dark_configured = video_configured = poster_configured = False
    if value.get("logoResourceId") or value.get("darkLogoResourceId"):
        logo_configured = True
        logo_url = _asset_url(CONST["assetLogo"] if value.get("logoResourceId") else CONST["assetDarkLogo"], revision)
        if value.get("darkLogoResourceId"):
            dark_configured = True
            dark_logo_url = _asset_url(CONST["assetDarkLogo"], revision)
        else:
            dark_logo_url = logo_url
        if not value.get("logoResourceId"):
            logo_url = dark_logo_url
    if value.get("authVideoResourceId"):
        video_configured = True
        video_url = _asset_url(CONST["assetVideo"], revision)
        if not value.get("authVideoPosterResourceId"):
            poster_url = ""
    if value.get("authVideoPosterResourceId"):
        poster_configured = True
        poster_url = _asset_url(CONST["assetPoster"], revision)
    year = datetime.now().year
    return {
        "schemaVersion": CONST["schemaVersion"],
        "brandName": value["brandName"],
        "brandSlug": value["brandSlug"],
        "authHeroTitle": value["authHeroTitle"],
        "authHeroDescription": value["authHeroDescription"],
        "logoUrl": logo_url,
        "darkLogoUrl": dark_logo_url,
        "logoFrameEnabled": bool(value.get("logoFrameEnabled")),
        "authVideoUrl": video_url,
        "authVideoPosterUrl": poster_url,
        "authVideoAutoplay": bool(value.get("authVideoAutoplay")),
        "skinId": value["skinId"],
        "activeSkin": _active_skin(value["skinThemes"], value["skinId"]),
        "seoTitle": value.get("seoTitle") or value["brandName"],
        "seoDescription": value.get("seoDescription") or value["brandName"] + "，面向 AI 影视与短剧创作的工作台。",
        "seoKeywords": value.get("seoKeywords") or "",
        "footerCopyright": value.get("footerCopyright") or f"© {year} {value['brandName']}. All rights reserved.",
        "icpFilingEnabled": bool(value.get("icpFilingEnabled")) and bool(value.get("icpFilingNumber")),
        "icpFilingNumber": value.get("icpFilingNumber") or "",
        "logoConfigured": logo_configured,
        "darkLogoConfigured": dark_configured,
        "authVideoConfigured": video_configured,
        "authVideoPosterConfigured": poster_configured,
        "configured": setting is not None,
        "revision": revision,
        "updatedAt": updated,
    }