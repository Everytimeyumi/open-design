"""诊断预览 EstimatedBytes 公式与截断标志测试。"""
from datetime import datetime, timezone

from opendesign_backend.domains.diagnostics import export as ex
from opendesign_backend.domains.diagnostics import collect as col


def _collection(**counts):
    window = {"From": datetime(2026, 1, 1, tzinfo=timezone.utc), "To": datetime(2026, 1, 8, tzinfo=timezone.utc)}
    c = {"Window": window, "Collectors": {}, "Truncated": False}
    for key in ("CanvasBindings", "ClientEvents", "Tasks", "TaskLogs", "APICalls", "BackendEvents",
                "AssistantTurns", "AssistantEvidence", "Resources"):
        c[key] = [{}] * counts.get(key, 0)
    if "updateLogText" in counts:
        c["UpdateLog"] = {"status": "available", "lines": 1, "truncated": False, "Text": counts["updateLogText"]}
    return c


def test_estimated_bytes_formula():
    c = _collection(CanvasBindings=2, ClientEvents=3, Tasks=4, TaskLogs=5, APICalls=6,
                    BackendEvents=7, AssistantTurns=8, AssistantEvidence=9, Resources=10, updateLogText="x" * 100)
    p = ex.preview(c)
    expected = (2048 + (100 + 256) + 2 * 600 + 3 * 420 + 4 * 620 + 5 * 700 + 6 * 520
                + 7 * 400 + 8 * 300 + 9 * 400 + 10 * 320)
    assert p["estimatedBytes"] == expected
    assert p["taskCount"] == 4
    assert p["apiCallCount"] == 6
    assert p["clientEventLimit"] == 500
    assert p["canvasBindingCount"] == 2
    assert p["updateLog"]["lines"] == 1
    assert "Text" not in p["updateLog"]


def test_estimated_bytes_empty():
    p = ex.preview(_collection())
    assert p["estimatedBytes"] == 2048
    assert p["willTruncate"] is False
    assert "updateLog" not in p


def test_will_truncate_flag():
    c = _collection()
    c["Truncated"] = True
    assert ex.preview(c)["willTruncate"] is True


def test_window_normalization_errors():
    now = datetime(2026, 1, 8, tzinfo=timezone.utc)
    import pytest
    from opendesign_backend.kernel.errors import AppError
    with pytest.raises(AppError, match="诊断开始时间格式无效"):
        col.normalize_window("not-a-date", "", now)
    with pytest.raises(AppError, match="诊断结束时间格式无效"):
        col.normalize_window("", "bad", now)
    with pytest.raises(AppError, match="诊断时间范围无效"):
        col.normalize_window("2026-01-08T00:00:00Z", "2026-01-01T00:00:00Z", now)
    with pytest.raises(AppError, match="诊断时间范围不能超过 7 天"):
        col.normalize_window("2025-12-01T00:00:00Z", "2026-01-08T00:00:00Z", now)


def test_window_clamps_to_now_and_default():
    now = datetime(2026, 1, 8, tzinfo=timezone.utc)
    w = col.normalize_window("", "2027-01-01T00:00:00Z", now)
    assert w["To"] == now
    w2 = col.normalize_window("", "", now)
    assert (w2["To"] - w2["From"]).days == 7