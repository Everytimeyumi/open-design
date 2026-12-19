"""插件注册表存储域测试（进程内 sqlite，无 HTTP/mock_upstream）。"""
import hashlib
import io
import json
import pathlib
import sqlite3
import zipfile

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains.plugins import registry as plugins_registry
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


def _record(plugin_id, **extra):
    base = {"id": plugin_id, "manifest": {"metadata": {"id": plugin_id, "version": "1.0.0"}},
            "source": "package", "installedAt": "2026-01-01 00:00:00.000000+00:00",
            "updatedAt": "2026-01-01 00:00:00.000000+00:00"}
    base.update(extra)
    return base


def _package(plugin_id="a"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as writer:
        writer.writestr("manifest.json", json.dumps({
            "metadata": {"id": plugin_id, "version": "1.0.0", "name": plugin_id},
            "contributes": {"providers": []},
        }))
        writer.writestr("assets/logo.png", b"logo")
    return buffer.getvalue()


def _canonical_record(blob, plugin_id="a"):
    sha = hashlib.sha256(blob).hexdigest()
    return _record(plugin_id, packagePath=f"{sha}.opendesign-plugin", packageSha256=sha), sha


def _persist(conn, records):
    with conn:
        conn.execute(
            "INSERT INTO system_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
            (plugins_registry.REGISTRY_SETTING_KEY, json.dumps(records), "2026-01-01 00:00:00+00:00"),
        )


def test_load_registry_empty(conn):
    records, found = plugins_registry.load_registry(conn)
    assert records == [] and found is False


def test_commit_and_load_registry(conn):
    plugins_registry.commit_plugin_registry(conn, [_record("a"), _record("b")])
    records, found = plugins_registry.load_registry(conn)
    assert found is True
    assert [r["id"] for r in records] == ["a", "b"]
    assert plugins_registry.registry_record(conn, "a")["id"] == "a"
    assert plugins_registry.registry_record(conn, "missing") is None


def test_commit_with_platform_upsert(conn):
    plugins_registry.commit_plugin_registry(
        conn, [_record("a")], platform={"pluginId": "a", "available": True, "updatedBy": "u1"})
    state = plugins_registry.platform_state(conn, "a")
    assert state == {"pluginId": "a", "available": True, "updatedBy": "u1"}
    plugins_registry.commit_plugin_registry(
        conn, [_record("a")], platform={"pluginId": "a", "available": False, "updatedBy": "u2"})
    assert plugins_registry.platform_state(conn, "a")["available"] is False
    assert plugins_registry.platform_state(conn, "a")["updatedBy"] == "u2"


def test_commit_delete_plugin_states(conn):
    plugins_registry.commit_plugin_registry(conn, [_record("a"), _record("b")])
    plugins_registry.save_user_plugin_state(conn, "u1", "a", True)
    plugins_registry.save_plugin_platform_state(conn, "a", True, "u1")
    plugins_registry.commit_plugin_registry(conn, [_record("b")], delete_id="a")
    assert plugins_registry.platform_state(conn, "a") is None
    assert plugins_registry.user_plugin_state(conn, "u1", "a") is None
    assert [r["id"] for r in plugins_registry.load_registry(conn)[0]] == ["b"]


def test_user_plugin_state_upsert(conn):
    plugins_registry.save_user_plugin_state(conn, "u1", "a", True)
    assert plugins_registry.user_plugin_state(conn, "u1", "a")["enabled"] is True
    plugins_registry.save_user_plugin_state(conn, "u1", "a", False)
    assert plugins_registry.user_plugin_state(conn, "u1", "a")["enabled"] is False
    rows = conn.execute("SELECT COUNT(*) FROM user_plugin_states WHERE user_id='u1' AND plugin_id='a'").fetchone()
    assert rows[0] == 1


def test_enabled_plugin_user_counts(conn):
    plugins_registry.save_user_plugin_state(conn, "u1", "a", True)
    plugins_registry.save_user_plugin_state(conn, "u2", "a", True)
    plugins_registry.save_user_plugin_state(conn, "u3", "a", False)
    plugins_registry.save_user_plugin_state(conn, "u1", "b", True)
    assert plugins_registry.enabled_plugin_user_counts(conn) == {"a": 2, "b": 1}


def test_delete_plugin_states(conn):
    plugins_registry.save_user_plugin_state(conn, "u1", "a", True)
    plugins_registry.save_plugin_platform_state(conn, "a", True)
    plugins_registry.delete_plugin_states(conn, "a")
    assert plugins_registry.user_plugin_state(conn, "u1", "a") is None
    assert plugins_registry.platform_state(conn, "a") is None


def test_package_bytes_sha256_verify(conn, tmp_path):
    blob = _package()
    record, sha = _canonical_record(blob)
    pkg_dir = plugins_registry.package_dir(tmp_path)
    pkg_dir.mkdir(parents=True)
    (pkg_dir / record["packagePath"]).write_bytes(blob)
    plugins_registry.commit_plugin_registry(conn, [record])
    assert plugins_registry.package_bytes(conn, tmp_path, "a") == blob
    assert sha == hashlib.sha256(blob).hexdigest()


def test_package_bytes_checksum_mismatch(conn, tmp_path):
    blob = _package()
    record, _ = _canonical_record(blob)
    pkg_dir = plugins_registry.package_dir(tmp_path)
    pkg_dir.mkdir(parents=True)
    (pkg_dir / record["packagePath"]).write_bytes(b"actual")
    plugins_registry.commit_plugin_registry(conn, [record])
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_package_checksum_mismatch"


def test_package_bytes_corrupt_zip_with_matching_hash_fails_closed(conn, tmp_path):
    blob = b"not-a-zip"
    record, _ = _canonical_record(blob)
    pkg_dir = plugins_registry.package_dir(tmp_path)
    pkg_dir.mkdir(parents=True)
    (pkg_dir / record["packagePath"]).write_bytes(blob)
    plugins_registry.commit_plugin_registry(conn, [record])
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_package_corrupt"


def test_package_bytes_missing_canonical_file_fails_closed(conn, tmp_path):
    record, _ = _canonical_record(_package())
    plugins_registry.commit_plugin_registry(conn, [record])
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_package_not_found"


def test_missing_sha_and_plugin_record_fail_closed(conn, tmp_path):
    blob = _package()
    sha = hashlib.sha256(blob).hexdigest()
    with pytest.raises(AppError) as exc:
        plugins_registry.commit_plugin_registry(conn, [_record(
            "a", packagePath=f"{sha}.opendesign-plugin")])
    assert exc.value.reason == "plugin_package_checksum_mismatch"
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "missing")
    assert exc.value.reason == "plugin_not_found"


