"""技能包文件读投影。

技能包以 zip 存于 dataDir/skill-packages/<packageKey>；skill_files/skill_versions 表存元数据。
路径归一化防越界，预览限 512KB，zip 条目限 200MB。
"""
import base64
import os
import zipfile

from ...kernel.errors import AppError
from ..skills import _visible_skill

MAX_PREVIEW_BYTES = 512 << 10
MAX_PACKAGE_BYTES = 200 << 20


def _file_kind(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".md", ".mdx"):
        return "markdown"
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
        return "image"
    if ext in (".mp4", ".webm", ".mov"):
        return "video"
    if ext in (".mp3", ".wav", ".m4a", ".ogg"):
        return "audio"
    if ext in (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".sh", ".json", ".yaml", ".yml",
               ".toml", ".html", ".css"):
        return "code"
    if ext in (".txt", ".csv"):
        return "text"
    return "binary"


def _is_preview_text(mime_type, path):
    mime_type = mime_type or ""
    return (mime_type.startswith("text/") or "json" in mime_type or "yaml" in mime_type
            or "toml" in mime_type or _file_kind(path) == "code")


def _normalize_skill_path(value):
    value = (value or "").strip().replace("\\", "/")
    if not value or "\0" in value or value.startswith("/"):
        raise AppError(400, "技能文件路径无效")
    clean = os.path.normpath(value).replace("\\", "/")
    if (clean in (".", "..") or clean.startswith("../") or "/../" in clean
            or clean.startswith(".git/") or clean == ".git"):
        raise AppError(400, "技能文件路径越界或包含禁止目录")
    if len(clean) > 1000:
        raise AppError(400, "技能文件路径过长")
    return clean


def _skill_version(conn, version_id):
    row = conn.execute("SELECT * FROM skill_versions WHERE id = ? LIMIT 1", (version_id,)).fetchone()
    if row is None:
        raise AppError(400, "技能不存在或已删除")
    columns = [d[0] for d in conn.execute("SELECT * FROM skill_versions LIMIT 0").description]
    return dict(zip(columns, row))


def _skill_files(conn, version_id):
    rows = conn.execute("SELECT * FROM skill_files WHERE skill_version_id = ? ORDER BY path ASC",
                        (version_id,)).fetchall()
    columns = [d[0] for d in conn.execute("SELECT * FROM skill_files LIMIT 0").description]
    return [dict(zip(columns, row)) for row in rows]


def _file_item(file):
    return {"path": file["path"], "kind": file["kind"], "mimeType": file["mime_type"],
            "size": file["size"] or 0, "sha256": file["sha256"] or ""}


def _read_archive_entry(data_dir, package_key, path):
    absolute = os.path.join(data_dir, "skill-packages", package_key)
    try:
        with zipfile.ZipFile(absolute) as reader:
            for entry in reader.infolist():
                if entry.filename == path:
                    with reader.open(entry) as fh:
                        return fh.read(MAX_PACKAGE_BYTES + 1)
    except (FileNotFoundError, zipfile.BadZipFile):
        raise AppError(400, "技能文件不存在")
    raise AppError(400, "技能文件不存在")


def _read_package_file(conn, data_dir, user_id, skill_id, file_path):
    skill = _visible_skill(conn, user_id, skill_id)
    file_path = _normalize_skill_path(file_path)
    version = _skill_version(conn, skill["current_version_id"])
    for file in _skill_files(conn, version["id"]):
        if file["path"] == file_path:
            return skill, version, file, _read_archive_entry(data_dir, version["package_key"], file_path)
    raise AppError(400, "技能文件不存在")


def skill_package_files(conn, user_id, skill_id):
    skill = _visible_skill(conn, user_id, skill_id)
    return [_file_item(file) for file in _skill_files(conn, skill["current_version_id"])]


def skill_package_file(conn, data_dir, user_id, skill_id, file_path):
    _skill, _version, file, content = _read_package_file(conn, data_dir, user_id, skill_id, file_path)
    if not _is_preview_text(file["mime_type"], file["path"]):
        return {"file": _file_item(file), "content": "", "binary": True}
    if len(content) > MAX_PREVIEW_BYTES:
        raise AppError(400, "文件超过 512KB，请下载后查看")
    return {"file": _file_item(file), "content": content.decode("utf-8", errors="replace"),
            "binary": False}


