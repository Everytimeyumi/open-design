"""插件安装/解压/静态文件交付域测试（zip-slip / jailed-read / npm 白名单负例）。"""
import io
import json
import pathlib
import sqlite3
import tarfile
import zipfile

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains.plugins import install as plugins_install, registry as plugins_registry
from opendesign_backend.domains import workspace

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _zip_bytes(entries, symlinks=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
        for name in symlinks:
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "target")
    return buf.getvalue()


def _manifest(plugin_id="demo-plugin", version="1.0.0"):
    return json.dumps({"metadata": {"id": plugin_id, "version": version, "name": "Demo"}})


def _tgz_bytes(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in entries.items():
            data = content.encode() if isinstance(content, str) else content
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# --- npm registry allowlist ---

def test_normalize_npm_registry_allowlist():
    assert plugins_install.normalize_npm_registry("") == plugins_install.NPM_MIRROR_REGISTRY
    assert plugins_install.normalize_npm_registry("https://registry.npmmirror.com") == plugins_install.NPM_MIRROR_REGISTRY
    assert plugins_install.normalize_npm_registry("https://registry.npmjs.org/") == plugins_install.NPMJS_REGISTRY
    with pytest.raises(AppError) as exc:
        plugins_install.normalize_npm_registry("https://evil.example.com")
    assert exc.value.reason == "plugin_registry_unsupported"


# --- zip package parsing + zip-slip ---

def test_parse_plugin_package_valid():
    data = _zip_bytes({"manifest.json": _manifest(), "assets/logo.png": b"png", "README.md": "# hi"})
    parsed = plugins_install.parse_plugin_package(data)
    assert parsed["manifest"]["metadata"]["id"] == "demo-plugin"
    assert set(parsed["files"]) == {"manifest.json", "assets/logo.png", "README.md"}
    assert len(parsed["sha256"]) == 64


def test_parse_plugin_package_zip_slip_parent():
    data = _zip_bytes({"manifest.json": _manifest(), "../escape.txt": b"x"})
    with pytest.raises(AppError) as exc:
        plugins_install.parse_plugin_package(data)
    assert exc.value.reason == "plugin_package_invalid"


def test_parse_plugin_package_absolute_path():
    data = _zip_bytes({"manifest.json": _manifest(), "/etc/passwd": b"x"})
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(data)


def test_parse_plugin_package_backslash():
    data = _zip_bytes({"manifest.json": _manifest(), "assets\\evil.js": b"x"})
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(data)


def test_parse_plugin_package_non_allowlisted_root():
    data = _zip_bytes({"manifest.json": _manifest(), "node_modules/evil.js": b"x"})
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(data)


def test_parse_plugin_package_symlink_rejected():
    data = _zip_bytes({"manifest.json": _manifest()}, symlinks=("assets/link.png",))
    with pytest.raises(AppError) as exc:
        plugins_install.parse_plugin_package(data)
    assert "symlink" in str(exc.value)


def test_parse_plugin_package_duplicate():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", _manifest())
        zf.writestr("README.md", "a")
        zf.writestr("README.md", "b")
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(buf.getvalue())


def test_parse_plugin_package_no_manifest():
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(_zip_bytes({"README.md": "# hi"}))


def test_parse_plugin_package_empty():
    with pytest.raises(AppError):
        plugins_install.parse_plugin_package(b"")


# --- tarball extraction + zip-slip ---

def test_unpack_tarball_valid(tmp_path):
    tgz = tmp_path / "p.tgz"
    tgz.write_bytes(_tgz_bytes({"package/package.json": "{}", "package/index.js": "x"}))
    root = plugins_install.unpack_tarball_to_dir(str(tgz), str(tmp_path))
    assert (pathlib.Path(root) / "package.json").is_file()


def test_unpack_tarball_zip_slip(tmp_path):
    tgz = tmp_path / "p.tgz"
    tgz.write_bytes(_tgz_bytes({"../escape.txt": "x"}))
    with pytest.raises(AppError) as exc:
        plugins_install.unpack_tarball_to_dir(str(tgz), str(tmp_path))
    assert exc.value.reason == "plugin_download_failed"


def test_unpack_tarball_absolute(tmp_path):
    tgz = tmp_path / "p.tgz"
    tgz.write_bytes(_tgz_bytes({"/etc/evil": "x"}))
    with pytest.raises(AppError):
        plugins_install.unpack_tarball_to_dir(str(tgz), str(tmp_path))


# --- jailed static file read ---

def test_resolve_package_file_valid(tmp_path):
    (tmp_path / "client.js").write_text("x")
    path, ct = plugins_install.resolve_package_file(str(tmp_path), "demo", "client.js")
    assert path.endswith("client.js") and ct == "application/javascript; charset=utf-8"


def test_resolve_package_file_traversal(tmp_path):
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_file(str(tmp_path), "demo", "../secret.js")
    assert exc.value.reason == "plugin_file_path_invalid"


def test_resolve_package_file_node_modules_blocked(tmp_path):
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_file(str(tmp_path), "demo", "node_modules/evil.js")
    assert exc.value.reason == "plugin_file_path_invalid"


def test_resolve_package_file_unsupported_type(tmp_path):
    (tmp_path / "evil.exe").write_text("x")
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_file(str(tmp_path), "demo", "evil.exe")
    assert exc.value.reason == "plugin_file_type_unsupported"


def test_resolve_package_file_symlink_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.js").write_text("x")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "link.js").symlink_to(outside / "secret.js")
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_file(str(pkg), "demo", "link.js")
    assert exc.value.reason == "plugin_file_path_invalid"


# --- source resolution ---

def test_resolve_package_source_empty():
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_source("")
    assert exc.value.reason == "plugin_source_required"


def test_resolve_package_source_npm_spec():
    spec, recorded, is_local = plugins_install.resolve_package_source("npm:@opendesign/plugin-demo@1.0.0")
    assert spec == "@opendesign/plugin-demo@1.0.0" and is_local is False


def test_resolve_package_source_invalid_chars():
    with pytest.raises(AppError) as exc:
        plugins_install.resolve_package_source("demo; rm -rf /")
    assert exc.value.reason == "plugin_source_invalid"


def test_parse_github_source_valid():
    parsed = plugins_install.parse_github_source("github:owner/repo@v1#path:sub/dir")
    assert parsed["owner"] == "owner" and parsed["repo"] == "repo" and parsed["ref"] == "v1"
    assert parsed["subPath"] == "sub/dir"
    assert parsed["archiveUrl"] == "https://github.com/owner/repo/archive/v1.tar.gz"


def test_parse_github_source_invalid():
    with pytest.raises(AppError) as exc:
        plugins_install.parse_github_source("github:onlyowner")
    assert exc.value.reason == "plugin_source_invalid"


# --- install / uninstall ---

def test_install_and_uninstall(conn, tmp_path):
    data = _zip_bytes({"manifest.json": _manifest("my-plugin"), "assets/a.png": b"png"})
    view = plugins_install.install_plugin(conn, tmp_path, "u1", data, "my-plugin.zip")
    assert view["id"] == "my-plugin" and view["status"] == "enabled"
    assert plugins_registry.registry_record(conn, "my-plugin")["source"] == "uploaded"
    assert (tmp_path / "plugins" / "my-plugin" / "manifest.json").is_file()
    result = plugins_install.uninstall(conn, tmp_path, "u1", "my-plugin")
    assert result == {"deleted": True}
    assert plugins_registry.registry_record(conn, "my-plugin") is None
    assert not (tmp_path / "plugins" / "my-plugin").exists()


def test_install_reserved_id(conn, tmp_path):
    data = _zip_bytes({"manifest.json": _manifest("editor-shell")})
    with pytest.raises(AppError) as exc:
        plugins_install.install_plugin(conn, tmp_path, "u1", data, "x.zip")
    assert exc.value.reason == "plugin_id_reserved"


def test_uninstall_not_found(conn, tmp_path):
    with pytest.raises(AppError) as exc:
        plugins_install.uninstall(conn, tmp_path, "u1", "missing")
    assert exc.value.reason == "plugin_not_found"