"""技能归档写机制（Python 权威）。

canonical ZIP 由 Python zipfile 编码，ArchiveSHA256 取该字节的哈希，域内自洽
（压缩字节随压缩实现而变，不做跨实现逐字节比对）。contentHash 按排序后的
path\\0content\\0 串做 sha256，输入确定即可复现。
"""
import hashlib
import io
import os
import re
import zipfile

import yaml

from ...kernel.errors import AppError

MAX_PACKAGE_BYTES = 200 << 20
MAX_ARCHIVE_BYTES = 100 << 20
MAX_NAME_RUNES = 80
MAX_DESCRIPTION_RUNES = 1024
UPLOAD_MAX_BYTES = MAX_PACKAGE_BYTES + (1 << 20)

_PRIVATE_LITERAL = re.compile(rb"btvpub_[A-Za-z0-9_-]{20,}|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")
_CATEGORY_VALUES = {"drama", "ecommerce", "creative", "social", "others"}


def fit_runes(value, limit):
    runes = list(value)
    if len(runes) <= limit:
        return value
    return "".join(runes[:limit - 1]).rstrip() + "…"


def _rune_count(value):
    return len(value)


def sorted_skill_paths(files):
    return sorted(files.keys())


def normalize_skill_path(value):
    value = (value or "").strip().replace("\\", "/")
    if not value or "\0" in value or value.startswith("/"):
        raise AppError(400, "技能文件路径无效")
    clean = os.path.normpath(value).replace("\\", "/")
    if (clean in (".", "..") or clean.startswith("../") or "/../" in clean
            or clean.startswith(".git/") or clean == ".git"):
        raise AppError(400, "技能文件路径越界或包含禁止目录")
    if _rune_count(clean) > 1000:
        raise AppError(400, "技能文件路径过长")
    return clean


def safe_file_path(name):
    if not name or len(name) > 512 or os.path.normpath(name).replace("\\", "/") != name or name.startswith("/"):
        return False
    if any(ch in name for ch in "\\\x00:"):
        return False
    try:
        name.encode("utf-8").decode("utf-8")
    except UnicodeError:
        return False
    for part in name.split("/"):
        if part in (".", "..", "") or part.startswith(".") or part == "__MACOSX":
            return False
        if part.rstrip(" .") != part or any(ch in part for ch in '<>"|?*\r\n'):
            return False
        device = part.split(".", 1)[0].upper()
        if device in ("CON", "PRN", "AUX", "NUL"):
            return False
        if len(device) == 4 and (device.startswith("COM") or device.startswith("LPT")) and device[3] in "123456789":
            return False
    return True


def data_file_path(name):
    if not safe_file_path(name):
        return False
    for part in name.lower().split("/"):
        if part == "node_modules":
            return False
    base = os.path.basename(name).lower()
    if (base in ("credentials.json", "tokens.json", "secrets.json", "auth.json", ".env", "id_rsa", "id_ed25519")
            or base.startswith(".env.") or "private_key" in base
            or base.endswith(".pem") or base.endswith(".key")):
        return False
    return True


def contains_private_data(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    return bool(_PRIVATE_LITERAL.search(data)) or (b'"market"' in data and b'"deviceCode"' in data)


def _is_technical_name(name):
    return bool(name) and all(ch.isascii() and (ch.isalnum() or ch in "-_.") for ch in name)


def _code_fence(line):
    if len(line) < 3 or line[0] not in "`~":
        return 0, 0
    n = len(line) - len(line.lstrip(line[0]))
    if n < 3:
        return 0, 0
    return line[0], n


def _first_markdown_title(body):
    fence_char, fence_len = 0, 0
    for line in body:
        content = line.lstrip(" ")
        indented = len(line) - len(content) >= 4 or content.startswith("\t")
        trimmed = line.strip()
        char, n = _code_fence(trimmed)
        if n > 0 and not indented:
            if fence_len == 0:
                fence_char, fence_len = char, n
            elif char == fence_char and n >= fence_len and trimmed.strip(chr(char)) == "":
                fence_len = 0
            continue
        if fence_len > 0 or indented or not trimmed.startswith("# "):
            continue
        title = trimmed[2:].strip()
        closed = title.rstrip("#")
        if closed == "" or closed.rstrip(" \t") != closed:
            title = closed.strip()
        return title
    return ""


def _yaml_scalar(value):
    value = value.strip()
    if value in (">", "|", ">-", "|-", ">+", "|+"):
        return ""
    if len(value) >= 2 and value[0] == '"':
        try:
            import ast
            return ast.literal_eval(value).strip()
        except (ValueError, SyntaxError):
            return value
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1].strip()
    return value