def skill_package_raw_file(conn, data_dir, user_id, skill_id, file_path):
    _skill, _version, file, content = _read_package_file(conn, data_dir, user_id, skill_id, file_path)
    return content, file["mime_type"], os.path.basename(file["path"])


def skill_package_bundle(conn, data_dir, user_id, skill_id):
    import json
    skill = _visible_skill(conn, user_id, skill_id)
    version = _skill_version(conn, skill["current_version_id"])
    files = _skill_files(conn, version["id"])
    bundle = {"skillId": skill["id"], "name": skill["name"], "description": skill["description"] or "",
              "versionId": version["id"], "version": version["version_label"],
              "contentHash": version["content_hash"], "files": []}
    raw_release = (version.get("market_release_json") or "").strip()
    if raw_release:
        release = json.loads(raw_release)
        if not release.get("skillId") or not release.get("releaseId"):
            raise AppError(400, "技能市场版本资料缺少发布身份")
        bundle["marketRelease"] = release
    for file in files:
        content = _read_archive_entry(data_dir, version["package_key"], file["path"])
        bundle["files"].append({"path": file["path"], "mimeType": file["mime_type"],
                                "contentBase64": base64.b64encode(content).decode("ascii")})
    return bundle


def search_skill_package(conn, data_dir, user_id, skill_id, query):
    skill = _visible_skill(conn, user_id, skill_id)
    query = (query or "").strip()
    if not query or len(query) > 120:
        raise AppError(400, "搜索关键词必须为 1-120 个字符")
    version = _skill_version(conn, skill["current_version_id"])
    needle = query.lower()
    results = []
    for file in _skill_files(conn, version["id"]):
        if len(results) >= 50 or not _is_preview_text(file["mime_type"], file["path"]) \
                or (file["size"] or 0) > MAX_PREVIEW_BYTES:
            continue
        content = _read_archive_entry(data_dir, version["package_key"], file["path"])
        for line_index, line in enumerate(content.decode("utf-8", errors="replace").split("\n")):
            if needle in line.lower():
                from ..task.reads import _truncate_runes
                results.append({"path": file["path"], "line": line_index + 1,
                                "snippet": _truncate_runes(line.strip(), 240)})
                if len(results) >= 50:
                    break
    return results

def pinned_instruction(conn, data_dir, user_id, skill_id, version_id, digest):
    """读取用户可见且已安装技能的精确版本。旧客户端缺指纹时仅采用登记值。"""
    import hashlib
    from pathlib import Path
    from .archive import MAX_ARCHIVE_BYTES, archive_from_zip

    invalid = AppError(400, "技能版本不存在或内容校验失败", reason="invalid_skill_read")
    if not data_dir or not isinstance(version_id, str) or not version_id or not isinstance(digest, str):
        raise invalid
    skill = _visible_skill(conn, user_id, skill_id)
    state = conn.execute(
        "SELECT added, installed_version_id FROM user_skill_states WHERE user_id=? AND skill_id=?",
        (user_id, skill_id)).fetchone()
    if not state or not (state[0] or state[1]):
        raise invalid
    version = _skill_version(conn, version_id)
    expected = version["content_hash"]
    if version["skill_id"] != skill_id or not expected or (digest and digest != expected):
        raise invalid
    entry = version["entry_path"]
    matches = [f for f in _skill_files(conn, version_id) if f["path"] == entry]
    if entry != "SKILL.md" or len(matches) != 1 or matches[0]["size"] > MAX_PREVIEW_BYTES:
        raise invalid
    root = (Path(data_dir) / "skill-packages").resolve()
    path = (root / version["package_key"]).resolve()
    if not path.is_relative_to(root) or version["package_key"] != f"{skill_id}/{version_id}.zip":
        raise invalid
    try:
        with path.open("rb") as source:
            data = source.read(MAX_ARCHIVE_BYTES + 1)
        if len(data) > MAX_ARCHIVE_BYTES:
            raise invalid
        archive = archive_from_zip(data, "")
        body = archive["files"][entry]
        if (archive["content_hash"] != expected or len(body) != matches[0]["size"]
                or hashlib.sha256(body).hexdigest() != matches[0]["sha256"]):
            raise invalid
        instruction = body.decode("utf-8")
    except (OSError, ValueError, RuntimeError, KeyError, zipfile.BadZipFile) as exc:
        raise invalid from exc
    return {"skillId": skill_id, "versionId": version_id, "contentHash": expected,
            "name": archive["metadata"].get("name") or skill["name"],
            "description": archive["metadata"].get("description") or "", "instruction": instruction}
