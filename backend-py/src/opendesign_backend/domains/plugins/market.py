"""插件市场。

npm 搜索/精选列表/README 镜像链/查新版本。出站域名白名单 + HTTPS + 重定向重校验。
网络抓取可注入 fetcher（get(url, accept)->(status, body)）以便进程内测试，不依赖 mock_upstream。
"""
import json
import re
from urllib.parse import quote, urlparse

from ...kernel.errors import AppError
from .install import NPM_MIRROR_REGISTRY, NPMJS_REGISTRY, normalize_npm_registry

CURATED_REGISTRY_URL = "https://raw.githubusercontent.com/Sunnyender-org/opendesign-plugins/main/registry.json"
CURATED_REGISTRY_MIRROR_CDN = "https://cdn.jsdelivr.net/gh/Sunnyender-org/opendesign-plugins@main/registry.json"
CURATED_CATALOG_PACKAGE = "opendesign-plugin-catalog"

_ALLOWED_MARKET_HOSTS = {
    "cdn.jsdelivr.net", "raw.githubusercontent.com", "github.com",
    "objects.githubusercontent.com", "release-assets.githubusercontent.com",
    "codeload.github.com", "gh-proxy.com", "ghfast.top",
    "registry.npmmirror.com", "cdn.npmmirror.com", "registry.npmjs.org",
}


def validate_market_outbound_url(raw_url, allow_loopback=False):
    """校验市场出站 URL：HTTPS + 域名白名单（测试可放 loopback）。"""
    try:
        parsed = urlparse((raw_url or "").strip())
    except ValueError:
        raise AppError(400, "无效的市场资源地址")
    if not parsed.hostname or parsed.username is not None:
        raise AppError(400, "无效的市场资源地址")
    host = parsed.hostname.lower()
    if allow_loopback and host in ("127.0.0.1", "localhost") and parsed.scheme in ("http", "https"):
        return parsed
    if parsed.scheme != "https":
        raise AppError(400, "市场远程地址必须使用 HTTPS")
    if host not in _ALLOWED_MARKET_HOSTS:
        raise AppError(400, f'不允许访问未授权的市场域名 "{host}"')
    return parsed


def npm_registry_order(registry):
    if (registry or "").strip().rstrip("/") == NPMJS_REGISTRY:
        return [NPMJS_REGISTRY, NPM_MIRROR_REGISTRY]
    return [NPM_MIRROR_REGISTRY, NPMJS_REGISTRY]


def split_npm_package_spec(spec):
    trimmed = (spec or "").strip()
    if not trimmed:
        return "", ""
    if trimmed.startswith("@"):
        slash = trimmed.find("/")
        if slash < 0:
            return trimmed, ""
        at = trimmed.find("@", slash + 1)
        if at >= 0:
            return trimmed[:at], trimmed[at + 1:].strip()
        return trimmed, ""
    at = trimmed.find("@")
    if at > 0:
        return trimmed[:at], trimmed[at + 1:].strip()
    return trimmed, ""


def npm_package_name(spec):
    spec = (spec or "").strip()
    if not spec or spec.startswith(".") or ":" in spec or spec.startswith("/"):
        return "", False
    name, _ = split_npm_package_spec(spec)
    return name, bool(name)


def spec_names_version(spec):
    _, version = split_npm_package_spec(spec)
    return bool(version) and version != "latest"


def npm_package_path(name):
    trimmed = (name or "").strip()
    if trimmed.startswith("@"):
        parts = trimmed[1:].split("/", 1)
        if len(parts) == 2:
            return "@" + quote(parts[0], safe="") + "/" + quote(parts[1], safe="")
    return quote(trimmed, safe="")


def is_opendesign_market_npm_package(name, keywords):
    lower_name = (name or "").strip().lower()
    if "opendesign-plugin" in lower_name and lower_name != CURATED_CATALOG_PACKAGE:
        return True
    for kw in keywords or []:
        if (kw or "").strip().lower() in ("opendesign-plugin", "pi-package"):
            return True
    return False


def matches_market_query(item, query):
    q = (query or "").strip().lower()
    if not q:
        return True
    manifest = item.get("manifest") or {}
    return any(q in (manifest.get(k) or "").lower()
               for k in ("id", "name", "description")) or q in (item.get("packageSpec") or "").lower()


def merge_market_items(*groups):
    seen = set()
    merged = []
    for group in groups:
        for item in group or []:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            merged.append(item)
    return merged