def parse_skill_markdown(data):
    if isinstance(data, bytes):
        text = data.decode("utf-8", "replace")
    else:
        text = data
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    name = description = version = ""
    body_start = 0
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                body_start = index + 1
                front = lines[1:index]
                try:
                    parsed = yaml.safe_load("\n".join(front)) or {}
                    if isinstance(parsed, dict):
                        name = str(parsed.get("name") or "").strip()
                        description = str(parsed.get("description") or "").strip()
                        version = str(parsed.get("version") or "").strip()
                        if not version and isinstance(parsed.get("metadata"), dict):
                            version = str(parsed["metadata"].get("version") or "").strip()
                except yaml.YAMLError:
                    pass
                metadata_indent = -1
                for line in front:
                    trimmed = line.strip()
                    indent = len(line) - len(line.lstrip(" \t"))
                    if indent == 0:
                        metadata_indent = -1
                    if ":" not in trimmed:
                        continue
                    key, _, value = trimmed.partition(":")
                    key = key.strip()
                    value = _yaml_scalar(value)
                    if value == "":
                        if indent == 0 and key == "metadata":
                            metadata_indent = indent
                        continue
                    if indent == 0 and key == "name" and not name:
                        name = value
                    elif indent == 0 and key == "description" and not description:
                        description = value
                    elif indent == 0 and key == "version" and not version:
                        version = value
                    elif indent == 0 and key == "metadata":
                        metadata_indent = indent
                    elif metadata_indent >= 0 and indent > metadata_indent and key == "version" and not version:
                        version = value
                break
    body = lines[body_start:]
    technical_name = name.strip()
    display = name.strip()
    if _is_technical_name(display):
        title = _first_markdown_title(body)
        if any("一" <= ch <= "鿿" for ch in title) and _rune_count(title) <= MAX_NAME_RUNES:
            display = title
    if not display:
        display = _first_markdown_title(body)
    if not description:
        paragraph = []
        for line in body:
            trimmed = line.strip()
            if trimmed == "":
                if paragraph:
                    break
                continue
            if trimmed.startswith("#") or trimmed.startswith("```"):
                continue
            paragraph.append(trimmed)
        description = fit_runes(" ".join(paragraph), MAX_DESCRIPTION_RUNES)
    return {"name": fit_runes(display.strip(), MAX_NAME_RUNES),
            "technical_name": technical_name,
            "description": fit_runes(description.strip(), MAX_DESCRIPTION_RUNES),
            "version": version.strip()[:64]}


