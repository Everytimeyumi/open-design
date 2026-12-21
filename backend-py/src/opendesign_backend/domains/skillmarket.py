"""skills/market 只读域：市场列表/详情投影 + skillhub 客户端信封与 builtin 合并序。"""
import base64
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx

from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from .skills import _RELEASE_SPEC, _project, _visible_skill, local_user_id

ASSETS = Path(__file__).parent / "assets"
SKILLS_SH_URL = "https://www.skills.sh"
OUTBOUND_UA = "OpenDesign/1.0"
RESOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
PUBLIC_REPO = re.compile(r"^[0-9A-Za-z_.-]+/[0-9A-Za-z_.-]+$")
KNOWN_REQUIREMENTS = {"opendesign.canvas", "model.image", "model.video", "model.audio"}


class HubError(Exception):
    def __init__(self, status, reason, message, retry_after=""):
        super().__init__(message or reason)
        self.status = status
        self.reason = reason
        self.message = message
        self.retry_after = retry_after


def hub_error_response(e: HubError):
    from ..kernel.errors import hub_failure
    return hub_failure(e.status, e.message or e.reason, e.reason, e.retry_after)


def _hub_base():
    base = os.environ.get("OPENDESIGN_SKILLHUB_URL", "").strip().rstrip("/")
    if not base:
        raise AppError(503, "技能市场尚未配置 HTTPS 服务地址", reason="market_not_configured")
    parsed = urlparse(base)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.scheme != "https"):
        raise AppError(500, "技能市场地址必须使用安全的 HTTPS 链接", reason="market_not_configured")
    return base


def _hub_get(route):
    base = _hub_base()
    target = base + "/" + route.lstrip("/")
    try:
        with httpx.Client(timeout=45, trust_env=False) as client:
            res = client.get(target, headers={"Content-Type": "application/json"})
    except httpx.HTTPError as e:
        raise HubError(503, "market_unavailable", "技能市场暂时无法连接，请稍后重试") from e
    try:
        envelope = json.loads(res.content[:2 << 20])
    except (json.JSONDecodeError, ValueError) as e:
        raise HubError(502, "market_unreadable", "技能市场返回内容无法读取") from e
    if not isinstance(envelope, dict):
        raise HubError(502, "market_unreadable", "技能市场返回内容无法读取")
    if res.status_code < 200 or res.status_code >= 300 or not envelope.get("success"):
        reason = envelope.get("reason") or (envelope.get("error") or {}).get("code") or ""
        message = envelope.get("message") or (envelope.get("error") or {}).get("message") or ""
        if not reason:
            reason = "market_request_failed"
        raise HubError(res.status_code, reason, message, res.headers.get("Retry-After", ""))
    return envelope.get("data")


def _hub_url(route):
    base = _hub_base()
    parsed_base = urlparse(base)
    target = urlparse(route)
    if ".." in target.path or "\\" in target.path:
        raise HubError(502, "market_request_failed", "技能市场路径无效")
    if target.scheme or target.netloc:
        if target.scheme != parsed_base.scheme or target.netloc != parsed_base.netloc:
            raise HubError(502, "market_request_failed", "技能市场地址不受信任")
        if not target.path.startswith(parsed_base.path + "/"):
            raise HubError(502, "market_request_failed", "技能市场路径不受信任")
        return route
    path = target.path
    if path.startswith(parsed_base.path + "/"):
        joined = path
    else:
        joined = parsed_base.path + "/" + path.lstrip("/")
    result = parsed_base._replace(path=joined, query=target.query, fragment="")
    return result.geturl()


def _decode_envelope(res):
    try:
        envelope = json.loads(res.content[:2 << 20])
    except (json.JSONDecodeError, ValueError) as e:
        raise HubError(502, "market_unreadable", "技能市场返回内容无法读取") from e
    if not isinstance(envelope, dict):
        raise HubError(502, "market_unreadable", "技能市场返回内容无法读取")
    if res.status_code < 200 or res.status_code >= 300 or not envelope.get("success"):
        reason = envelope.get("reason") or (envelope.get("error") or {}).get("code") or ""
        message = envelope.get("message") or (envelope.get("error") or {}).get("message") or ""
        if not reason:
            reason = "market_request_failed"
        raise HubError(res.status_code, reason, message, res.headers.get("Retry-After", ""))
    return envelope.get("data")