def search_endpoint(registry, query):
    base = (registry or "").strip().rstrip("/")
    trimmed = (query or "").strip()
    search_term = "opendesign-plugin" if "npmmirror.com" in base else "keywords:opendesign-plugin"
    if trimmed:
        search_term = trimmed + " " + search_term
    return base + "/-/v1/search?text=" + quote(search_term, safe="") + "&size=30"


def parse_npm_search(payload, query, installed=None):
    """解析 npm registry 搜索响应。installed: {id: status}。"""
    installed = installed or {}
    trimmed = (query or "").strip().lower()
    out = []
    for obj in (payload.get("objects") or []):
        pkg = obj.get("package") or {}
        name = pkg.get("name", "")
        keywords = pkg.get("keywords") or []
        if not is_opendesign_market_npm_package(name, keywords):
            continue
        if trimmed:
            description = (pkg.get("description") or "").lower()
            if (trimmed not in name.lower() and trimmed not in description
                    and not any(trimmed in (kw or "").lower() for kw in keywords)):
                continue
        from .catalog import package_id_from_name
        plugin_id = package_id_from_name(name)
        is_installed = plugin_id in installed
        links = pkg.get("links") or {}
        out.append({
            "id": plugin_id, "name": name, "packageName": name,
            "version": pkg.get("version", ""), "description": pkg.get("description", ""),
            "author": (pkg.get("publisher") or {}).get("username", ""),
            "keywords": keywords, "tags": keywords,
            "repository": links.get("repository", ""), "homepage": links.get("homepage", ""),
            "installed": is_installed, "enabled": is_installed and installed[plugin_id] == "enabled",
        })
    return out


def github_tree_url_to_raw_readme(repo_url):
    trimmed = (repo_url or "").strip().removesuffix(".git")
    prefix = "https://github.com/"
    if not trimmed.startswith(prefix):
        return ""
    parts = trimmed[len(prefix):].split("/")
    if len(parts) >= 4 and parts[2] == "tree":
        owner, repo, branch = parts[0], parts[1], parts[3]
        sub = "/".join(parts[4:])
        if sub:
            return f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{sub}/README.md"
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/README.md"
    if len(parts) >= 2:
        return f"https://raw.githubusercontent.com/{parts[0]}/{parts[1]}/main/README.md"
    return ""


def github_raw_to_jsdelivr_url(raw_url):
    prefix = "https://raw.githubusercontent.com/"
    if not (raw_url or "").startswith(prefix):
        return ""
    parts = raw_url[len(prefix):].split("/")
    if len(parts) < 4:
        return ""
    owner, repo, branch = parts[0], parts[1], parts[2]
    file_path = "/".join(parts[3:])
    return f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{file_path}"


def expand_readme_mirror_urls(readme_url, repo_url, registry):
    raw = (readme_url or "").strip()
    if not raw and (repo_url or "").strip():
        raw = github_tree_url_to_raw_readme(repo_url)
    if not raw:
        return []
    is_china = not (registry or "").strip() or "npmmirror.com" in registry
    out = []
    jsd = github_raw_to_jsdelivr_url(raw)
    if jsd and is_china:
        out.append(jsd)
    out.append(raw)
    if jsd and not is_china:
        out.append(jsd)
    return out


def curated_registry_candidate_urls(registry):
    is_china = not (registry or "").strip() or "npmmirror.com" in registry
    if is_china:
        return [CURATED_REGISTRY_MIRROR_CDN, CURATED_REGISTRY_URL]
    return [CURATED_REGISTRY_URL, CURATED_REGISTRY_MIRROR_CDN]


def valid_curated_registry_payload(raw):
    if not raw:
        return False
    try:
        payload = json.loads(raw)
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("plugins") is not None


def _valid_sha256(value):
    return bool(re.fullmatch(r"[0-9a-f]{64}", (value or "").strip().lower()))


def pinned_curated_entries(raw):
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except ValueError:
        return {}
    pinned = {}
    for entry in payload.get("plugins") or []:
        if not (entry.get("tarball") or "").strip() and not (entry.get("mirrorTarball") or "").strip():
            continue
        if not _valid_sha256(entry.get("sha256")):
            continue
        for name in (entry.get("packageName"), entry.get("npm"), entry.get("id")):
            if (name or "").strip():
                pinned[name.strip()] = entry
    return pinned


def parse_version_core(raw):
    core = (raw or "").strip().removeprefix("v")
    cut = re.search(r"[-+]", core)
    if cut:
        core = core[:cut.start()]
    fields = core.split(".")
    if len(fields) != 3:
        return None
    parts = []
    for field in fields:
        if not field.isdigit():
            return None
        parts.append(int(field))
    return tuple(parts)