@pytest.mark.parametrize("suffix", ["other.zip", "a.opendesign-plugin", "../escape.opendesign-plugin"])
def test_unsupported_package_names_rejected_without_writes(conn, tmp_path, suffix):
    blob = _package()
    sha = hashlib.sha256(blob).hexdigest()
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    unrelated = package_dir / "unrelated.zip"
    unrelated.write_bytes(b"keep")
    with pytest.raises(AppError) as exc:
        plugins_registry.commit_plugin_registry(conn, [_record(
            "a", packagePath=suffix, packageSha256=sha, packageDir=str(tmp_path / "plugins" / "a"))])
    assert exc.value.reason == "plugin_file_path_invalid"
    assert plugins_registry.load_registry(conn) == ([], False)
    assert unrelated.read_bytes() == b"keep"


def test_canonical_name_hash_mismatch_rejected(conn):
    with pytest.raises(AppError) as exc:
        plugins_registry.commit_plugin_registry(conn, [_record(
            "a", packagePath=f"{'0' * 64}.opendesign-plugin", packageSha256="1" * 64)])
    assert exc.value.reason == "plugin_file_path_invalid"


def test_persisted_traversal_reference_rejected_on_read(conn, tmp_path):
    _persist(conn, [_record("a", packagePath="../escape.opendesign-plugin", packageSha256="0" * 64)])
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_file_path_invalid"


