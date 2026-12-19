"""环境自检测试。"""
import os
from pathlib import Path

from opendesign_backend.domains.diagnostics import environment as env


def _check(report, check_id):
    return next(c for c in report["checks"] if c["id"] == check_id)


def test_no_workspace_skipped():
    report = env.inspect("")
    assert _check(report, "workspace")["status"] == "skipped"
    assert report["catalog"]["cases"]
    assert report["os"] and report["arch"]


def test_full_check_matrix_pass(tmp_path):
    (tmp_path / "tmp").mkdir()
    (tmp_path / "downloads").mkdir()
    report = env.inspect(str(tmp_path), free_bytes=lambda p: 2 << 30, ffmpeg_path="/usr/bin/true",
                         proxy_status={"mode": "direct", "autoConfigOnly": False})
    assert _check(report, "storage-write")["status"] == "pass"
    assert _check(report, "disk-space")["status"] == "pass"
    assert _check(report, "directory-tmp")["status"] == "pass"
    assert _check(report, "directory-downloads")["status"] == "pass"
    assert _check(report, "depth-model")["status"] == "skipped"
    assert _check(report, "proxy")["status"] == "pass"
    ids = [c["id"] for c in report["checks"]]
    assert ids == ["storage-write", "disk-space", "directory-tmp", "directory-downloads", "media-tool", "depth-model", "proxy"]


def test_disk_space_warning_and_unknown(tmp_path):
    report = env.inspect(str(tmp_path), free_bytes=lambda p: 100)
    assert _check(report, "disk-space")["status"] == "warning"

    def boom(p):
        raise OSError("no stat")
    report = env.inspect(str(tmp_path), free_bytes=boom)
    assert _check(report, "disk-space")["status"] == "unknown"


def test_missing_dir_warning_then_repair(tmp_path):
    report = env.inspect(str(tmp_path), repair=False)
    assert _check(report, "directory-tmp")["status"] == "warning"
    report = env.inspect(str(tmp_path), repair=True)
    assert _check(report, "directory-tmp")["status"] == "repaired"
    assert (tmp_path / "tmp").is_dir()
    assert _check(report, "directory-downloads")["status"] == "repaired"


def test_symlink_dir_error_never_replaced(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "tmp"
    link.symlink_to(target)
    report = env.inspect(str(tmp_path), repair=True)
    assert _check(report, "directory-tmp")["status"] == "error"
    assert link.is_symlink()


def test_non_dir_error(tmp_path):
    (tmp_path / "tmp").write_text("file")
    report = env.inspect(str(tmp_path), repair=True)
    assert _check(report, "directory-tmp")["status"] == "error"


def test_media_tool_warning_when_missing(tmp_path):
    report = env.inspect(str(tmp_path), ffmpeg_path="")
    assert _check(report, "media-tool")["status"] == "warning"


def test_depth_model_size_check(tmp_path):
    model = tmp_path / env._DEPTH_MODEL_REL
    model.parent.mkdir(parents=True)
    model.write_bytes(b"x" * 10)
    report = env.inspect(str(tmp_path))
    assert _check(report, "depth-model")["status"] == "warning"


def test_proxy_auto_config_warning(tmp_path):
    report = env.inspect(str(tmp_path), proxy_status={"mode": "auto", "autoConfigOnly": True})
    assert _check(report, "proxy")["status"] == "warning"


def test_unopenable_workspace_error(tmp_path):
    report = env.inspect(str(tmp_path / "does-not-exist"))
    assert _check(report, "workspace")["status"] == "error"