def _hub_request(method, route, token="", key="", content_type="", body=None):
    target = _hub_url(route)
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if content_type:
        headers["Content-Type"] = content_type
    if key:
        headers["Idempotency-Key"] = key
    try:
        with httpx.Client(timeout=45, trust_env=False, follow_redirects=False) as client:
            res = client.request(method, target, headers=headers, content=body)
    except httpx.HTTPError as e:
        raise HubError(503, "market_unavailable", "技能市场暂时无法连接，请稍后重试") from e
    return res


def _hub_json(method, route, token="", key="", input_value=None):
    body = None
    if input_value is not None:
        body = json.dumps(input_value, ensure_ascii=False).encode("utf-8")
    res = _hub_request(method, route, token, key, "application/json", body)
    return _decode_envelope(res)


def _hub_archive(route, token=""):
    res = _hub_request("GET", route, token, "", "", None)
    if res.status_code != 200:
        _decode_envelope(res)
        raise HubError(res.status_code, "market_request_failed", "技能市场返回内容无法读取")
    data = res.content[:MAX_ARCHIVE_BYTES + 1]
    if len(data) > MAX_ARCHIVE_BYTES:
        raise HubError(502, "market_request_failed", "技能下载包超过100MiB")
    return data


def _hub_upload(route, token, file_bytes, revision):
    target = _hub_url(route)
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with httpx.Client(timeout=45, trust_env=False, follow_redirects=False) as client:
            res = client.post(target, headers=headers,
                              files={"file": ("skill.zip", file_bytes, "application/zip")},
                              data={"revision": str(revision)})
    except httpx.HTTPError as e:
        raise HubError(503, "market_unavailable", "技能市场暂时无法连接，请稍后重试") from e
    return _decode_envelope(res)


MAX_ARCHIVE_BYTES = 100 << 20


def _release_from_raw(raw):
    if not isinstance(raw, dict):
        raise AppError(500, "系统处理失败，请稍后重试")
    return _project(raw, _RELEASE_SPEC)


