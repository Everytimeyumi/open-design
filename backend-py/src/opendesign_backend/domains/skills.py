"""skills 域：读投影 + 写路径（create/update/delete/install）+ 内置技能启动种子。"""
import base64
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from .prompts import local_user_id
from ..runtime.dbutil import _db_now, _new_id
from .skill import archive as skill_archive
CATEGORY_LABELS = [
    ("drama", "短剧影视"),
    ("ecommerce", "电商营销"),
    ("creative", "创意设计"),
    ("social", "社媒内容"),
    ("others", "其他"),
]
CATEGORY_VALUES = {value for value, _ in CATEGORY_LABELS}

SKILL_COLUMNS = [
    "id", "owner_id", "author_name", "author_avatar_url", "name", "description", "instruction",
    "current_version_id", "version_label", "content_hash", "file_count", "total_bytes",
    "source_type", "source_url", "source_ref", "source_subdir", "source_commit",
    "sync_status", "sync_error", "auto_update", "last_checked_at", "last_synced_at",
    "status", "source", "tag", "sort_weight", "is_private", "markdown_url",
    "showcase_media_json", "extra_info", "initial_like_count", "initial_added_count",
    "created_at", "updated_at",
]
_SELECT = "SELECT skills." + ", skills.".join(SKILL_COLUMNS) + " FROM skills"

_POSITIVE_INT = re.compile(r"^[+-]?\d+$")
DEFAULT_ADDED_SKILL_IDS = json.loads(
    (Path(__file__).parent / "assets" / "builtin_default_added.json").read_text(encoding="utf-8")
)


def ensure_default_added_builtin_skills(conn):
    """保留用户已有关系，只为默认清单补齐安装版本。"""
    workspace = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()
    if not workspace or not workspace[0]:
        return
    user_id = workspace[0]
    now = _db_now()
    for skill_id in DEFAULT_ADDED_SKILL_IDS:
        skill = conn.execute(
            "SELECT id, current_version_id FROM skills WHERE id = ? AND status = 1", (skill_id,)
        ).fetchone()
        if not skill or not (skill[1] or "").strip():
            continue
        state = conn.execute(
            "SELECT id, installed_version_id FROM user_skill_states WHERE user_id = ? AND skill_id = ?",
            (user_id, skill_id),
        ).fetchone()
        if state:
            if (state[1] or "") != skill[1]:
                conn.execute(
                    "UPDATE user_skill_states SET installed_version_id = ?, updated_at = ? WHERE id = ?",
                    (skill[1], now, state[0]),
                )
            continue
        market_fork = conn.execute(
            "SELECT 1 FROM skills WHERE owner_id = ? AND source_type = 'market' AND source_ref = ? AND status = 1",
            (user_id, skill_id),
        ).fetchone()
        conn.execute(
            "INSERT INTO user_skill_states (id,user_id,skill_id,installed_version_id,auto_update,added,liked,created_at,updated_at) "
            "VALUES (?, ?, ?, ?, 0, ?, 0, ?, ?)",
            (secrets.token_hex(16), user_id, skill_id, skill[1], 0 if market_fork else 1, now, now),
        )


BUILTIN_SKILL_SEED = json.loads(
    (Path(__file__).parent / "assets" / "builtin_skills.json").read_text(encoding="utf-8")
)
SKILL_STATUS_ENABLED = 1
SKILL_SOURCE_USER = 1
SKILL_SOURCE_BUILTIN = 3
SKILL_DISPLAY_NAMES_REPAIRED_KEY = "skills.display_names_repaired.v1"
LOCAL_SKILLS_DIRECTORY_KEY = "local_skills_directory"
_BUILTIN_UPSERT_COLUMNS = [
    "owner_id", "author_name", "author_avatar_url", "name", "description", "instruction",
    "status", "source", "tag", "sort_weight", "is_private", "markdown_url",
    "showcase_media_json", "extra_info", "initial_like_count", "initial_added_count",
    "created_at", "updated_at",
]