def newer_version(latest, current):
    a, b = parse_version_core(latest), parse_version_core(current)
    if a is None or b is None:
        return False
    return a > b


def parse_npm_summary(doc):
    """从 packument 文档解析 npm 包摘要。"""
    version = (doc.get("version") or "").strip()
    if not version:
        return None
    from .catalog import package_id_from_name
    name = doc.get("name", "")
    opendesign = doc.get("opendesign") or {}
    author = doc.get("author")
    author_name = author.strip() if isinstance(author, str) else (author or {}).get("name", "").strip() if isinstance(author, dict) else ""
    repository = doc.get("repository")
    repo_url = ""
    if isinstance(repository, str):
        repo_url = repository.strip()
    elif isinstance(repository, dict):
        repo_url = (repository.get("url") or "").strip().removeprefix("git+").removesuffix(".git")
    return {
        "id": package_id_from_name(name), "name": (opendesign.get("name") or name or "").strip(),
        "packageName": name, "version": version, "description": (doc.get("description") or "").strip(),
        "author": author_name, "keywords": doc.get("keywords") or [], "tags": doc.get("keywords") or [],
        "repository": repo_url, "homepage": (doc.get("homepage") or "").strip(),
    }


class MarketClient:
    """fetcher.get(url, accept)->(status, body_bytes) 可注入；默认 HTTPS 白名单 httpx。"""

    def __init__(self, fetcher=None, allow_loopback=False):
        self._fetcher = fetcher or _default_fetcher
        self._allow_loopback = allow_loopback

    def _get(self, url, accept):
        validate_market_outbound_url(url, allow_loopback=self._allow_loopback)
        return self._fetcher(url, accept)

    def search_npm(self, query, registry, installed=None):
        for reg in npm_registry_order(registry):
            try:
                status, body = self._get(search_endpoint(reg, query), "application/json")
            except AppError:
                continue
            if status != 200:
                continue
            try:
                payload = json.loads(body)
            except ValueError:
                continue
            items = parse_npm_search(payload, query, installed)
            if items:
                return items
        return []

    def curated_raw(self, registry):
        for url in curated_registry_candidate_urls(registry):
            try:
                status, body = self._get(url, "application/json")
            except AppError:
                continue
            if status == 200 and valid_curated_registry_payload(body):
                return body
        return b""

    def npm_summary(self, name, registry):
        path = npm_package_path(name)
        for reg in npm_registry_order(registry):
            base = reg.rstrip("/")
            for suffix in ("/" + path + "/latest", "/" + path):
                try:
                    status, body = self._get(base + suffix, "application/json")
                except AppError:
                    continue
                if status != 200:
                    continue
                try:
                    doc = json.loads(body)
                except ValueError:
                    continue
                item = parse_npm_summary(doc)
                if item:
                    return item
        return None

    def readme_text(self, url):
        try:
            status, body = self._get(url, "text/markdown, text/plain;q=0.9")
        except AppError:
            return None
        if status != 200:
            return None
        text = body.decode("utf-8", "replace")
        trimmed = text.strip().lower()
        if not trimmed or trimmed.startswith(("<!doctype html", "<html")):
            return None
        return text

    def check_updates(self, installed_records, registry, curated_raw=b""):
        """检查已装包更新。installed_records: [{id, version, packageSpec, source}]。"""
        registry = normalize_npm_registry(registry) if (registry or "").strip() else NPM_MIRROR_REGISTRY
        pinned = pinned_curated_entries(curated_raw)
        updates, up_to_date = [], []
        for item in installed_records:
            if item.get("source") != "package":
                continue
            name, ok = npm_package_name(item.get("packageSpec"))
            if not ok:
                continue
            latest, official = "", False
            entry = pinned.get(name)
            if entry:
                latest, official = (entry.get("version") or "").strip(), not spec_names_version(item.get("packageSpec"))
            else:
                summary = self.npm_summary(name, registry)
                if summary:
                    latest = summary["version"]
            if parse_version_core(latest) is None:
                continue
            notice = {"id": item["id"], "version": item.get("version", ""), "latest": latest}
            if official:
                notice["official"] = True
            if newer_version(latest, item.get("version", "")):
                updates.append(notice)
            else:
                up_to_date.append(item["id"])
        updates.sort(key=lambda n: n["id"])
        up_to_date.sort()
        return {"updates": updates, "upToDate": up_to_date}


def _default_fetcher(url, accept):
    import httpx
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
        resp = client.get(url, headers={"Accept": accept})
    return resp.status_code, resp.content