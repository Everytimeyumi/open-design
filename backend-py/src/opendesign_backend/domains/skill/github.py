"""GitHub 技能安装/同步。

base URL 可经 OPENDESIGN_GITHUB_API_URL / OPENDESIGN_GITHUB_CODELOAD_URL 覆盖（仅 loopback
测试基地址放行），便于 mock 比对。主路径走 codeload zip + 提交校验（ZIP 注释与顶层
目录后缀须等于 commit SHA）。第三方镜像/tree-SHA 回退按 Python 权威简化为主路径。
"""
import io
import os
import re
import zipfile
from urllib.parse import urlparse, quote

import httpx

from ...kernel.errors import AppError
from ..skill import archive as skill_archive
DEFAULT_API_BASE = "https://api.github.com"
DEFAULT_CODELOAD_BASE = "https://codeload.github.com"
_ALLOWED_HOSTS = {"api.github.com", "codeload.github.com", "github.com", "raw.githubusercontent.com",
                  "objects.githubusercontent.com", "release-assets.githubusercontent.com",
                  "gh-proxy.com", "ghfast.top"}
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")


def _api_base():
    return (os.environ.get("OPENDESIGN_GITHUB_API_URL") or DEFAULT_API_BASE).rstrip("/")


def _codeload_base():
    return (os.environ.get("OPENDESIGN_GITHUB_CODELOAD_URL") or DEFAULT_CODELOAD_BASE).rstrip("/")


def _is_test_base(parsed):
    for current, default in ((_api_base(), DEFAULT_API_BASE), (_codeload_base(), DEFAULT_CODELOAD_BASE)):
        if not current or current == default:
            continue
        base = urlparse(current)
        if base.hostname in ("127.0.0.1", "localhost", "::1") and parsed.scheme == base.scheme and parsed.netloc == base.netloc:
            return True
    return False


def _validate_outbound(raw_url):
    parsed = urlparse((raw_url or "").strip())
    if not parsed.hostname or parsed.username or parsed.fragment:
        raise AppError(400, "无效的 GitHub 资源地址")
    if _is_test_base(parsed):
        return parsed
    if parsed.scheme != "https":
        raise AppError(400, "GitHub 资源地址必须使用 HTTPS")
    if parsed.hostname.lower() not in _ALLOWED_HOSTS:
        raise AppError(400, f"不允许访问未授权的 GitHub 资源域名 {parsed.hostname!r}")
    return parsed


def parse_github_skill_url(raw_url, requested_ref, requested_subdir):
    try:
        target = urlparse((raw_url or "").strip())
    except ValueError as e:
        raise AppError(400, "请输入公开的 https://github.com 仓库地址") from e
    if target.scheme != "https" or (target.hostname or "").lower() != "github.com" or target.username:
        raise AppError(400, "请输入公开的 https://github.com 仓库地址")
    parts = target.path.strip("/").split("/")
    if len(parts) < 2:
        raise AppError(400, "GitHub 地址必须包含 owner/repository")
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    ref = (requested_ref or "").strip()
    subdir = (requested_subdir or "").strip().replace("\\", "/").strip("/")
    if len(parts) >= 4 and parts[2] == "tree":
        if not ref:
            ref = parts[3]
        if not subdir and len(parts) > 4:
            subdir = "/".join(parts[4:])
    if len(parts) > 2 and parts[2] != "tree":
        raise AppError(400, "GitHub 地址必须指向仓库根目录或 tree 子目录")
    if not owner or not repo:
        raise AppError(400, "GitHub 仓库地址无效")
    return {"owner": owner, "repo": repo, "ref": ref, "subdir": subdir}


def _github_json(client, target):
    _validate_outbound(target)
    res = client.get(target, headers={"Accept": "application/vnd.github+json", "User-Agent": "OpenDesign/1.0"})
    if res.status_code < 200 or res.status_code >= 300:
        raise OSError(f"读取 GitHub 信息失败: HTTP {res.status_code}")
    return res.json()


def _verify_commit_zip(data, commit_sha):
    want = (commit_sha or "").strip().lower()
    if not _HEX40.match(want):
        raise OSError("GitHub 未返回有效提交版本")
    try:
        reader = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise OSError("下载内容不是有效 ZIP") from e
    with reader:
        if not reader.infolist():
            raise OSError("GitHub 技能包为空")
        if (reader.comment or b"").decode("utf-8", "replace").strip().lower() != want:
            raise OSError("GitHub 技能包提交校验失败")
        root_prefix = ""
        has_files = False
        for entry in reader.infolist():
            prefix, _, rest = entry.filename.partition("/")
            if len(prefix) < 41 or prefix[-41] != "-":
                raise OSError("GitHub 技能包目录缺少提交后缀")
            suffix = prefix[-40:]
            if not _HEX40.match(suffix) or suffix.lower() != want:
                raise OSError("GitHub 技能包目录提交校验失败")
            if not root_prefix:
                root_prefix = prefix
            elif prefix != root_prefix:
                raise OSError("GitHub 技能包包含不一致的顶层目录")
            if rest and not entry.is_dir():
                has_files = True
        if not has_files:
            raise OSError("GitHub 技能包未包含任何文件")