def _db_ts_millis(value):
    """毫秒时间戳落库后的文本形态：本地时区、小数秒去尾零、整秒不留小数。"""
    dt = datetime.fromtimestamp(value // 1000).astimezone() + timedelta(milliseconds=value % 1000)
    offset = dt.strftime("%z")
    text = f"{dt:%Y-%m-%d %H:%M:%S}"
    if dt.microsecond:
        text += "." + f"{dt.microsecond:06d}".rstrip("0")
    return f"{text}{offset[:3]}:{offset[3:]}"


def normalize_builtin_skill_files(skill_id, raw):
    if not raw:
        return None
    files = {}
    total = 0
    for raw_path, content in raw.items():
        try:
            clean = skill_archive.normalize_skill_path(raw_path)
        except AppError as error:
            raise RuntimeError(f"内置技能 {skill_id} 辅助文件无效: {raw_path!r}（{error}）") from error
        if clean != raw_path or clean == "SKILL.md":
            raise RuntimeError(f"内置技能 {skill_id} 辅助文件无效: {raw_path!r}")
        data = (content or "").encode("utf-8")
        if not data:
            raise RuntimeError(f"内置技能 {skill_id} 辅助文件内容无效: {raw_path!r}")
        total += len(data)
        if total > skill_archive.MAX_PACKAGE_BYTES:
            raise RuntimeError(
                f"内置技能 {skill_id} 辅助文件总大小超过上限 {skill_archive.MAX_PACKAGE_BYTES}")
        files[clean] = data
    return files


def builtin_skill_definitions():
    """校验内置技能预设并返回可落库行（启动种子的校验段）。"""
    if not isinstance(BUILTIN_SKILL_SEED, list) or not BUILTIN_SKILL_SEED:
        raise RuntimeError("内置技能不能为空")
    seen = set()
    rows = []
    for definition in BUILTIN_SKILL_SEED:
        skill_id = (definition.get("skill_id") or "").strip()
        owner_id = (definition.get("owner_uid") or "").strip()
        if not skill_id or len(skill_id) > 36 or not owner_id or len(owner_id) > 36:
            raise RuntimeError(f"内置技能 ID 或作者 ID 无效: {definition.get('skill_id')!r}")
        if skill_id in seen:
            raise RuntimeError(f"内置技能 ID 重复: {skill_id}")
        seen.add(skill_id)
        if definition.get("status") != SKILL_STATUS_ENABLED or definition.get("is_private"):
            raise RuntimeError(f"内置技能必须为公开启用状态: {skill_id}")
        create_time = definition.get("create_time") or 0
        update_time = definition.get("update_time") or 0
        like_count = definition.get("like_count") or 0
        added_count = definition.get("added_count") or 0
        if create_time <= 0 or update_time <= 0 or like_count < 0 or added_count < 0:
            raise RuntimeError(f"内置技能时间或计数无效: {skill_id}")
        author = definition.get("effective_user") or {}
        author_name = (author.get("name") or "").strip()
        author_avatar = (author.get("avatar_url") or "").strip()
        if not author_name or (author_avatar and not _valid_skill_url(author_avatar)):
            raise RuntimeError(f"内置技能作者信息无效: {skill_id}")
        normalize_builtin_skill_files(skill_id, definition.get("files"))
        media = [{"type": item.get("type") or "", "showcaseUri": item.get("showcase_uri") or "",
                  "showcaseUrl": item.get("showcase_url") or ""}
                 for item in definition.get("showcase_media") or []]
        normalized, media_json = normalize_skill_mutation_request({
            "skillName": definition.get("skill_name") or "",
            "description": definition.get("description") or "",
            "instruction": definition.get("instruction") or "",
            "tag": definition.get("tag") or "",
            "isPrivate": False,
            "markdownUrl": definition.get("markdown_url") or "",
            "showcaseMedia": media,
            "extraInfo": definition.get("extra_info") or "",
        }, True)
        rows.append({
            "id": skill_id, "owner_id": owner_id, "author_name": author_name,
            "author_avatar_url": author_avatar, "name": normalized["skillName"],
            "description": normalized["description"], "instruction": normalized["instruction"],
            "status": SKILL_STATUS_ENABLED, "source": definition.get("source") or 0,
            "tag": normalized["tag"], "sort_weight": definition.get("sort_weight") or 0,
            "is_private": 0, "markdown_url": normalized["markdownUrl"],
            "showcase_media_json": media_json, "extra_info": normalized["extraInfo"],
            "initial_like_count": like_count, "initial_added_count": added_count,
            "created_at": _db_ts_millis(create_time), "updated_at": _db_ts_millis(update_time),
        })
    return rows


def upsert_builtin_skills(rows):
    """写入内置技能正文并退役预设里已消失的旧内置项（用户加入/收藏关系独立保留）。"""
    if not rows:
        raise RuntimeError("内置技能不能为空")
    columns = ["id"] + _BUILTIN_UPSERT_COLUMNS
    placeholders = ", ".join("?" * len(columns))
    assignments = ", ".join(f"{name}=excluded.{name}" for name in _BUILTIN_UPSERT_COLUMNS)
    active_ids = [row["id"] for row in rows]
    marks = ", ".join("?" * len(active_ids))
    stale = (f"source = ? AND (source_type IS NULL OR source_type = '' OR source_type = 'builtin') "
             f"AND id NOT IN ({marks})")

    def apply(conn):
        for row in rows:
            conn.execute(
                f"INSERT INTO skills ({', '.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {assignments}",
                [row[name] for name in columns],
            )
        params = [SKILL_SOURCE_BUILTIN] + active_ids
        conn.execute(
            f"UPDATE user_skill_states SET added = 0, auto_update = 0 "
            f"WHERE skill_id IN (SELECT id FROM skills WHERE {stale}) AND (added = 1 OR auto_update = 1)",
            params,
        )
        conn.execute(
            f"UPDATE skills SET status = 0, auto_update = 0 WHERE {stale} "
            f"AND (status <> 0 OR auto_update = 1)",
            params,
        )

    return apply


def ensure_builtin_skills(conn):
    apply = upsert_builtin_skills(builtin_skill_definitions())
    apply(conn)
    conn.commit()


def retire_external_skills(conn):
    """退役共享目录导入（source_type=local）：停用技能、清关系、删目录设置。"""
    conn.execute("UPDATE user_skill_states SET added = 0, auto_update = 0 WHERE skill_id IN "
                 "(SELECT id FROM skills WHERE source_type = 'local') "
                 "AND (added = 1 OR auto_update = 1)")
    conn.execute("UPDATE skills SET status = 0, auto_update = 0 WHERE source_type = 'local' "
                 "AND (status <> 0 OR auto_update = 1)")
    conn.execute("DELETE FROM system_settings WHERE key = ?", (LOCAL_SKILLS_DIRECTORY_KEY,))
    conn.commit()


def _skill_rows_where(conn, clause, params=()):
    rows = conn.execute(_SELECT + (" WHERE " + clause if clause else "") + " ORDER BY created_at ASC",
                        params).fetchall()
    return [dict(zip(SKILL_COLUMNS, row)) for row in rows]


def ensure_skill_packages(conn, data_dir):
    """为缺版本或仍为内置正文的技能重建 .skill 包，再补默认安装关系与显示名修复。"""
    skills = _skill_rows_where(conn, "status = 1 AND (current_version_id = '' OR source <> ?)",
                              (SKILL_SOURCE_USER,))
    builtin_files = {}
    for definition in BUILTIN_SKILL_SEED:
        skill_id = (definition.get("skill_id") or "").strip()
        files = normalize_builtin_skill_files(skill_id, definition.get("files"))
        if files:
            builtin_files[skill_id] = files
    for skill in skills:
        if skill["source_type"] == "plugin":
            continue
        extra_files = builtin_files.get(skill["id"]) if skill["source"] != SKILL_SOURCE_USER else None
        archive = skill_archive.archive_from_markdown(
            (skill["instruction"] or "").encode("utf-8"), skill["name"] or "",
            skill["description"] or "", extra_files)
        if (skill["current_version_id"] or "") and skill["content_hash"] == archive["content_hash"]:
            continue
        source_type = "markdown" if skill["source"] == SKILL_SOURCE_USER else "builtin"
        add_skill_archive_version(conn, data_dir, skill, archive, source_type, "", "", "", "", False)
    ensure_default_added_builtin_skills(conn)
    ensure_skill_display_names(conn)
    conn.commit()


def ensure_skill_display_names(conn):
    """早先导入的英文技术名技能按包内中文标题修一次；用户改名与包内容不动。"""
    if conn.execute("SELECT 1 FROM system_settings WHERE key = ?",
                    (SKILL_DISPLAY_NAMES_REPAIRED_KEY,)).fetchone():
        return
    skills = _skill_rows_where(
        conn, "source = ? AND (source_type IS NULL OR source_type IN ('markdown','zip','github',''))",
        (SKILL_SOURCE_USER,))
    now = _db_now()
    for skill in skills:
        metadata = skill_archive.parse_skill_markdown((skill["instruction"] or "").encode("utf-8"))
        display = metadata["name"]
        if skill["name"] != metadata["technical_name"] or display == skill["name"] or not display:
            continue
        # 这里只改显示名，写回沿用行内原有的 updated_at：修复动作不刷新时间戳。
        conn.execute("UPDATE skills SET name = ? WHERE id = ?", (display, skill["id"]))
    created = conn.execute("SELECT created_at FROM system_settings WHERE key = ?",
                           (SKILL_DISPLAY_NAMES_REPAIRED_KEY,)).fetchone()
    if created:
        conn.execute("UPDATE system_settings SET value_json = ?, updated_at = ? WHERE key = ?",
                     ("true", now, SKILL_DISPLAY_NAMES_REPAIRED_KEY))
    else:
        conn.execute("INSERT INTO system_settings (key, value_json, updated_by, created_at, updated_at) "
                     "VALUES (?, 'true', '', ?, ?)", (SKILL_DISPLAY_NAMES_REPAIRED_KEY, now, now))


def _positive_query_int(value, fallback):
    if value is None or value == "":
        return fallback
    if not _POSITIVE_INT.match(value):
        raise ValueError("query parameter must be a positive integer")
    parsed = int(value)
    if parsed < 1:
        raise ValueError("query parameter must be a positive integer")
    return parsed


def parse_pagination(query, fallback_page_size):
    try:
        page = _positive_query_int(query.get("page"), 1)
    except ValueError as e:
        raise AppError(400, f"page: {e}") from e
    try:
        page_size = _positive_query_int(query.get("pageSize"), fallback_page_size)
    except ValueError as e:
        raise AppError(400, f"pageSize: {e}") from e
    return page, page_size


def _normalize_list_request(page, page_size, scope, search, tag, sort):
    page = max(page, 1)
    if page_size <= 0:
        page_size = 20
    page_size = min(page_size, 80)
    if scope not in ("public", "mine", "created", "favorites"):
        scope = "public"
    if sort not in ("popular", "new", "updated"):
        sort = "popular"
    search = (search or "").strip()
    tag = (tag or "").strip()
    if tag not in CATEGORY_VALUES:
        tag = ""
    return page, page_size, scope, search, tag, sort


def _list_rows(conn, user_id, scope, search, tag, sort, limit, offset):
    where = ["skills.status = 1"]
    params = []
    joins = ""
    if scope == "mine":
        joins = (" LEFT JOIN user_skill_states ON user_skill_states.skill_id = skills.id"
                 " AND user_skill_states.user_id = ?")
        params.append(user_id)
        where.append("skills.owner_id = ? OR user_skill_states.added = 1"
                     " OR COALESCE(user_skill_states.installed_version_id, '') <> ''")
        params.append(user_id)
    elif scope == "created":
        where.append("skills.owner_id = ?")
        params.append(user_id)
    elif scope == "favorites":
        joins = (" JOIN user_skill_states ON user_skill_states.skill_id = skills.id"
                 " AND user_skill_states.user_id = ? AND user_skill_states.liked = 1")
        params.append(user_id)
        where.append("skills.owner_id = ? OR skills.is_private = 0")
        params.append(user_id)
    else:
        where.append("skills.is_private = 0")
    if search:
        pattern = "%" + search.lower() + "%"
        where.append("lower(skills.name) LIKE ? OR lower(skills.description) LIKE ?"
                     " OR lower(skills.author_name) LIKE ?")
        params.extend([pattern, pattern, pattern])
    if tag:
        where.append("skills.tag = ?")
        params.append(tag)
    clause = " WHERE " + " AND ".join(where)
    total = conn.execute("SELECT COUNT(*) FROM skills" + joins + clause, params).fetchone()[0]
    order = "skills.sort_weight desc, skills.updated_at desc"
    if sort == "new":
        order = "skills.created_at desc"
    elif sort == "popular":
        order = ("(skills.initial_added_count + (SELECT COUNT(*) FROM user_skill_states metric_states"
                 " WHERE metric_states.skill_id = skills.id AND metric_states.added = 1)) desc,"
                 " skills.updated_at desc")
    sql = _SELECT + joins + clause + " ORDER BY " + order
    tail_params = list(params)
    if limit >= 0:
        sql += " LIMIT ? OFFSET ?"
        tail_params.extend([limit, offset])
    rows = conn.execute(sql, tail_params).fetchall()
    return [dict(zip(SKILL_COLUMNS, row)) for row in rows], total


def _parse_showcase_media(raw):
    raw = (raw or "").strip()
    if raw == "" or raw == "null":
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AppError(500, "技能展示媒体数据格式错误") from e
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise AppError(500, "技能展示媒体数据格式错误")
    normalized = [
        {"type": item.get("type", ""), "showcaseUri": item.get("showcaseUri", ""),
         "showcaseUrl": item.get("showcaseUrl", "")}
        for item in items
    ]
    if any((m["showcaseUri"] or "").strip() or (m["showcaseUrl"] or "").strip() for m in normalized) or not normalized:
        return normalized
    return [
        {"type": item.get("type", ""), "showcaseUri": item.get("showcase_uri", ""),
         "showcaseUrl": item.get("showcase_url", "")}
        for item in items
    ]


# 市场元数据的序列化规则：必现字段缺省补零值，列表字段缺省为 null（见下面的 SPEC 三元组）。
_METADATA_SPEC = [
    ("skillId", "str", True), ("name", "str", False), ("description", "str", False),
    ("license", "str", False), ("sourceUrl", "str", False), ("versionLabel", "str", False),
    ("requirements", "slice", False), ("requirementNotes", "str", True),
    ("showcase", "slice", False), ("minClientVersion", "str", True),
    ("tags", "slice", True), ("aliases", "slice", True),
]
_SHOWCASE_SPEC = [("url", "str", False), ("type", "str", False), ("caption", "str", False)]
_FILE_SPEC = [("path", "str", False), ("sha256", "str", False), ("size", "int", False), ("mimeType", "str", False)]
_TRIAL_SPEC = [("scenario", "str", False), ("target", "str", False), ("runtimeVersion", "str", False),
               ("model", "str", False), ("conclusion", "str", False), ("testedAt", "str", False)]
_REVIEW_SPEC = [("reviewedAt", "str", False), ("revision", "int", False), ("contentHash", "str", False),
                ("archiveSha256", "str", False), ("previewDigest", "str", False), ("trials", "slice", False)]
_ATTESTATION_SPEC = [("algorithm", "str", False), ("keyId", "str", False), ("payload", "str", False), ("signature", "str", False)]
_COMPAT_SPEC = [("status", "str", False), ("reasons", "slice", False)]
_RELEASE_SPEC = _METADATA_SPEC + [
    ("review", "ptr", True), ("releaseId", "str", False), ("author", "str", False),
    ("contentHash", "str", False), ("archiveSha256", "str", False), ("archiveBytes", "int", False),
    ("files", "slice", False), ("downloadUrl", "str", False), ("publishedAt", "str", False),
    ("signature", "str", True), ("attestation", "ptr", True), ("compatibility", "ptr", True),
]
_NESTED = {"showcase": _SHOWCASE_SPEC, "files": _FILE_SPEC, "trials": _TRIAL_SPEC,
           "review": _REVIEW_SPEC, "attestation": _ATTESTATION_SPEC, "compatibility": _COMPAT_SPEC}


def _project(raw, spec):
    out = {}
    for key, kind, omitempty in spec:
        value = raw.get(key)
        if kind == "slice":
            items = value if isinstance(value, list) else None
            nested = _NESTED.get(key)
            if items is not None and nested:
                items = [_project(item, nested) if isinstance(item, dict) else item for item in items]
            if omitempty and not items:
                continue
            out[key] = items
        elif kind == "ptr":
            if value is None:
                continue
            out[key] = _project(value, _NESTED[key]) if isinstance(value, dict) else None
        elif kind == "int":
            number = value if isinstance(value, int) else 0
            if omitempty and number == 0:
                continue
            out[key] = number
        else:
            text = value if isinstance(value, str) else ""
            if omitempty and text == "":
                continue
            out[key] = text
    return out


def _market_release(raw):
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        release = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AppError(500, "系统处理失败，请稍后重试") from e
    if not isinstance(release, dict):
        raise AppError(500, "系统处理失败，请稍后重试")
    if not release.get("skillId") or not release.get("releaseId"):
        raise AppError(500, "系统处理失败，请稍后重试")
    return _project(release, _RELEASE_SPEC)


def _skill_items(conn, user_id, rows, include_instruction):
    ids = [row["id"] for row in rows]
    version_ids = [row["current_version_id"] for row in rows if row["current_version_id"]]
    releases = {}
    if version_ids:
        marks = ",".join("?" * len(version_ids))
        for version_id, market_json in conn.execute(
            f"SELECT id, market_release_json FROM skill_versions WHERE id IN ({marks})", version_ids
        ):
            releases[version_id] = _market_release(market_json)
    states = {}
    metrics = {}
    if ids:
        marks = ",".join("?" * len(ids))
        for skill_id, owner_id, added, liked in conn.execute(
            f"SELECT skill_id, user_id, added, liked FROM user_skill_states WHERE skill_id IN ({marks})", ids
        ):
            added_flag, liked_flag = bool(added), bool(liked)
            if owner_id == user_id:
                states[skill_id] = (added_flag, liked_flag)
            prev = metrics.get(skill_id, (0, 0))
            metrics[skill_id] = (prev[0] + (1 if added_flag else 0), prev[1] + (1 if liked_flag else 0))
    items = []
    for row in rows:
        release = releases.get(row["current_version_id"])
        owner_name = (row["author_name"] or "").strip()
        if release is not None and row["source_type"] == "market":
            owner_name = release["author"]
        added, liked = states.get(row["id"], (False, False))
        metric_added, metric_like = metrics.get(row["id"], (0, 0))
        item = {
            "skillId": row["id"],
            "skillName": row["name"],
            "description": row["description"],
            "versionId": row["current_version_id"],
            "version": row["version_label"],
            "contentHash": row["content_hash"],
            "fileCount": row["file_count"],
            "totalBytes": row["total_bytes"],
            "sourceType": row["source_type"],
            "sourceUrl": row["source_url"],
            "sourceRef": row["source_ref"],
            "sourceSubdir": row["source_subdir"],
            "sourceCommit": row["source_commit"],
            "syncStatus": row["sync_status"],
            "autoUpdate": bool(row["auto_update"]),
            "status": row["status"],
            "markdownUrl": row["markdown_url"],
            "createdAt": format_ts(parse_ts(row["created_at"])),
            "updatedAt": format_ts(parse_ts(row["updated_at"])),
            "source": row["source"],
            "tag": row["tag"],
            "sortWeight": row["sort_weight"],
            "isPrivate": bool(row["is_private"]),
            "likeCount": metric_like + row["initial_like_count"],
            "isLike": liked,
            "ownerUid": row["owner_id"],
            "effectiveUser": {"name": owner_name, "avatarUrl": (row["author_avatar_url"] or "").strip(),
                              "uid": row["owner_id"]},
            "originalSkillId": None,
            "showcaseMedia": _parse_showcase_media(row["showcase_media_json"]),
            "addedCount": metric_added + row["initial_added_count"],
            "isTest": False,
            "extraInfo": row["extra_info"],
            "isAdded": added,
            "isOwner": row["owner_id"] == user_id,
        }
        if include_instruction and row["instruction"]:
            item["instruction"] = row["instruction"]
        if row["sync_error"]:
            item["syncError"] = row["sync_error"]
        if row["last_checked_at"]:
            item["lastCheckedAt"] = format_ts(parse_ts(row["last_checked_at"]))
        if row["last_synced_at"]:
            item["lastSyncedAt"] = format_ts(parse_ts(row["last_synced_at"]))
        if release is not None:
            item["marketRelease"] = release
        items.append(item)
    return items


def _require_user(conn):
    user_id = local_user_id(conn)
    if not user_id:
        raise AppError(401, "本地工作区尚未初始化")
    return user_id


def skill_list(conn, query):
    user_id = _require_user(conn)
    page, page_size = parse_pagination(query, 20)
    page, page_size, scope, search, tag, sort = _normalize_list_request(
        page, page_size, query.get("scope", "public"), query.get("search"),
        query.get("tag"), query.get("sort", "popular"))
    rows, total = _list_rows(conn, user_id, scope, search, tag, sort, page_size, (page - 1) * page_size)
    items = _skill_items(conn, user_id, rows, False)
    next_offset = page * page_size
    if next_offset >= total:
        next_offset = 0
    return {
        "skills": items,
        "totalCount": total,
        "hasMore": page * page_size < total,
        "nextOffset": next_offset,
        "page": page,
        "pageSize": page_size,
        "categories": [{"value": value, "label": label} for value, label in CATEGORY_LABELS],
    }


def added_skills(conn):
    user_id = _require_user(conn)
    rows, _ = _list_rows(conn, user_id, "mine", "", "", "updated", -1, 0)
    return [item for item in _skill_items(conn, user_id, rows, False) if item["isAdded"]]


def _visible_skill(conn, user_id, skill_id):
    skill_id = (skill_id or "").strip()
    if not skill_id:
        raise AppError(400, "技能 ID 不能为空")
    row = conn.execute(_SELECT + " WHERE id = ? AND status = 1", (skill_id,)).fetchone()
    if row is None:
        raise AppError(400, "技能不存在或已删除")
    skill = dict(zip(SKILL_COLUMNS, row))
    if skill["is_private"] and skill["owner_id"] != user_id:
        state = conn.execute(
            "SELECT added, installed_version_id FROM user_skill_states WHERE user_id = ? AND skill_id = ?",
            (user_id, skill_id),
        ).fetchone()
        if state is None or (not state[0] and not (state[1] or "").strip()):
            raise AppError(403, "该技能未公开")
    return skill


def skill_detail(conn, skill_id):
    user_id = _require_user(conn)
    skill = _visible_skill(conn, user_id, skill_id)
    return _skill_items(conn, user_id, [skill], True)[0]


def _skill_state(conn, user_id, skill_id):
    row = conn.execute("SELECT * FROM user_skill_states WHERE user_id = ? AND skill_id = ? LIMIT 1",
                       (user_id, skill_id)).fetchone()
    if row is not None:
        cols = [d[0] for d in conn.execute("SELECT * FROM user_skill_states LIMIT 0").description]
        return dict(zip(cols, row))
    return {"id": secrets.token_hex(16), "user_id": user_id, "skill_id": skill_id,
            "installed_version_id": "", "auto_update": 0, "added": 0, "liked": 0}


def _upsert_skill_state(conn, state, update_cols):
    now = _db_now()
    sets = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
    conn.execute(
        "INSERT INTO user_skill_states (id,user_id,skill_id,installed_version_id,auto_update,added,liked,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?) "
        f"ON CONFLICT(user_id, skill_id) DO UPDATE SET {sets}, updated_at = excluded.updated_at",
        (state["id"], state["user_id"], state["skill_id"], state.get("installed_version_id") or "",
         state.get("auto_update") or 0, state.get("added") or 0, state.get("liked") or 0, now, now))
    conn.commit()


def set_skill_added(conn, user_id, skill_id, added):
    """加入/移除技能：更新 added/installed_version_id/auto_update 后回详情投影。"""
    skill = _visible_skill(conn, user_id, skill_id)
    state = _skill_state(conn, user_id, skill_id)
    state["added"] = 1 if added else 0
    if (skill.get("current_version_id") or "").strip():
        state["installed_version_id"] = skill["current_version_id"]
    elif not (state.get("installed_version_id") or "").strip():
        state["installed_version_id"] = skill["id"]
    state["auto_update"] = skill.get("auto_update") or 0
    _upsert_skill_state(conn, state, ("added", "installed_version_id", "auto_update"))
    return skill_detail(conn, skill_id)


def set_skill_liked(conn, user_id, skill_id, liked):
    """点赞/取消点赞：更新 liked 后回详情投影。"""
    _visible_skill(conn, user_id, skill_id)
    state = _skill_state(conn, user_id, skill_id)
    state["liked"] = 1 if liked else 0
    _upsert_skill_state(conn, state, ("liked",))
    return skill_detail(conn, skill_id)


# ---- 写路径 ----

def owned_skill(conn, user_id, skill_id):
    skill = _visible_skill(conn, user_id, skill_id)
    if skill["owner_id"] != user_id:
        raise AppError(403, "只有作者可以修改或删除该技能")
    return skill


def _valid_skill_url(value):
    from urllib.parse import urlparse
    try:
        target = urlparse(value)
    except ValueError:
        return False
    return target.scheme in ("http", "https") and bool(target.netloc) and " " not in value


def normalize_skill_mutation_request(req, require_instruction):
    name = (req.get("skillName") or "").strip()
    description = (req.get("description") or "").strip()
    instruction = (req.get("instruction") or "").strip()
    tag = (req.get("tag") or "").strip()
    markdown_url = (req.get("markdownUrl") or "").strip()
    extra_info = (req.get("extraInfo") or "").strip()
    if not name or len(name) > skill_archive.MAX_NAME_RUNES:
        raise AppError(400, "技能名称必须为 1-80 个字符")
    if not description or len(description) > skill_archive.MAX_DESCRIPTION_RUNES:
        raise AppError(400, "技能简介必须为 1-1024 个字符")
    if (require_instruction and not instruction) or len(instruction.encode("utf-8")) > skill_archive.MAX_PACKAGE_BYTES:
        raise AppError(400, "技能指令不能为空且必须是有效的 UTF-8 文本")
    try:
        instruction.encode("utf-8")
    except UnicodeError as e:
        raise AppError(400, "技能指令不能为空且必须是有效的 UTF-8 文本") from e
    if tag not in CATEGORY_VALUES:
        raise AppError(400, "请选择有效的技能分类")
    if markdown_url and not _valid_skill_url(markdown_url):
        raise AppError(400, "Markdown 地址必须是有效的 HTTP(S) 链接")
    if len(extra_info) > 2000:
        raise AppError(400, "补充信息不能超过 2000 个字符")
    media = req.get("showcaseMedia") or []
    if not isinstance(media, list) or len(media) > 8:
        raise AppError(400, "展示媒体最多添加 8 个")
    normalized_media = []
    for item in media:
        if not isinstance(item, dict):
            raise AppError(400, "展示媒体类型仅支持图片或视频")
        mtype = (item.get("type") or "").strip()
        uri = (item.get("showcaseUri") or "").strip()
        url = (item.get("showcaseUrl") or "").strip()
        if mtype not in ("image", "video"):
            raise AppError(400, "展示媒体类型仅支持图片或视频")
        if not _valid_skill_url(url):
            raise AppError(400, "展示媒体必须填写有效的 HTTP(S) 链接")
        if len(uri) > 500 or len(url) > 2000:
            raise AppError(400, "展示媒体地址过长")
        normalized_media.append({"type": mtype, "showcaseUri": uri, "showcaseUrl": url})
    normalized = {"skillName": name, "description": description, "instruction": instruction,
                  "tag": tag, "isPrivate": bool(req.get("isPrivate")), "markdownUrl": markdown_url,
                  "extraInfo": extra_info, "showcaseMedia": normalized_media}
    return normalized, json.dumps(normalized_media, ensure_ascii=False)


def _persist_skill_archive(conn, data_dir, skill_id, version_id, archive, source_commit):
    market_release_json = ""
    if archive["metadata"].get("market_release"):
        market_release_json = json.dumps(archive["metadata"]["market_release"], ensure_ascii=False)
    package_key = skill_id + "/" + version_id + ".zip"
    absolute = os.path.join(data_dir, "skill-packages", package_key)
    os.makedirs(os.path.dirname(absolute), mode=0o750, exist_ok=True)
    data = skill_archive.encode_skill_archive(archive["files"])
    import tempfile
    fd, temporary = tempfile.mkstemp(prefix=".skill-", suffix=".zip", dir=os.path.dirname(absolute))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(temporary, 0o600)
        os.replace(temporary, absolute)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    version = {"id": version_id, "skill_id": skill_id, "version_label": "",
               "content_hash": archive["content_hash"], "entry_path": "SKILL.md",
               "package_key": package_key, "file_count": len(archive["files"]),
               "total_bytes": archive["total_bytes"], "source_commit": source_commit,
               "market_release_json": market_release_json}
    files = []
    for path in skill_archive.sorted_skill_paths(archive["files"]):
        content = archive["files"][path]
        files.append({"id": _new_id(), "skill_version_id": version_id, "path": path,
                      "kind": skill_archive.skill_file_kind(path),
                      "mime_type": skill_archive.skill_file_mime(path, content),
                      "size": len(content), "sha256": hashlib.sha256(content).hexdigest()})
    return package_key, version, files


def _insert_version_files(conn, version, files):
    now = _db_now()
    conn.execute(
        "INSERT INTO skill_versions (id,skill_id,version_label,content_hash,entry_path,package_key,"
        "file_count,total_bytes,source_commit,market_release_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (version["id"], version["skill_id"], version["version_label"], version["content_hash"],
         version["entry_path"], version["package_key"], version["file_count"], version["total_bytes"],
         version["source_commit"], version["market_release_json"], now))
    for file in files:
        conn.execute(
            "INSERT INTO skill_files (id,skill_version_id,path,kind,mime_type,size,sha256,created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (file["id"], file["skill_version_id"], file["path"], file["kind"], file["mime_type"],
             file["size"], file["sha256"], now))