def finalize_skill_archive(files, metadata):
    if "SKILL.md" not in files:
        raise AppError(400, "技能包入口必须是 SKILL.md")
    if not metadata.get("name"):
        raise AppError(400, "SKILL.md 缺少 name，且无法从标题推断")
    if not metadata.get("description"):
        raise AppError(400, "SKILL.md 缺少 description，且无法从正文推断")
    if _rune_count(metadata["name"]) > MAX_NAME_RUNES:
        raise AppError(400, "技能名称超过长度限制")
    metadata = dict(metadata)
    metadata["description"] = fit_runes(metadata["description"], MAX_DESCRIPTION_RUNES)
    hasher = hashlib.sha256()
    total = 0
    for path in sorted_skill_paths(files):
        content = files[path]
        total += len(content)
        if total > MAX_PACKAGE_BYTES:
            raise AppError(400, "技能包解压后不能超过 200MB")
        hasher.update(path.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(content)
        hasher.update(b"\0")
    return {"files": files, "metadata": metadata, "content_hash": hasher.hexdigest(), "total_bytes": total}


def archive_from_markdown(data, fallback_name, fallback_description, extra_files=None):
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not data or len(data) > MAX_PACKAGE_BYTES:
        raise AppError(400, "Markdown 文件为空、过大或不是 UTF-8")
    try:
        data.decode("utf-8")
    except UnicodeError as e:
        raise AppError(400, "Markdown 文件为空、过大或不是 UTF-8") from e
    metadata = parse_skill_markdown(data)
    if not metadata["name"]:
        metadata["name"] = (fallback_name or "").strip()
    if not metadata["description"]:
        metadata["description"] = (fallback_description or "").strip()
    files = {}
    for path, content in (extra_files or {}).items():
        if path == "SKILL.md":
            continue
        files[path] = content if isinstance(content, bytes) else content.encode("utf-8")
    files["SKILL.md"] = data
    return finalize_skill_archive(files, metadata)


def _normalize_archive_root(raw, subdir):
    if not raw:
        raise AppError(400, "技能包为空")
    paths = sorted_skill_paths(raw)
    first_parts = paths[0].split("/", 1)
    if len(first_parts) == 2:
        wrapper = first_parts[0] + "/"
        if all(p.startswith(wrapper) for p in paths):
            raw = {p[len(wrapper):]: c for p, c in raw.items()}
    subdir = (subdir or "").strip().replace("\\", "/").strip("/")
    if subdir:
        normalized = normalize_skill_path(subdir)
        prefix = normalized + "/"
        filtered = {p[len(prefix):]: c for p, c in raw.items() if p.startswith(prefix)}
        if not filtered and "/" not in normalized:
            matched = _match_subdir_by_skill_id(raw, normalized)
            if matched == ".":
                nested = [os.path.dirname(p) + "/" for p in sorted_skill_paths(raw)
                          if p != "SKILL.md" and os.path.basename(p) == "SKILL.md"]
                filtered = {p: c for p, c in raw.items()
                            if not any(p.startswith(np) for np in nested)}
            elif matched:
                mp = matched + "/"
                filtered = {p[len(mp):]: c for p, c in raw.items() if p.startswith(mp)}
        if not filtered:
            raise AppError(400, "GitHub 子目录不存在或为空")
        raw = filtered
    skill_roots = []
    for path in raw:
        if path == "SKILL.md":
            skill_roots = [""]
            break
        if os.path.basename(path) == "SKILL.md":
            skill_roots.append(os.path.dirname(path))
    if not skill_roots:
        raise AppError(400, "技能包中缺少 SKILL.md")
    if len(skill_roots) > 1:
        raise AppError(400, "技能包包含多个 SKILL.md，请指定单个技能目录")
    root = skill_roots[0]
    files = {}
    for path, content in raw.items():
        if root:
            prefix = root + "/"
            if not path.startswith(prefix):
                continue
            path = path[len(prefix):]
        files[path] = content
    return files


def _match_subdir_by_skill_id(raw, skill_id):
    for path in sorted_skill_paths(raw):
        if os.path.basename(path) != "SKILL.md":
            continue
        directory = os.path.dirname(path)
        if directory != "." and os.path.basename(directory).lower() == skill_id.lower():
            return directory
        parsed = parse_skill_markdown(raw[path])
        if parsed["technical_name"].lower() == skill_id.lower() or parsed["name"].lower() == skill_id.lower():
            return directory
    return ""


def archive_from_zip(data, subdir):
    try:
        reader = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise AppError(400, "ZIP 文件无法解析") from e
    raw = {}
    total = 0
    with reader:
        for entry in reader.infolist():
            if entry.is_dir():
                continue
            mode = entry.external_attr >> 16
            if mode & 0o170000 == 0o120000 or (mode & 0o170000 not in (0, 0o100000)):
                raise AppError(400, "技能包不能包含软链接或特殊文件")
            entry_path = normalize_skill_path(entry.filename)
            if entry_path.startswith("__MACOSX/") or os.path.basename(entry_path) == ".DS_Store":
                continue
            if entry_path in raw:
                raise AppError(400, "技能包包含重复文件路径")
            content = reader.read(entry)
            total += len(content)
            if total > MAX_PACKAGE_BYTES:
                raise AppError(400, "技能包解压后不能超过 200MB")
            raw[entry_path] = content
    files = _normalize_archive_root(raw, subdir)
    metadata = parse_skill_markdown(files["SKILL.md"])
    return finalize_skill_archive(files, metadata)


def encode_skill_archive(files):
    """Python 权威 canonical ZIP：排序路径、固定 1980 时间戳、0600 模式、deflate。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as writer:
        for path in sorted_skill_paths(files):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o600 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            writer.writestr(info, files[path])
    return buffer.getvalue()


def skill_file_kind(path):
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


def skill_file_mime(path, content):
    import mimetypes
    if path == "SKILL.md" or path.lower().endswith(".md"):
        return "text/markdown; charset=utf-8"
    detected = mimetypes.guess_type(path.lower())[0]
    if detected:
        return detected
    if isinstance(content, bytes):
        try:
            content.decode("utf-8")
            return "text/plain; charset=utf-8"
        except UnicodeError:
            return "application/octet-stream"
    return "application/octet-stream"


def content_digest(files):
    hasher = hashlib.sha256()
    for path in sorted_skill_paths(files):
        hasher.update(path.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(files[path])
        hasher.update(b"\0")
    return hasher.hexdigest()