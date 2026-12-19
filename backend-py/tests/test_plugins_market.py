"""插件市场域测试（请求构建/响应解析/镜像链/版本比较/精选 pin/出站白名单，假 fetcher）。"""
import json

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains.plugins import market as plugins_market


def test_validate_market_outbound_url_allowlist():
    plugins_market.validate_market_outbound_url("https://registry.npmmirror.com/x")
    plugins_market.validate_market_outbound_url("https://cdn.jsdelivr.net/gh/x")
    with pytest.raises(AppError):
        plugins_market.validate_market_outbound_url("http://registry.npmmirror.com/x")
    with pytest.raises(AppError):
        plugins_market.validate_market_outbound_url("https://evil.example.com/x")
    plugins_market.validate_market_outbound_url("http://127.0.0.1:18090/x", allow_loopback=True)


def test_search_endpoint_npmmirror_plain_text():
    url = plugins_market.search_endpoint("https://registry.npmmirror.com", "demo")
    assert "text=demo%20opendesign-plugin" in url and "keywords" not in url


def test_search_endpoint_npmjs_keywords():
    url = plugins_market.search_endpoint("https://registry.npmjs.org", "")
    assert "keywords%3Aopendesign-plugin" in url


def test_parse_npm_search_filters_and_installed():
    payload = {"objects": [
        {"package": {"name": "@opendesign/plugin-demo", "version": "1.2.0", "description": "Demo plugin",
                     "keywords": ["opendesign-plugin"], "publisher": {"username": "alice"}}},
        {"package": {"name": "unrelated", "version": "1.0.0", "keywords": ["other"]}},
    ]}
    items = plugins_market.parse_npm_search(payload, "demo", {"opendesign-plugin-demo": "enabled"})
    assert len(items) == 1
    assert items[0]["id"] == "opendesign-plugin-demo"
    assert items[0]["installed"] is True and items[0]["enabled"] is True
    assert items[0]["author"] == "alice"


def test_is_opendesign_market_npm_package():
    assert plugins_market.is_opendesign_market_npm_package("@opendesign/plugin-x", ["opendesign-plugin"]) is True
    assert plugins_market.is_opendesign_market_npm_package("some-pkg", ["pi-package"]) is True
    assert plugins_market.is_opendesign_market_npm_package("opendesign-plugin-catalog", []) is False
    assert plugins_market.is_opendesign_market_npm_package("random", ["other"]) is False


def test_merge_market_items_dedup():
    a = [{"id": "x", "v": 1}]
    b = [{"id": "x", "v": 2}, {"id": "y", "v": 3}]
    merged = plugins_market.merge_market_items(a, b)
    assert [m["id"] for m in merged] == ["x", "y"]
    assert merged[0]["v"] == 1


def test_readme_mirror_expansion():
    raw = "https://raw.githubusercontent.com/o/r/main/README.md"
    china = plugins_market.expand_readme_mirror_urls(raw, "", "https://registry.npmmirror.com")
    assert china[0] == "https://cdn.jsdelivr.net/gh/o/r@main/README.md"
    assert china[1] == raw
    assert plugins_market.github_tree_url_to_raw_readme("https://github.com/o/r/tree/dev/sub") == \
        "https://raw.githubusercontent.com/o/r/dev/sub/README.md"


def test_newer_version():
    assert plugins_market.newer_version("1.2.0", "1.1.9") is True
    assert plugins_market.newer_version("1.2.0", "1.2.0") is False
    assert plugins_market.newer_version("v2.0.0", "1.9.9") is True
    assert plugins_market.newer_version("1.2.0-beta", "1.1.0") is True
    assert plugins_market.newer_version("garbage", "1.0.0") is False
    assert plugins_market.parse_version_core("1.2") is None


def test_pinned_curated_entries():
    raw = json.dumps({"plugins": [
        {"id": "demo", "packageName": "@opendesign/plugin-demo", "version": "1.0.0",
         "tarball": "https://x/t.tgz", "sha256": "a" * 64},
        {"id": "nopin", "packageName": "@opendesign/plugin-nopin", "version": "1.0.0", "tarball": "", "sha256": ""},
        {"id": "badsha", "packageName": "@opendesign/plugin-bad", "tarball": "https://x/b.tgz", "sha256": "zz"},
    ]}).encode()
    pinned = plugins_market.pinned_curated_entries(raw)
    assert "@opendesign/plugin-demo" in pinned and "demo" in pinned
    assert "@opendesign/plugin-nopin" not in pinned
    assert "@opendesign/plugin-bad" not in pinned


def test_check_updates_with_fake_fetcher():
    curated = json.dumps({"plugins": [
        {"id": "curated", "packageName": "@opendesign/plugin-curated", "version": "2.0.0",
         "tarball": "https://x/c.tgz", "sha256": "b" * 64}]}).encode()

    def fetcher(url, accept):
        if url.endswith("/@opendesign/plugin-npm/latest"):
            return 200, json.dumps({"name": "@opendesign/plugin-npm", "version": "3.1.0"}).encode()
        return 404, b""

    client = plugins_market.MarketClient(fetcher=fetcher)
    records = [
        {"id": "curated", "version": "1.0.0", "packageSpec": "@opendesign/plugin-curated", "source": "package"},
        {"id": "npm", "version": "3.0.0", "packageSpec": "@opendesign/plugin-npm", "source": "package"},
        {"id": "current", "version": "3.1.0", "packageSpec": "@opendesign/plugin-npm", "source": "package"},
        {"id": "github", "version": "1.0.0", "packageSpec": "github:o/r", "source": "package"},
    ]
    check = client.check_updates(records, "", curated)
    updates = {u["id"]: u for u in check["updates"]}
    assert updates["curated"]["latest"] == "2.0.0" and updates["curated"]["official"] is True
    assert updates["npm"]["latest"] == "3.1.0"
    assert "current" in check["upToDate"]
    assert "github" not in updates and "github" not in check["upToDate"]


def test_npm_package_name_and_spec():
    assert plugins_market.npm_package_name("@opendesign/plugin-demo@1.0.0") == ("@opendesign/plugin-demo", True)
    assert plugins_market.npm_package_name("github:o/r") == ("", False)
    assert plugins_market.spec_names_version("@opendesign/plugin-demo@1.0.0") is True
    assert plugins_market.spec_names_version("@opendesign/plugin-demo") is False