def _short_commit(value):
    return value if len(value) <= 12 else value[:12]


def create_skill_from_archive(conn, data_dir, user_id, archive, req, source_type, source_url,
                              source_ref, source_subdir, source_commit, auto_update):
    name = (req.get("name") or "").strip() or archive["metadata"]["name"]
    description = (req.get("description") or "").strip() or archive["metadata"]["description"]
    if not name or len(name) > skill_archive.MAX_NAME_RUNES:
        raise AppError(400, "技能名称必须为 1-80 个字符")
    if not description:
        raise AppError(400, "技能简介不能为空")
    description = skill_archive.fit_runes(description, skill_archive.MAX_DESCRIPTION_RUNES)
    tag = (req.get("tag") or "").strip()
    if tag not in CATEGORY_VALUES:
        tag = "others"
    skill_id = _new_id()
    version_id = _new_id()
    package_key, version, files = _persist_skill_archive(conn, data_dir, skill_id, version_id, archive, source_commit)
    now = _db_now()
    version_label = archive["metadata"].get("version") or ""
    if not version_label:
        version_label = _short_commit(source_commit) if source_commit else "1"
    version["version_label"] = version_label
    instruction = archive["files"]["SKILL.md"].decode("utf-8", "replace")
    try:
        _insert_version_files(conn, version, files)
        conn.execute(
            "INSERT INTO skills (id,owner_id,author_name,author_avatar_url,name,description,instruction,"
            "current_version_id,version_label,content_hash,file_count,total_bytes,source_type,source_url,"
            "source_ref,source_subdir,source_commit,sync_status,sync_error,auto_update,last_checked_at,"
            "last_synced_at,status,source,tag,sort_weight,is_private,markdown_url,showcase_media_json,"
            "extra_info,initial_like_count,initial_added_count,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (skill_id, user_id, "", "", name, description, instruction, version_id, version_label,
             archive["content_hash"], len(archive["files"]), archive["total_bytes"], source_type,
             source_url, source_ref, source_subdir, source_commit, "synced", "", 1 if auto_update else 0,
             now, now, 1, 1, tag, 0, 1 if req.get("isPrivate") else 0, source_url, "[]", "", 0, 0, now, now))
        conn.execute(
            "INSERT INTO user_skill_states (id,user_id,skill_id,installed_version_id,auto_update,added,liked,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (_new_id(), user_id, skill_id, version_id, 1 if auto_update else 0, 1, 0, now, now))
        conn.commit()
    except Exception:
        conn.rollback()
        try:
            os.remove(os.path.join(data_dir, "skill-packages", package_key))
        except OSError:
            pass
        raise
    return skill_detail(conn, skill_id)


def add_skill_archive_version(conn, data_dir, skill, archive, source_type, source_url, source_ref,
                              source_subdir, source_commit, auto_update):
    version_id = _new_id()
    package_key, version, files = _persist_skill_archive(conn, data_dir, skill["id"], version_id, archive, source_commit)
    version_label = archive["metadata"].get("version") or ""
    if not version_label:
        if source_commit:
            version_label = _short_commit(source_commit)
        elif skill.get("current_version_id"):
            from datetime import datetime, timezone
            version_label = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        else:
            version_label = "1"
    version["version_label"] = version_label
    now = _db_now()
    # 沿用已加载行的 updated_at（仅在缺失时补当前时间）：保存动作本身不刷新时间戳。
    updated_at = skill.get("updated_at") or now
    instruction = archive["files"]["SKILL.md"].decode("utf-8", "replace")
    try:
        _insert_version_files(conn, version, files)
        conn.execute(
            "UPDATE skills SET instruction=?,current_version_id=?,version_label=?,content_hash=?,file_count=?,"
            "total_bytes=?,source_type=?,source_url=?,source_ref=?,source_subdir=?,source_commit=?,"
            "sync_status=?,sync_error=?,auto_update=?,last_checked_at=?,last_synced_at=?,updated_at=? WHERE id=?",
            (instruction, version_id, version_label, archive["content_hash"], len(archive["files"]),
             archive["total_bytes"], source_type, source_url, source_ref, source_subdir, source_commit,
             "synced", "", 1 if auto_update else 0, now, now, updated_at, skill["id"]))
        conn.commit()
    except Exception:
        conn.rollback()
        try:
            os.remove(os.path.join(data_dir, "skill-packages", package_key))
        except OSError:
            pass
        raise
    skill.update({"current_version_id": version_id, "version_label": version_label,
                  "content_hash": archive["content_hash"], "instruction": instruction})


def _create_single_markdown_skill(conn, data_dir, user_id, req):
    archive = skill_archive.archive_from_markdown(req["instruction"], req["skillName"], req["description"])
    return create_skill_from_archive(conn, data_dir, user_id, archive,
                                     {"name": req["skillName"], "description": req["description"],
                                      "tag": req["tag"], "isPrivate": req["isPrivate"]},
                                     "markdown", req["markdownUrl"], "", "", "", False)


def _update_single_markdown_skill(conn, data_dir, skill, req):
    if not (req.get("instruction") or "").strip():
        conn.execute("UPDATE skills SET name=?,description=?,tag=?,is_private=?,markdown_url=?,"
                     "showcase_media_json=?,extra_info=?,updated_at=? WHERE id=?",
                     (skill["name"], skill["description"], skill["tag"], skill["is_private"],
                      skill["markdown_url"], skill["showcase_media_json"], skill["extra_info"],
                      _db_now(), skill["id"]))
        conn.commit()
        return
    archive = skill_archive.archive_from_markdown(req["instruction"], req["skillName"], req["description"])
    if skill.get("current_version_id"):
        from .skill import packages as skill_packages
        bundle = skill_packages.skill_package_bundle(conn, data_dir, skill["owner_id"], skill["id"])
        for file in bundle["files"]:
            if file["path"] == "SKILL.md":
                continue
            archive["files"][file["path"]] = base64.b64decode(file["contentBase64"])
        archive["metadata"]["market_release"] = bundle.get("marketRelease")
        archive = skill_archive.finalize_skill_archive(archive["files"], archive["metadata"])
    add_skill_archive_version(conn, data_dir, skill, archive, "markdown", req["markdownUrl"], "", "", "", False)


def create_skill(conn, data_dir, user_id, req):
    normalized, media_json = normalize_skill_mutation_request(req, True)
    item = _create_single_markdown_skill(conn, data_dir, user_id, normalized)
    conn.execute("UPDATE skills SET showcase_media_json=?,extra_info=?,updated_at=? WHERE id=?",
                 (media_json, normalized["extraInfo"], _db_now(), item["skillId"]))
    conn.commit()
    return skill_detail(conn, item["skillId"])


def update_skill(conn, data_dir, user_id, skill_id, req):
    skill = owned_skill(conn, user_id, skill_id)
    require_instruction = skill["source_type"] in ("markdown", "builtin", "")
    normalized, media_json = normalize_skill_mutation_request(req, require_instruction)
    skill.update({"name": normalized["skillName"], "description": normalized["description"],
                  "tag": normalized["tag"], "is_private": 1 if normalized["isPrivate"] else 0,
                  "markdown_url": normalized["markdownUrl"], "showcase_media_json": media_json,
                  "extra_info": normalized["extraInfo"]})
    if require_instruction:
        _update_single_markdown_skill(conn, data_dir, skill, normalized)
    conn.execute("UPDATE skills SET name=?,description=?,tag=?,is_private=?,markdown_url=?,"
                 "showcase_media_json=?,extra_info=?,updated_at=? WHERE id=?",
                 (skill["name"], skill["description"], skill["tag"], skill["is_private"],
                  skill["markdown_url"], media_json, normalized["extraInfo"], _db_now(), skill["id"]))
    conn.commit()
    return skill_detail(conn, skill_id)


def delete_skill(conn, data_dir, user_id, skill_id):
    skill = owned_skill(conn, user_id, skill_id)
    conn.execute("DELETE FROM skill_files WHERE skill_version_id IN (SELECT id FROM skill_versions WHERE skill_id=?)",
                 (skill["id"],))
    conn.execute("DELETE FROM skill_versions WHERE skill_id=?", (skill["id"],))
    conn.execute("DELETE FROM user_skill_states WHERE skill_id=?", (skill["id"],))
    conn.execute("DELETE FROM skills WHERE id=?", (skill["id"],))
    conn.commit()
    import shutil
    shutil.rmtree(os.path.join(data_dir, "skill-packages", skill["id"]), ignore_errors=True)


def install_skill_upload(conn, data_dir, user_id, source_type, filename, data, req):
    source_type = (source_type or "").strip().lower()
    if not source_type:
        ext = os.path.splitext(filename or "")[1].lower()
        if ext in (".md", ".markdown"):
            source_type = "markdown"
        elif ext == ".zip":
            source_type = "zip"
    if source_type not in ("markdown", "zip"):
        raise AppError(400, "技能文件仅支持 Markdown 或 ZIP")
    if not data or len(data) > skill_archive.MAX_PACKAGE_BYTES:
        raise AppError(400, "技能文件大小必须在 1B-200MB 之间")
    if source_type == "markdown":
        archive = skill_archive.archive_from_markdown(data, req.get("name"), req.get("description"))
    else:
        archive = skill_archive.archive_from_zip(data, "")
    return create_skill_from_archive(conn, data_dir, user_id, archive, req, source_type, "", "", "", "", False)


def switch_skill_version(conn, user_id, skill_id, version_id, instruction, name, description, source_url):
    now = _db_now()
    version = conn.execute("SELECT content_hash, version_label FROM skill_versions WHERE id=? AND skill_id=?",
                           (version_id, skill_id)).fetchone()
    if version is None:
        raise AppError(400, "技能版本不存在")
    conn.execute("UPDATE skills SET current_version_id=?,version_label=?,content_hash=?,instruction=?,"
                 "name=?,description=?,source_url=?,updated_at=? WHERE id=?",
                 (version_id, version[1], version[0], instruction, name, description, source_url, now, skill_id))
    state = _skill_state(conn, user_id, skill_id)
    state["installed_version_id"] = version_id
    _upsert_skill_state(conn, state, ("installed_version_id",))
    conn.commit()