def fetch_github_skill_archive(spec):
    api_base = _api_base()
    resolved_ref = spec["ref"]
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        if not resolved_ref:
            repo_info = _github_json(client, f"{api_base}/repos/{quote(spec['owner'])}/{quote(spec['repo'])}")
            resolved_ref = repo_info.get("default_branch", "")
        try:
            commit_info = _github_json(client, f"{api_base}/repos/{quote(spec['owner'])}/{quote(spec['repo'])}/commits/{quote(resolved_ref)}")
            commit_sha = commit_info.get("sha", "")
        except (OSError, httpx.HTTPError):
            if _HEX40.match(resolved_ref or ""):
                commit_sha = resolved_ref.lower()
            else:
                raise
        if not commit_sha:
            raise OSError("GitHub 未返回提交版本")
        download_url = f"{_codeload_base()}/{quote(spec['owner'])}/{quote(spec['repo'])}/zip/{quote(commit_sha)}"
        _validate_outbound(download_url)
        res = client.get(download_url, headers={"User-Agent": "OpenDesign/1.0"})
        if res.status_code < 200 or res.status_code >= 300:
            raise OSError(f"下载 GitHub 技能失败: HTTP {res.status_code}")
        data = res.content[:skill_archive.MAX_PACKAGE_BYTES + 1]
        if len(data) > skill_archive.MAX_PACKAGE_BYTES:
            raise AppError(400, "GitHub 技能包超过 200MB")
        _verify_commit_zip(data, commit_sha)
    archive = skill_archive.archive_from_zip(data, spec["subdir"])
    canonical_url = f"https://github.com/{spec['owner']}/{spec['repo']}"
    return archive, commit_sha, canonical_url, resolved_ref


def install_github_skill(conn, data_dir, user_id, req):
    from .. import skills as skills_domain
    spec = parse_github_skill_url(req.get("url"), req.get("ref"), req.get("subdir"))
    try:
        archive, commit, canonical_url, resolved_ref = fetch_github_skill_archive(spec)
    except AppError:
        raise
    except (OSError, httpx.HTTPError, ValueError) as e:
        raise AppError(502, "GitHub 技能读取失败，请检查仓库地址和网络") from e
    return skills_domain.create_skill_from_archive(
        conn, data_dir, user_id, archive,
        {"tag": req.get("tag"), "isPrivate": req.get("isPrivate")},
        "github", canonical_url, resolved_ref, spec["subdir"], commit, bool(req.get("autoUpdate")))


def sync_github_skill(conn, data_dir, user_id, skill_id):
    from .. import skills as skills_domain
    skill = skills_domain.owned_skill(conn, user_id, skill_id)
    if skill["source_type"] != "github":
        raise AppError(400, "只有 GitHub 技能可以同步")
    now = skills_domain._db_now()
    try:
        spec = parse_github_skill_url(skill["source_url"], skill["source_ref"], skill["source_subdir"])
        archive, commit, canonical_url, resolved_ref = fetch_github_skill_archive(spec)
    except AppError as e:
        conn.execute("UPDATE skills SET sync_status=?,sync_error=?,last_checked_at=?,updated_at=? WHERE id=?",
                     ("failed", e.message, now, now, skill_id))
        conn.commit()
        raise
    except (OSError, httpx.HTTPError, ValueError) as e:
        conn.execute("UPDATE skills SET sync_status=?,sync_error=?,last_checked_at=?,updated_at=? WHERE id=?",
                     ("failed", str(e), now, now, skill_id))
        conn.commit()
        raise AppError(502, "GitHub 技能同步失败，请稍后重试") from e
    if commit == skill["source_commit"]:
        conn.execute("UPDATE skills SET sync_status=?,sync_error=?,last_checked_at=?,updated_at=? WHERE id=?",
                     ("synced", "", now, now, skill_id))
        conn.commit()
        return skills_domain.skill_detail(conn, skill_id)
    skill["name"] = archive["metadata"]["name"]
    skill["description"] = archive["metadata"]["description"]
    conn.execute("UPDATE skills SET name=?,description=? WHERE id=?",
                 (skill["name"], skill["description"], skill_id))
    skills_domain.add_skill_archive_version(conn, data_dir, skill, archive, "github",
                                            canonical_url, resolved_ref, spec["subdir"], commit,
                                            bool(skill["auto_update"]))
    return skills_domain.skill_detail(conn, skill_id)