def _release_items(value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise AppError(500, "系统处理失败，请稍后重试")
    return [_release_from_raw(item) for item in value]


def _search_items(value):
    if value is None:
        return None
    if not isinstance(value, list):
        raise AppError(500, "系统处理失败，请稍后重试")
    return [_search_item(item) for item in value]


def parse_market_int(raw, default):
    if raw is None:
        return default
    if not re.fullmatch(r"[+-]?\d+", raw):
        return 0
    return int(raw)


def _builtin_default_added_ids():
    return json.loads((ASSETS / "builtin_default_added.json").read_text(encoding="utf-8"))


def _builtin_releases(conn, data_dir):
    releases = []
    versions = {}
    for skill_id in _builtin_default_added_ids():
        row = conn.execute(
            "SELECT id, name, description, version_label, current_version_id, author_name, updated_at"
            " FROM skills WHERE id = ? AND status = 1", (skill_id,)).fetchone()
        if row is None or not row[4]:
            continue
        version = conn.execute(
            "SELECT id, content_hash, package_key FROM skill_versions WHERE id = ?", (row[4],)).fetchone()
        if version is None:
            continue
        files = conn.execute(
            "SELECT path, sha256, size, mime_type FROM skill_files WHERE skill_version_id = ? ORDER BY path ASC",
            (version[0],)).fetchall()
        if not files:
            continue
        archive = Path(data_dir) / "skill-packages" / version[2]
        try:
            archive_bytes = archive.read_bytes()
        except OSError:
            continue
        if not archive_bytes:
            continue
        version_label = (row[3] or "").strip() or "1.0.0"
        author = (row[5] or "").strip() or "OpenDesign 官方"
        published = parse_ts(row[6]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        release = {
            "skillId": row[0], "name": row[1], "description": row[2], "license": "CC0-1.0",
            "sourceUrl": "", "versionLabel": version_label,
            "requirements": [], "showcase": [],
            "releaseId": row[0] + "-" + version_label, "author": author,
            "contentHash": version[1], "archiveSha256": hashlib.sha256(archive_bytes).hexdigest(),
            "archiveBytes": len(archive_bytes),
            "files": [{"path": f[0], "sha256": f[1], "size": f[2], "mimeType": f[3]} for f in files],
            "downloadUrl": "", "publishedAt": published,
        }
        releases.append(release)
        versions[release["skillId"]] = version[0]
    return releases, versions


def _matching_builtins(conn, data_dir, query):
    releases, _ = _builtin_releases(conn, data_dir)
    q = (query or "").strip().lower()
    if not q:
        return releases
    return [r for r in releases
            if q in (r["name"] + " " + r["description"] + " " + r["author"] + " " + r["skillId"]).lower()]


def _find_builtin(conn, data_dir, skill_id, release_id):
    if skill_id not in _builtin_default_added_ids():
        return None
    releases, _ = _builtin_releases(conn, data_dir)
    for release in releases:
        if release["skillId"] == skill_id and release_id in (release["releaseId"], release["versionLabel"]):
            return release
    return None


def _client_compatible(current, minimum):
    minimum = (minimum or "").strip()
    if not minimum:
        return True

    def parse(value):
        parts = value.strip().lstrip("v").split(".")
        if len(parts) != 3:
            return None
        numbers = []
        for part in parts:
            if not re.fullmatch(r"[+-]?\d+", part):
                return None
            number = int(part)
            if number < 0:
                return None
            numbers.append(number)
        return numbers

    current_parts = current.split("-", 1)
    a = parse(current_parts[0])
    b = parse(minimum)
    if a is None or b is None:
        return False
    for x, y in zip(a, b):
        if x != y:
            return x > y
    return len(current_parts) == 1


def _populate_compatibility(release):
    reasons = []
    status = "supported"
    existing = release.get("compatibility")
    if existing is not None:
        if existing.get("status"):
            status = existing["status"]
        reasons.extend(existing.get("reasons") or [])
    for required in release.get("requirements") or []:
        if required not in KNOWN_REQUIREMENTS:
            status = "unsupported"
            reason = "当前工作区尚未验证技能要求的能力：" + required
            if reason not in reasons:
                reasons.append(reason)
    current = os.environ.get("CANVAS_BUILD_VERSION", "dev")
    if not _client_compatible(current, release.get("minClientVersion", "")):
        status = "unsupported"
        reason = "请先更新 OpenDesign，再安装这个技能"
        if reason not in reasons:
            reasons.append(reason)
    if status == "unsupported" or reasons or existing is not None:
        release["compatibility"] = {"status": status, "reasons": reasons}
    return release


def _verify_release(release):
    raw = os.environ.get("OPENDESIGN_SKILLHUB_TRUSTED_KEYS", "")
    if raw == "":
        if os.environ.get("OPENDESIGN_SKILLHUB_REQUIRE_SIGNATURE") == "true":
            raise AppError(500, "系统处理失败，请稍后重试")
        return
    try:
        keys = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AppError(500, "系统处理失败，请稍后重试") from e
    if not isinstance(keys, dict) or not keys:
        raise AppError(500, "系统处理失败，请稍后重试")
    attestation = release.get("attestation")
    if not attestation or attestation.get("algorithm") != "Ed25519":
        raise AppError(500, "系统处理失败，请稍后重试")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        public = base64.b64decode(keys.get(attestation.get("keyId"), ""), validate=True)
        key = Ed25519PublicKey.from_public_bytes(public)
        payload = base64.b64decode(attestation.get("payload", ""), validate=True)
        signature = base64.b64decode(attestation.get("signature", ""), validate=True)
        key.verify(signature, payload)
    except (ValueError, InvalidSignature, TypeError) as e:
        raise AppError(500, "系统处理失败，请稍后重试") from e
    try:
        signed = json.loads(payload)
    except json.JSONDecodeError as e:
        raise AppError(500, "系统处理失败，请稍后重试") from e
    if not isinstance(signed, dict) or signed.get("attestation") is not None:
        raise AppError(500, "系统处理失败，请稍后重试")
    actual = {k: v for k, v in release.items() if k not in ("attestation", "compatibility")}
    signed = {k: v for k, v in signed.items() if k != "compatibility"}
    if _project(signed, _RELEASE_SPEC) != _project(actual, _RELEASE_SPEC):
        raise AppError(500, "系统处理失败，请稍后重试")


def market_catalog(conn, data_dir, query, page, size):
    if page < 1:
        page = 1
    if size < 1 or size > 100:
        size = 20
    builtins = _matching_builtins(conn, data_dir, query)
    params = urlencode({"q": query, "page": page, "pageSize": size})
    try:
        raw = _hub_get("catalog?" + params)
    except HubError as e:
        if not builtins:
            raise
        if page == 1:
            return {"items": builtins, "total": len(builtins), "page": page, "pageSize": size}
        raise
    if not isinstance(raw, dict):
        raise AppError(500, "系统处理失败，请稍后重试")
    result = {
        "items": _release_items(raw.get("items")),
        "total": raw.get("total") or 0,
        "page": raw.get("page") or 0,
        "pageSize": raw.get("pageSize") or 0,
    }
    if not builtins:
        return result
    builtin_ids = {r["skillId"] for r in builtins}
    source_items = result["items"] or []
    filtered = [item for item in source_items if item["skillId"] not in builtin_ids]
    removed = len(source_items) - len(filtered)
    if page == 1:
        combined = builtins + filtered
        if size > 0 and len(combined) > size:
            combined = combined[:size]
        result["items"] = combined
    else:
        result["items"] = filtered
    result["total"] = result["total"] - removed + len(builtins)
    return result


_SEARCH_ITEM_SPEC = [
    ("kind", "str", False), ("skillId", "str", False), ("releaseId", "str", False),
    ("versionLabel", "str", False), ("name", "str", False), ("description", "str", False),
    ("author", "str", False), ("license", "str", False), ("sourceUrl", "str", False),
    ("requirements", "slice", False), ("verification", "str", False),
]


def _search_item(raw):
    item = _project(raw, _SEARCH_ITEM_SPEC)
    compatibility = raw.get("compatibility")
    item["compatibility"] = {
        "status": (compatibility or {}).get("status", ""),
        "reasons": (compatibility or {}).get("reasons"),
    }
    return item


def _builtin_search_item(release):
    return {
        "kind": "skill", "skillId": release["skillId"], "releaseId": release["releaseId"],
        "versionLabel": release["versionLabel"], "name": release["name"],
        "description": release["description"], "author": release["author"],
        "license": release["license"], "sourceUrl": release["sourceUrl"],
        "requirements": release["requirements"],
        "compatibility": {"status": "supported", "reasons": []},
        "verification": "unverified",
    }


def market_search(conn, data_dir, query, page, page_size):
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 20
    builtins = _matching_builtins(conn, data_dir, query)
    params = urlencode({"q": query, "page": page, "pageSize": page_size,
                        "target": "opendesign", "capability": "opendesign.canvas"})
    try:
        raw = _hub_get("search?" + params)
    except HubError as e:
        if not builtins:
            raise
        if page == 1:
            items = [_builtin_search_item(r) for r in builtins]
            return {"items": items, "total": len(items), "page": page, "pageSize": page_size, "target": "opendesign"}
        raise
    if not isinstance(raw, dict):
        raise AppError(500, "系统处理失败，请稍后重试")
    result = {
        "items": _search_items(raw.get("items")),
        "total": raw.get("total") or 0,
        "page": raw.get("page") or 0,
        "pageSize": raw.get("pageSize") or 0,
        "target": raw.get("target") or "",
    }
    if not builtins:
        return result
    builtin_items = [_builtin_search_item(r) for r in builtins]
    builtin_ids = {r["skillId"] for r in builtins}
    source_items = result["items"] or []
    filtered = [item for item in source_items if item["skillId"] not in builtin_ids]
    removed = len(source_items) - len(filtered)
    if page == 1:
        combined = builtin_items + filtered
        if len(combined) > page_size:
            combined = combined[:page_size]
        result["items"] = combined
    else:
        result["items"] = filtered
    result["total"] = result["total"] - removed + len(builtin_items)
    return result


def market_release(conn, data_dir, skill_id, release_id):
    if not RESOURCE_ID.match(skill_id) or not RESOURCE_ID.match(release_id):
        raise AppError(400, "技能版本地址无效")
    builtin = _find_builtin(conn, data_dir, skill_id, release_id)
    if builtin is not None:
        return _populate_compatibility(builtin)
    raw = _hub_get(f"skills/{skill_id}/releases/{release_id}")
    release = _release_from_raw(raw)
    if release["skillId"] != skill_id or release["releaseId"] != release_id:
        raise AppError(400, "技能市场返回了其他版本")
    _verify_release(release)
    return _populate_compatibility(release)


def market_versions(conn, skill_id):
    user_id = local_user_id(conn)
    if not user_id:
        raise AppError(401, "本地工作区尚未初始化")
    skill = _visible_skill(conn, user_id, skill_id)
    if skill["owner_id"] != user_id:
        raise AppError(403, "只能管理自己的技能版本")
    rows = conn.execute(
        "SELECT id, skill_id, version_label, content_hash, entry_path, package_key,"
        " file_count, total_bytes, source_commit, created_at FROM skill_versions"
        " WHERE skill_id = ? ORDER BY created_at DESC", (skill_id,)).fetchall()
    if not rows:
        return None
    return [
        {"id": r[0], "skillId": r[1], "versionLabel": r[2], "contentHash": r[3], "entryPath": r[4],
         "packageKey": r[5], "fileCount": r[6], "totalBytes": r[7], "sourceCommit": r[8],
         "createdAt": format_ts(parse_ts(r[9]))}
        for r in rows
    ]


# ---- 公共目录（skills.sh）：代理只认 HTTP(S)_PROXY + NO_PROXY，忽略 ALL_PROXY。
_popular_lock = threading.Lock()
_popular_cache = {"list": None, "at": 0.0, "fallback": False}
_about_lock = threading.Lock()
_about_cache = {"m": {}, "loaded": False}


def _proxy_for(url):
    parsed = urlparse(url)
    host = parsed.hostname or ""
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    for entry in no_proxy.split(","):
        entry = entry.strip().lstrip(".")
        if entry and (host == entry or host.endswith("." + entry) or entry == "*"):
            return None
    key = "HTTPS_PROXY" if parsed.scheme == "https" else "HTTP_PROXY"
    return os.environ.get(key) or os.environ.get(key.lower()) or None


def _skills_sh_bytes(url, accept, limit):
    with httpx.Client(timeout=8, trust_env=False, proxy=_proxy_for(url),
                      headers={"User-Agent": OUTBOUND_UA}) as client:
        res = client.get(url, headers={"Accept": accept})
    if res.status_code < 200 or res.status_code >= 300:
        raise OSError(f"skills.sh HTTP {res.status_code}")
    return res.content[:limit]


def _snapshot_entries():
    raw = json.loads((ASSETS / "market_skills.json").read_text(encoding="utf-8"))
    return [e for e in raw
            if PUBLIC_REPO.match(e.get("source", "")) and (e.get("skillId") or "").strip()]


def _filter_entries(entries):
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError("skills.sh entry is not an object")
    return [e for e in entries
            if PUBLIC_REPO.match(e.get("source", "")) and (e.get("skillId") or "").strip()]


def _unescape_go(body: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(body):
        if body[i:i + 2] == b"\\\\":
            out += b"\\"
            i += 2
        elif body[i:i + 2] == b'\\"':
            out += b'"'
            i += 2
        else:
            out.append(body[i])
            i += 1
    return bytes(out)


def _fetch_popular():
    body = _skills_sh_bytes(SKILLS_SH_URL.rstrip("/") + "/", "text/html", 8 << 20)
    key = b'initialSkills\\":'
    idx = body.find(key)
    if idx < 0:
        raise OSError("skills.sh page has no initialSkills list")
    unescaped = _unescape_go(body[idx + len(key):])
    decoder = json.JSONDecoder()
    entries, _ = decoder.raw_decode(unescaped.decode("utf-8", "replace"))
    if not isinstance(entries, list):
        raise ValueError("skills.sh popular list is not an array")
    return _filter_entries(entries)


def _search_skills_sh(query):
    endpoint = SKILLS_SH_URL.rstrip("/") + "/api/search?" + urlencode({"q": query, "limit": "40"})
    body = _skills_sh_bytes(endpoint, "application/json", 2 << 20)
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("skills.sh search payload is not an object")
    skills = payload.get("skills")
    if skills is not None and not isinstance(skills, list):
        raise ValueError("skills.sh search skills is not an array")
    return _filter_entries(skills or [])


def _popular_public_skills(data_dir):
    with _popular_lock:
        if _popular_cache["list"] and time.time() - _popular_cache["at"] < 6 * 3600:
            return list(_popular_cache["list"]), _popular_cache["fallback"]
        cache_file = Path(data_dir) / "skill-market" / "skills-sh-popular.json" if data_dir else None
        try:
            entries = _fetch_popular()
        except (OSError, httpx.HTTPError, ValueError):
            entries = []
        if entries:
            _popular_cache.update(list=entries, at=time.time(), fallback=False)
            if cache_file is not None:
                try:
                    cache_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
                    cache_file.chmod(0o600)
                except OSError:
                    pass
            return list(entries), False
        entries = []
        if cache_file is not None:
            try:
                entries = json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entries = []
        if not entries:
            entries = _snapshot_entries()
        _popular_cache.update(list=entries, at=time.time() - 6 * 3600 + 300, fallback=True)
        return list(entries), True


def _cached_about(data_dir):
    with _about_lock:
        if not _about_cache["loaded"]:
            _about_cache["loaded"] = True
            cache_file = Path(data_dir) / "skill-market" / "skills-sh-about.json" if data_dir else None
            if cache_file is not None:
                try:
                    _about_cache["m"] = json.loads(cache_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
        return dict(_about_cache["m"])


def market_public_search(data_dir, query):
    q = (query or "").strip().lower()
    popular, popular_fallback = _popular_public_skills(data_dir)
    entries = [e for e in popular
               if not q or q in (e.get("name", "") + " " + e.get("source", "") + " " + e.get("skillId", "")).lower()]
    if not q:
        per_repo = {}
        capped = []
        for e in entries:
            per_repo[e["source"]] = per_repo.get(e["source"], 0) + 1
            if per_repo[e["source"]] <= 4:
                capped.append(e)
        entries = capped
    search_failed = False
    if len(q) >= 2:
        try:
            found = _search_skills_sh(q)
        except (OSError, httpx.HTTPError, ValueError):
            search_failed = True
        else:
            seen = {(e["source"], e["skillId"]) for e in entries}
            for f in found:
                if (f["source"], f["skillId"]) not in seen:
                    entries.append(f)
    used_fallback = popular_fallback or search_failed
    if not entries and used_fallback:
        per_repo = {}
        for e in _snapshot_entries():
            per_repo[e["source"]] = per_repo.get(e["source"], 0) + 1
            if per_repo[e["source"]] <= 4:
                entries.append(e)
    entries = entries[:60]
    about = _cached_about(data_dir)
    items = []
    for e in entries:
        entry_id = e["source"] + "/" + e["skillId"]
        name = (e.get("name") or "").strip() or e["skillId"]
        item = {"id": entry_id, "source": e["source"], "skillId": e["skillId"], "name": name,
                "installs": e.get("installs") or 0}
        if e.get("isOfficial"):
            item["isOfficial"] = True
        if about.get(entry_id):
            item["description"] = about[entry_id]
        item["sourceUrl"] = "https://github.com/" + e["source"]
        items.append(item)
    result = {"items": items, "total": len(items)}
    if used_fallback:
        result["fallback"] = True
        result["notice"] = "无法连接公共技能目录，当前展示内置热门技能快照。"
    return result


# ---- 写路径 ----

_META_DESC = re.compile(rb'<meta\s+name="description"\s+content="([^"]*)"')


def _file_chunk(file, data, offset, limit):
    from .skill.archive import safe_file_path
    if not safe_file_path(file["path"]) or offset < 0 or limit < 0 or limit > (64 << 10) or (0 < limit < 4):
        raise HubError(400, "invalid_file_range", "文件路径或读取范围无效")
    if limit == 0:
        limit = 32 << 10
    if file["size"] < 0 or file["size"] > (200 << 20):
        raise HubError(502, "file_integrity", "文件大小无效")
    if len(data) != file["size"] or hashlib.sha256(data).hexdigest() != file["sha256"]:
        raise HubError(502, "file_integrity", "文件内容与发布版本不符")
    try:
        data.decode("utf-8")
        text = True
    except UnicodeError:
        text = False

    def rune_start(byte):
        return (byte & 0xC0) != 0x80

    if offset > len(data) or (text and offset < len(data) and not rune_start(data[offset])):
        raise HubError(400, "invalid_file_range", "文件读取起点无效")
    end = min(offset + limit, len(data))
    if text:
        while end < len(data) and not rune_start(data[end]):
            end -= 1
    chunk = {"file": file, "encoding": "utf-8", "content": data[offset:end].decode("utf-8", "replace"),
             "offset": offset, "nextOffset": end, "eof": end == len(data)}
    if not text:
        chunk["encoding"] = "base64"
        chunk["content"] = base64.b64encode(data[offset:end]).decode("ascii")
    return chunk


def market_file(conn, data_dir, skill_id, release_id, name, offset, limit):
    from .skill import packages as skill_packages
    builtin = _find_builtin(conn, data_dir, skill_id, release_id)
    if builtin is not None:
        version_id = None
        row = conn.execute("SELECT current_version_id FROM skills WHERE id=? AND status=1", (skill_id,)).fetchone()
        if row:
            version_id = row[0]
        version = skill_packages._skill_version(conn, version_id)
        file = next((f for f in builtin["files"] if f["path"] == name), None)
        if file is None:
            raise HubError(404, "not_found", "文件不在此发布版本清单中")
        data = skill_packages._read_archive_entry(data_dir, version["package_key"], name)
        return _file_chunk(file, data, offset, limit)
    if not RESOURCE_ID.match(skill_id) or not RESOURCE_ID.match(release_id):
        raise HubError(400, "invalid_file_range", "文件路径或读取范围无效")
    release = _release_from_raw(_hub_get(f"skills/{skill_id}/releases/{release_id}"))
    file = next((f for f in release["files"] or [] if f["path"] == name), None)
    if file is None:
        raise HubError(404, "not_found", "文件不在此发布版本清单中")
    from urllib.parse import quote
    res = _hub_request("GET", f"skills/{skill_id}/releases/{release_id}/file?path={quote(name)}")
    if res.status_code != 200:
        _decode_envelope(res)
        raise HubError(res.status_code, "market_request_failed", "技能市场返回内容无法读取")
    data = res.content[:file["size"] + 1]
    return _file_chunk(file, data, offset, limit)


def market_public_about(data_dir, ids):
    import html
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import quote
    have = _cached_about(data_dir)
    out = {}
    targets = []
    for raw_id in ids or []:
        entry_id = (raw_id or "").strip()
        if entry_id in have:
            out[entry_id] = have[entry_id]
            continue
        last_slash = entry_id.rfind("/")
        if entry_id.count("/") != 2 or last_slash <= 0 or not PUBLIC_REPO.match(entry_id[:last_slash]):
            continue
        targets.append((entry_id, last_slash))

    def fetch(item):
        entry_id, last_slash = item
        page_url = SKILLS_SH_URL.rstrip("/") + "/" + entry_id[:last_slash + 1] + quote(entry_id[last_slash + 1:])
        try:
            body = _skills_sh_bytes(page_url, "text/html", 4 << 20)
        except (OSError, httpx.HTTPError):
            return None
        match = _META_DESC.search(body)
        if not match:
            return None
        return entry_id, html.unescape(match.group(1).decode("utf-8", "replace")).strip()

    with ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(fetch, targets):
            if result:
                out[result[0]] = result[1]
    cache_file = Path(data_dir) / "skill-market" / "skills-sh-about.json" if data_dir else None
    changed = False
    with _about_lock:
        for entry_id, desc in out.items():
            if entry_id not in _about_cache["m"]:
                _about_cache["m"][entry_id] = desc
                changed = True
        if changed and cache_file is not None:
            try:
                cache_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(_about_cache["m"], ensure_ascii=False), encoding="utf-8")
                cache_file.chmod(0o600)
            except OSError:
                pass
    return out


def check_market_requirements(requirements):
    for required in requirements or []:
        if required not in KNOWN_REQUIREMENTS:
            raise AppError(400, "当前工作区尚未验证技能要求的能力：" + required)


def _market_skill(conn, user_id, market_id):
    row = conn.execute(
        "SELECT id, content_hash, source_commit, source_type FROM skills"
        " WHERE owner_id=? AND source_type='market' AND source_ref=? AND status=1 LIMIT 1",
        (user_id, market_id)).fetchone()
    if row is None:
        return None
    return {"id": row[0], "content_hash": row[1], "source_commit": row[2], "source_type": row[3]}


def install_market(conn, data_dir, user_id, skill_id, release_id):
    from . import skills as skills_domain
    from .skill import archive as skill_archive
    if _find_builtin(conn, data_dir, skill_id, release_id) is not None:
        return skills_domain.set_skill_added(conn, user_id, skill_id, True)
    release = market_release(conn, data_dir, skill_id, release_id)
    check_market_requirements(release.get("requirements"))
    current = os.environ.get("CANVAS_BUILD_VERSION", "dev")
    if not _client_compatible(current, release.get("minClientVersion", "")):
        raise AppError(400, "请先更新 OpenDesign，再安装这个技能")
    data = _hub_archive(release["downloadUrl"])
    if hashlib.sha256(data).hexdigest() != release["archiveSha256"] or len(data) != release["archiveBytes"]:
        raise AppError(409, "下载包校验失败，原有技能未改变")
    archive = skill_archive.archive_from_zip(data, "")
    if archive["content_hash"] != release["contentHash"] or len(archive["files"]) != len(release["files"] or []):
        raise AppError(409, "技能内容与发布版本不一致")
    seen = set()
    for file in release["files"] or []:
        content = archive["files"].get(file["path"])
        if (content is None or file["path"] in seen or len(content) != file["size"]
                or hashlib.sha256(content).hexdigest() != file["sha256"]):
            raise AppError(409, "技能文件清单校验失败")
        seen.add(file["path"])
    old = _market_skill(conn, user_id, skill_id)
    archive["metadata"]["version"] = release["versionLabel"]
    archive["metadata"]["market_release"] = release
    if old is None:
        source_url = release.get("sourceUrl") or (_hub_base() + "/skills/" + skill_id)
        return skills_domain.create_skill_from_archive(
            conn, data_dir, user_id, archive,
            {"name": release["name"], "description": release["description"], "isPrivate": True},
            "market", source_url, skill_id, "", release_id, False)
    if old["content_hash"] == release["contentHash"] and old["source_commit"] == release_id:
        return skills_domain.skill_detail(conn, old["id"])
    if old["source_type"] != "market":
        raise AppError(409, "本地修改已保留为草稿，请安装为新技能")
    skill = skills_domain._visible_skill(conn, user_id, old["id"])
    skill["instruction"] = archive["files"]["SKILL.md"].decode("utf-8", "replace")
    skills_domain.add_skill_archive_version(conn, data_dir, skill, archive, "market",
                                            release.get("sourceUrl", ""), skill_id, "", release_id, False)
    return skills_domain.skill_detail(conn, old["id"])


def fork_market(conn, data_dir, user_id, skill_id):
    from . import skills as skills_domain
    from .skill import archive as skill_archive

    from .skill import packages as skill_packages
    source = skills_domain._visible_skill(conn, user_id, skill_id)
    bundle = skill_packages.skill_package_bundle(conn, data_dir, user_id, skill_id)
    files = {f["path"]: base64.b64decode(f["contentBase64"]) for f in bundle["files"]}
    archive = skill_archive.finalize_skill_archive(files, skill_archive.parse_skill_markdown(files["SKILL.md"]))
    archive["metadata"]["market_release"] = bundle.get("marketRelease")
    name = source["name"]
    if len(name) > 72:
        name = name[:72]
    return skills_domain.create_skill_from_archive(
        conn, data_dir, user_id, archive,
        {"name": name + " · 我的改写", "description": source["description"], "tag": source["tag"], "isPrivate": True},
        "markdown", source["source_url"], "", "", "", False)


def rollback_market(conn, data_dir, user_id, skill_id, version_id):
    from . import skills as skills_domain
    from .skill import packages as skill_packages
    skill = skills_domain._visible_skill(conn, user_id, skill_id)
    if skill["owner_id"] != user_id:
        raise AppError(403, "只能管理自己的技能版本")
    version = conn.execute("SELECT id, skill_id, content_hash, package_key, market_release_json"
                           " FROM skill_versions WHERE id=?", (version_id,)).fetchone()
    if version is None or version[1] != skill_id:
        raise AppError(400, "技能版本不存在")
    instruction = skill_packages._read_archive_entry(data_dir, version[3], "SKILL.md").decode("utf-8", "replace")
    name, description, source_url = skill["name"], skill["description"], skill["source_url"]
    if skill["source_type"] == "market":
        release = skills_domain._market_release(version[4])
        if release is not None:
            name, description, source_url = release["name"], release["description"], release["sourceUrl"]
    skills_domain.switch_skill_version(conn, user_id, skill_id, version_id, instruction, name, description, source_url)
    return skills_domain.skill_detail(conn, skill_id)