def test_package_symlink_escape_rejected(conn, tmp_path):
    blob = _package()
    record, _ = _canonical_record(blob)
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(blob)
    (package_dir / record["packagePath"]).symlink_to(outside)
    _persist(conn, [record])
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_file_path_invalid"


def test_package_permission_failure_is_closed(conn, tmp_path, monkeypatch):
    blob = _package()
    record, _ = _canonical_record(blob)
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    (package_dir / record["packagePath"]).write_bytes(blob)
    _persist(conn, [record])

    def denied(*args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(plugins_registry.os, "open", denied)
    with pytest.raises(AppError) as exc:
        plugins_registry.package_bytes(conn, tmp_path, "a")
    assert exc.value.reason == "plugin_package_unreadable"


def test_upload_temporary_package_is_canonicalized(conn, tmp_path):
    blob = _package()
    sha = hashlib.sha256(blob).hexdigest()
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    source = package_dir / "a.zip"
    source.write_bytes(blob)
    install_root = tmp_path / "plugins" / "a"
    install_root.mkdir(parents=True)
    record = _record("a", source="uploaded", packagePath=source.name, packageSha256=sha,
                     packageDir=str(install_root))
    plugins_registry.commit_plugin_registry(conn, [record])

    assert not source.exists()
    assert (package_dir / f"{sha}.opendesign-plugin").read_bytes() == blob
    saved = plugins_registry.registry_record(conn, "a")
    assert saved["packagePath"] == f"{sha}.opendesign-plugin"
    assert plugins_registry.package_bytes(conn, tmp_path, "a") == blob


@pytest.mark.parametrize("target_existed", [False, True])
def test_database_failure_rolls_back_package_and_registry(conn, tmp_path, target_existed):
    old = _record("old")
    plugins_registry.commit_plugin_registry(conn, [old])
    before = conn.execute("SELECT value_json FROM system_settings WHERE key=?",
                          (plugins_registry.REGISTRY_SETTING_KEY,)).fetchone()[0]
    blob = _package()
    sha = hashlib.sha256(blob).hexdigest()
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    source = package_dir / "a.zip"
    source.write_bytes(blob)
    target = package_dir / f"{sha}.opendesign-plugin"
    if target_existed:
        target.write_bytes(blob)
    install_root = tmp_path / "plugins" / "a"
    install_root.mkdir(parents=True)
    record = _record("a", source="uploaded", packagePath=source.name, packageSha256=sha,
                     packageDir=str(install_root))
    conn.execute("CREATE TRIGGER reject_registry BEFORE UPDATE ON system_settings "
                 "WHEN OLD.key='plugin_registry' BEGIN SELECT RAISE(ABORT, 'reject'); END")
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError):
        plugins_registry.commit_plugin_registry(conn, [old, record])

    assert source.read_bytes() == blob
    assert target.exists() is target_existed
    if target_existed:
        assert target.read_bytes() == blob
    assert conn.execute("SELECT value_json FROM system_settings WHERE key=?",
                        (plugins_registry.REGISTRY_SETTING_KEY,)).fetchone()[0] == before
    assert record["packagePath"] == "a.zip"


def test_all_upload_packages_are_prevalidated_before_any_rename(conn, tmp_path):
    blob = _package()
    sha = hashlib.sha256(blob).hexdigest()
    package_dir = plugins_registry.package_dir(tmp_path)
    package_dir.mkdir(parents=True)
    source = package_dir / "a.zip"
    source.write_bytes(blob)
    install_root = tmp_path / "plugins" / "a"
    install_root.mkdir(parents=True)
    valid = _record("a", source="uploaded", packagePath=source.name, packageSha256=sha,
                    packageDir=str(install_root))
    invalid = _record("b", packagePath="b.unknown", packageSha256="0" * 64)
    with pytest.raises(AppError):
        plugins_registry.commit_plugin_registry(conn, [valid, invalid])
    assert source.read_bytes() == blob
    assert not (package_dir / f"{sha}.opendesign-plugin").exists()
    assert plugins_registry.load_registry(conn) == ([], False)
