import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opendesign_backend.domains.desktop_storage import brand_migration
from opendesign_backend.runtime import storagelocation, workspace_lock


@pytest.fixture()
def brand_root(tmp_path, monkeypatch):
    support = tmp_path / "config"
    monkeypatch.setattr(storagelocation, "config_root", lambda: support)
    for name in ("CANVAS_DESKTOP_STORAGE_ROOT", "CANVAS_DESKTOP_DATA_DIR", "OPENDESIGN_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    return support


def _source(support, name="legacy-source"):
    legacy = support / name
    (legacy / "resources").mkdir(parents=True)
    (legacy / "resources" / "clip.mp4").write_bytes(b"legacy-media")
    (legacy / ".settings-key").write_bytes(b"settings-key")
    return legacy


@pytest.fixture()
def distinct_roots(brand_root, monkeypatch):
    # macOS 默认卷大小写不敏感，不能同时存在 OpenDesign/openDesign；用不同词面验证迁移管线。
    legacy = brand_root / "legacy-source"
    monkeypatch.setattr(storagelocation, "legacy_root", lambda: legacy)
    return brand_root, legacy


def _target(support, scratch=True):
    target = support / "openDesign"
    if scratch:
        (target / "cache" / "tmp").mkdir(parents=True)
    else:
        target.mkdir(parents=True)
    return target


def test_default_and_only_legacy_root(brand_root):
    assert storagelocation.default_root() == brand_root / "openDesign"
    assert storagelocation.legacy_root() == brand_root / "OpenDesign"


def test_exact_open_design_entry_is_discovered_on_case_sensitive_volume(brand_root, monkeypatch):
    legacy = _source(brand_root, "OpenDesign")
    target = brand_root / "openDesign"
    if target.exists():
        pytest.skip("当前文件系统大小写不敏感，两个词面指向同一目录")
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    assert brand_migration.plan([]) == {"source": str(legacy), "target": str(target), "root": str(target)}


@pytest.mark.parametrize("target_kind", ["scratch", "empty", "missing"])
def test_exact_case_root_migrates_with_snapshot_and_pointer(distinct_roots, monkeypatch, target_kind):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support, scratch=target_kind == "scratch") if target_kind != "missing" else support / "openDesign"
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    migration = brand_migration.plan([])

    assert migration == {"source": str(legacy), "target": str(target), "root": str(target)}
    progress = brand_migration.execute(migration)
    assert progress["phase"] == "done"
    assert (target / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert (target / ".settings-key").read_bytes() == b"settings-key"
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert storagelocation.resolve(str(target)) == str(target)
    pointer = json.loads((target / "storage-location.json").read_text())
    assert pointer["dataDir"] == str(target)
    assert pointer["previousDir"] == str(legacy)
    assert pointer["previousFiles"]["resources/clip.mp4"]


@pytest.mark.parametrize("name", ["UnknownLegacy", "OPENDESIGN", "opendesign-old"])
def test_unknown_or_wrong_case_roots_are_ignored_and_preserved(brand_root, name, monkeypatch):
    unknown = brand_root / name
    (unknown / "resources").mkdir(parents=True)
    (unknown / "resources" / "clip.mp4").write_bytes(b"unknown-media")
    target = _target(brand_root)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    assert brand_migration.plan([]) is None
    assert (unknown / "resources" / "clip.mp4").read_bytes() == b"unknown-media"
    assert not (target / "storage-location.json").exists()


def test_explicit_data_dir_is_readable_and_blocks_migration(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    explicit = support / "explicit"
    explicit.mkdir()
    (explicit / "kept.txt").write_text("explicit")
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    resolved = storagelocation.resolve_desktop(["--data-dir", str(explicit)])

    assert resolved == (str(explicit), "")
    assert storagelocation.resolve(str(explicit)) == str(explicit)
    assert brand_migration.plan(["--data-dir", str(explicit)]) is None
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert not (target / "storage-location.json").exists()


@pytest.mark.parametrize("env_name", ["CANVAS_DESKTOP_DATA_DIR", "OPENDESIGN_DATA_DIR"])
def test_explicit_env_data_dir_remains_readable(distinct_roots, monkeypatch, env_name):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    explicit = support / "explicit"
    explicit.mkdir()
    (explicit / "kept.txt").write_text("explicit")
    monkeypatch.setenv(env_name, str(explicit))
    assert storagelocation.resolve_desktop([]) == (str(explicit), "")
    assert brand_migration.plan([]) is None
    assert storagelocation.default_data_dir() == str(explicit)
    assert storagelocation.resolve(str(explicit)) == str(explicit)
    assert not (target / "storage-location.json").exists()


def test_nonempty_target_blocks_migration(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support, scratch=False)
    (target / "existing.txt").write_text("keep")
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    assert brand_migration.plan([]) is None
    assert (target / "existing.txt").read_text() == "keep"


@pytest.mark.parametrize("source_kind", ["missing", "empty", "corrupt-pointer", "external-pointer", "nested-pointer", "symlink"])
def test_no_usable_case_root_blocks_migration(distinct_roots, monkeypatch, source_kind):
    support, legacy = distinct_roots
    target = _target(support)
    if source_kind == "empty":
        legacy.mkdir()
    elif source_kind == "corrupt-pointer":
        legacy.mkdir()
        (legacy / "storage-location.json").write_text("{broken")
    elif source_kind == "external-pointer":
        external = support / "explicit"
        external.mkdir()
        (external / "kept.txt").write_text("keep")
        legacy.mkdir()
        (legacy / "storage-location.json").write_text(json.dumps({"dataDir": str(external)}))
    elif source_kind == "nested-pointer":
        nested = legacy / "nested"
        nested.mkdir(parents=True)
        (nested / "kept.txt").write_text("keep")
        (legacy / "storage-location.json").write_text(json.dumps({"dataDir": str(nested)}))
    elif source_kind == "symlink":
        external = support / "external-source"
        external.mkdir()
        (external / "kept.txt").write_text("keep")
        legacy.symlink_to(external, target_is_directory=True)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    assert brand_migration.plan([]) is None
    assert not (target / "storage-location.json").exists()
    if source_kind == "external-pointer":
        assert (external / "kept.txt").read_text() == "keep"
        assert (legacy / "storage-location.json").is_file()
    elif source_kind == "nested-pointer":
        assert (nested / "kept.txt").read_text() == "keep"
        assert (legacy / "storage-location.json").is_file()
    elif source_kind == "symlink":
        assert (external / "kept.txt").read_text() == "keep"
        assert legacy.is_symlink()


def test_source_permission_failure_blocks_migration(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    real_listdir = brand_migration.os.listdir

    def denied(path):
        if str(path) == str(legacy):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(brand_migration.os, "listdir", denied)
    assert brand_migration.plan([]) is None
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert not (target / "storage-location.json").exists()


@pytest.mark.parametrize("argv", [["--data-dir"], ["--data-dir", "relative"], ["--data-dir=/"]])
def test_invalid_explicit_data_dir_rejected_without_migration(distinct_roots, monkeypatch, argv):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    with pytest.raises(ValueError):
        brand_migration.plan(argv)
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert not (target / "storage-location.json").exists()


def test_corrupt_target_pointer_surfaces_without_touching_source(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    pointer = target / "storage-location.json"
    pointer.write_text("{broken")
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    with pytest.raises(ValueError, match="存储目录设置损坏"):
        brand_migration.plan([])
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert pointer.read_text() == "{broken"


def test_target_pointer_to_external_directory_blocks_migration(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    external = support / "explicit"
    external.mkdir()
    (target / "storage-location.json").write_text(json.dumps({"dataDir": str(external)}))
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))

    assert brand_migration.plan([]) is None
    assert not list(external.iterdir())


def test_workspace_lock_failure_does_not_touch_target(distinct_roots, monkeypatch):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    migration = brand_migration.plan([])
    lock = workspace_lock.acquire(str(legacy))
    try:
        with pytest.raises(workspace_lock.WorkspaceLockedError):
            brand_migration.execute(migration)
    finally:
        lock.close()

    assert (target / "cache" / "tmp").is_dir()
    assert not (target / "storage-location.json").exists()
    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"


@pytest.mark.parametrize("stage", ["copy", "verify", "save"])
def test_migration_failure_preserves_source_and_never_writes_pointer(distinct_roots, monkeypatch, stage):
    support, legacy = distinct_roots
    _source(support, legacy.name)
    target = _target(support)
    monkeypatch.setenv("CANVAS_DESKTOP_STORAGE_ROOT", str(target))
    migration = brand_migration.plan([])

    def fail(*args, **kwargs):
        raise OSError(f"{stage} failed")

    if stage == "copy":
        monkeypatch.setattr(brand_migration, "copy_closed_workspace", fail)
    elif stage == "verify":
        monkeypatch.setattr(brand_migration, "verify_snapshot", fail)
    else:
        monkeypatch.setattr(brand_migration, "save_migration", fail)

    with pytest.raises(OSError, match=f"{stage} failed"):
        brand_migration.execute(migration)

    assert (legacy / "resources" / "clip.mp4").read_bytes() == b"legacy-media"
    assert (legacy / ".settings-key").read_bytes() == b"settings-key"
    assert not (target / "storage-location.json").exists()
    assert not list(target.parent.glob(".opendesign-migrate-*"))
