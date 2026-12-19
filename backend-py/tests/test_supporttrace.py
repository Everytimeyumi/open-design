"""supporttrace 录制器/journal 覆盖度与压实保真（backendEvents 覆盖度比对关键）。"""
from datetime import datetime, timedelta, timezone

import pytest

from opendesign_backend.domains import supporttrace as st


def _now():
    return datetime.now(timezone.utc)


def test_start_end_events_and_complete_coverage(tmp_path):
    rec = st.Recorder(str(tmp_path))
    trace_id, span_id, finish = rec.start("generation.request", {"UserID": "owner1", "TaskID": "t1"})
    assert len(trace_id) == 32 and len(span_id) == 16
    finish("")
    now = _now()
    snap, err = rec.snapshot("owner1", now - timedelta(hours=1), now + timedelta(hours=1))
    assert err is None
    assert snap["coverage"]["status"] == "complete"
    assert snap["coverage"]["dropped"] == 0
    phases = [e["Phase"] for e in snap["events"]]
    assert phases == ["start", "end"]
    assert snap["events"][1]["Status"] == "ok"


def test_error_reason_records_error_status(tmp_path):
    rec = st.Recorder(str(tmp_path))
    _, _, finish = rec.start("http.request", {"UserID": "owner1"})
    finish("http_500")
    now = _now()
    snap, _ = rec.snapshot("owner1", now - timedelta(hours=1), now + timedelta(hours=1))
    end = [e for e in snap["events"] if e["Phase"] == "end"][0]
    assert end["Status"] == "error"
    assert end["Reason"] == "http_500"


def test_invalid_owner_snapshot_unavailable(tmp_path):
    rec = st.Recorder(str(tmp_path))
    snap, err = rec.snapshot("", None, None)
    assert err is not None
    assert snap["coverage"]["status"] == "unavailable"


def test_secret_fields_rejected_and_counted(tmp_path):
    rec = st.Recorder(str(tmp_path))
    # UserID containing a secret marker is cleaned to "" → rejected, drop counted.
    rec.start("http.request", {"UserID": "password123"})
    now = _now()
    snap, _ = rec.snapshot("password123", now - timedelta(hours=1), now + timedelta(hours=1))
    assert snap["events"] == []


def test_retention_compaction_drops_expired(tmp_path):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    clock = {"now": base}
    rec = st.Recorder(str(tmp_path), now=lambda: clock["now"])
    _, _, finish = rec.start("http.request", {"UserID": "owner1"})
    finish("")
    # Advance beyond 7-day retention; a new append triggers compaction dropping the old.
    clock["now"] = base + timedelta(days=8)
    _, _, finish2 = rec.start("http.request", {"UserID": "owner1"})
    finish2("")
    snap, _ = rec.snapshot("owner1", base - timedelta(days=1), base + timedelta(days=9))
    assert snap["coverage"]["dropped"] >= 1
    assert snap["coverage"]["status"] in ("partial", "truncated")
    assert all(e["Timestamp"] >= base + timedelta(days=1) for e in snap["events"])


def test_cross_owner_nested_start_rejected(tmp_path):
    rec = st.Recorder(str(tmp_path))
    parent = {"UserID": "owner1"}
    trace_id, span_id, finish = rec.start("http.request", {"UserID": "owner2"}, parent=parent)
    assert trace_id == ""  # rejected, no scope transferred
    finish("")
    now = _now()
    snap, _ = rec.snapshot("owner2", now - timedelta(hours=1), now + timedelta(hours=1))
    assert snap["events"] == []