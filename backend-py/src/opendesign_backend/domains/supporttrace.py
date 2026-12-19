"""本地有界诊断证据录制器。

只记录诊断标识与机器可读结果，不调度/重试/恢复业务，不记录请求体/提示词/凭据/媒体 URL。
journal 的覆盖度计数/压实/快照按同一套语义实现（backendEvents 覆盖度比对关键）；
trace/span ID 用 OTel 兼容格式在本地生成，start 同步落盘、end 记时长与状态。
"""
import json
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..kernel.timestamps import format_ts, parse_ts

DEFAULT_MAX_BYTES = 8 << 20
DEFAULT_RETENTION = timedelta(hours=7 * 24)
MAX_LINE_BYTES = 4096
MAX_OWNERS = 128
MAX_COVERAGE_BYTES = 64 << 10

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,127}$")
_MACHINE_NAME = re.compile(r"^[a-z][a-z0-9_.]{0,95}$")
_SECRET_MARKERS = ("password", "secret", "authorization", "bearer", "api_key", "access_token", "refresh_token")
_FIELD_KEYS = ("UserID", "RequestID", "TaskID", "CanvasID", "NodeID", "SessionID", "TurnID", "OperationID", "Reason")
_FIELD_JSON = {"UserID": "userId", "RequestID": "requestId", "TaskID": "taskId", "CanvasID": "canvasId",
               "NodeID": "nodeId", "SessionID": "sessionId", "TurnID": "turnId", "OperationID": "operationId", "Reason": "reason"}


def _now():
    return datetime.now(timezone.utc)


def safe_value(value, machine=False):
    value = value or ""
    valid = bool(_MACHINE_NAME.match(value) if machine else _IDENTIFIER.match(value))
    if not valid:
        return ""
    lower = value.lower()
    if any(marker in lower for marker in _SECRET_MARKERS):
        return ""
    if lower.startswith("sk-") or lower.startswith("sk_") or value.startswith("eyJ"):
        return ""
    return value


def clean_fields(fields):
    return {key: safe_value(fields.get(key, ""), machine=(key == "Reason")) for key in _FIELD_KEYS}


def merge_fields(parent, fields):
    merged = dict(parent)
    for key in _FIELD_KEYS:
        if fields.get(key):
            merged[key] = fields[key]
    return merged


def _hex_id(length):
    return secrets.token_hex(length // 2)


def _random_id():
    return secrets.token_hex(16)


def _event_to_json(event):
    out = {}
    for key in _FIELD_KEYS:
        value = event.get(key, "")
        if value:
            out[_FIELD_JSON[key]] = value
    out["id"] = event["ID"]
    out["timestamp"] = format_ts(event["Timestamp"])
    out["name"] = event["Name"]
    out["phase"] = event["Phase"]
    out["launchId"] = event["LaunchID"]
    for key, json_key in (("TraceID", "traceId"), ("SpanID", "spanId"), ("ParentSpanID", "parentSpanId")):
        if event.get(key):
            out[json_key] = event[key]
    if event.get("DurationMs"):
        out["durationMs"] = event["DurationMs"]
    if event.get("Status"):
        out["status"] = event["Status"]
    return out


def _event_from_json(raw):
    event = {key: raw.get(_FIELD_JSON[key], "") for key in _FIELD_KEYS}
    event["ID"] = raw.get("id", "")
    event["Timestamp"] = parse_ts(raw.get("timestamp", ""))
    event["Name"] = raw.get("name", "")
    event["Phase"] = raw.get("phase", "")
    event["LaunchID"] = raw.get("launchId", "")
    event["TraceID"] = raw.get("traceId", "")
    event["SpanID"] = raw.get("spanId", "")
    event["ParentSpanID"] = raw.get("parentSpanId", "")
    event["DurationMs"] = raw.get("durationMs", 0)
    event["Status"] = raw.get("status", "")
    return event


def _hex_ok(value, length):
    return len(value) == length and all(c in "0123456789abcdef" for c in value)


def _valid_event(event):
    if not event.get("UserID") or clean_fields(event) != {k: event.get(k, "") for k in _FIELD_KEYS}:
        return False
    if event.get("Timestamp") is None or not safe_value(event.get("Name", ""), True) or not safe_value(event.get("ID", "")) or not safe_value(event.get("LaunchID", "")):
        return False
    if event.get("Phase") not in ("start", "end", "event"):
        return False
    if event.get("TraceID") and not _hex_ok(event["TraceID"], 32):
        return False
    if event.get("SpanID") and not _hex_ok(event["SpanID"], 16):
        return False
    if event.get("ParentSpanID") and not _hex_ok(event["ParentSpanID"], 16):
        return False
    return event.get("Status", "") in ("", "ok", "error")


def _regular_file(path):
    """Return size if regular file, raise FileNotFoundError if absent, ValueError if non-regular."""
    info = os.lstat(path)
    import stat as _stat
    if not _stat.S_ISREG(info.st_mode):
        raise ValueError("support trace file is not regular")
    return info.st_size


def _read_bounded(path, limit):
    size = _regular_file(path)
    if size > limit:
        raise ValueError("support trace metadata exceeded byte limit")
    with open(path, "rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("support trace metadata exceeded byte limit")
    return data


def _write_atomic(path, data):
    try:
        _regular_file(path)
    except FileNotFoundError:
        pass
    temp = path + ".tmp"
    try:
        _regular_file(temp)
    except FileNotFoundError:
        pass
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if os.path.exists(temp):
            os.replace(temp, path)


def _extend_range(bounds, at):
    at = at.astimezone(timezone.utc)
    lo, hi = bounds
    if lo is None or at < lo:
        lo = at
    if hi is None or at > hi:
        hi = at
    return (lo, hi)


def _range_intersects(first, last, from_dt, to_dt):
    return first is None or last is None or (first <= to_dt and last >= from_dt)


def _reversed_range(first, last):
    return first is not None and last is not None and first > last


class _OwnerCoverage:
    def __init__(self, user_id):
        self.user_id = user_id
        self.dropped = 0
        self.write_errors = 0
        self.dropped_range = (None, None)
        self.errors_range = (None, None)

    def to_json(self):
        out = {"userId": self.user_id, "dropped": self.dropped, "writeErrors": self.write_errors}
        if self.dropped_range[0] is not None:
            out["droppedFrom"] = format_ts(self.dropped_range[0])
        if self.dropped_range[1] is not None:
            out["droppedTo"] = format_ts(self.dropped_range[1])
        if self.errors_range[0] is not None:
            out["errorsFrom"] = format_ts(self.errors_range[0])
        if self.errors_range[1] is not None:
            out["errorsTo"] = format_ts(self.errors_range[1])
        return out

    @classmethod
    def from_json(cls, raw):
        owner = cls(raw.get("userId", ""))
        owner.dropped = raw.get("dropped", 0)
        owner.write_errors = raw.get("writeErrors", 0)
        owner.dropped_range = (parse_ts(raw.get("droppedFrom", "")), parse_ts(raw.get("droppedTo", "")))
        owner.errors_range = (parse_ts(raw.get("errorsFrom", "")), parse_ts(raw.get("errorsTo", "")))
        return owner


class Journal:
    def __init__(self, data_dir, *, now=None, max_bytes=DEFAULT_MAX_BYTES, retention=DEFAULT_RETENTION):
        if not data_dir:
            raise ValueError("support trace data directory is required")
        directory = Path(data_dir) / "support-traces"
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir():
            raise ValueError("support trace directory must be a directory")
        os.chmod(directory, 0o700)
        self.path = str(directory / "events.jsonl")
        self.state_path = str(directory / "coverage.json")
        self.max_bytes = max_bytes
        self.retention = retention
        self.now = now or _now
        self.size = 0
        self.oldest = None
        self.owners = []
        self.incomplete = False
        self.state_dirty = False
        self.last_state_attempt = None
        self._load_state()
        self.compact(False)

    def _load_state(self):
        try:
            data = _read_bounded(self.state_path, MAX_COVERAGE_BYTES)
            raw = json.loads(data)
            owners = raw.get("owners", [])
            if len(owners) > MAX_OWNERS:
                raise ValueError
            self.owners = [_OwnerCoverage.from_json(o) for o in owners]
            self.incomplete = bool(raw.get("incomplete", False))
            for owner in self.owners:
                if not owner.user_id or safe_value(owner.user_id) != owner.user_id or owner.dropped < 0 or owner.write_errors < 0 \
                        or _reversed_range(*owner.dropped_range) or _reversed_range(*owner.errors_range):
                    self.incomplete = True
                    self.owners = []
                    break
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            self.incomplete = True
            self.owners = []
        for path in (self.path + ".tmp", self.state_path + ".tmp"):
            try:
                _regular_file(path)
                self.incomplete = True
                os.remove(path)
            except FileNotFoundError:
                pass
            except (ValueError, OSError):
                self.incomplete = True
        if self.incomplete:
            self._save_state()

    def _owner(self, user_id):
        for owner in self.owners:
            if owner.user_id == user_id:
                return owner
        if len(self.owners) == MAX_OWNERS:
            self.incomplete = True
            self.owners = self.owners[1:]
        owner = _OwnerCoverage(user_id)
        self.owners.append(owner)
        return owner

    def _save_state(self):
        self.state_dirty = True
        self.last_state_attempt = self.now()
        data = json.dumps({"owners": [o.to_json() for o in self.owners],
                           **({"incomplete": True} if self.incomplete else {})}, ensure_ascii=False).encode() + b"\n"
        try:
            _write_atomic(self.state_path, data)
            self.state_dirty = False
            return None
        except OSError as err:
            return err

    def _record_drop(self, user_id, at, count):
        owner = self._owner(user_id)
        owner.dropped += count
        owner.dropped_range = _extend_range(owner.dropped_range, at)

    def drop(self, user_id, count):
        self._record_drop(user_id, self.now(), count)
        if self._save_state() is not None:
            owner = self._owner(user_id)
            owner.write_errors += 1
            owner.errors_range = _extend_range(owner.errors_range, self.now())
            self.incomplete = True

    def _failed_write(self, user_id):
        owner = self._owner(user_id)
        owner.write_errors += 1
        owner.errors_range = _extend_range(owner.errors_range, self.now())
        self._save_state()

    def append(self, event, durable):
        data = json.dumps(_event_to_json(event), ensure_ascii=False).encode()
        if len(data) + 1 > MAX_LINE_BYTES:
            self.drop(event.get("UserID", ""), 1)
            return
        data += b"\n"
        try:
            self.size = _regular_file(self.path)
        except FileNotFoundError:
            if self.size != 0:
                self.incomplete = True
                self.size = 0
                self._save_state()
        except (ValueError, OSError):
            self._failed_write(event.get("UserID", ""))
            return
        if self.size + len(data) > self.max_bytes or (self.oldest is not None and self.oldest < self.now() - self.retention):
            try:
                self.compact(self.size + len(data) > self.max_bytes)
            except OSError:
                self._failed_write(event.get("UserID", ""))
                return
        if len(data) > self.max_bytes:
            self.drop(event.get("UserID", ""), 1)
            return
        try:
            fd = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "ab") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(data)
                if durable:
                    handle.flush()
                    os.fsync(handle.fileno())
        except OSError:
            self._failed_write(event.get("UserID", ""))
            return
        self.size += len(data)
        if self.oldest is None:
            self.oldest = event["Timestamp"]
        if self.state_dirty and self.last_state_attempt is not None and self.now() - self.last_state_attempt >= timedelta(seconds=1):
            self._save_state()

    def _read_events(self):
        try:
            size = _regular_file(self.path)
        except FileNotFoundError:
            return [], 0, None
        except (ValueError, OSError) as err:
            return [], 0, err
        self.size = size
        with open(self.path, "rb") as handle:
            raw = handle.read(self.max_bytes + 1)
        unterminated = size > 0 and not raw.endswith(b"\n")
        events = []
        corrupt = 0
        offset = 0
        for line in raw.split(b"\n"):
            if not line:
                continue
            offset += len(line) + 1
            try:
                event = _event_from_json(json.loads(line))
                if (unterminated and offset >= size) or not _valid_event(event):
                    corrupt += 1
                    continue
                events.append(event)
            except (ValueError, TypeError):
                corrupt += 1
        if len(raw) > self.max_bytes:
            corrupt += 1
        return events, corrupt, None

    def compact(self, full):
        events, corrupt, read_err = self._read_events()
        if corrupt != 0 or read_err is not None:
            self.incomplete = True
            self._save_state()
        if read_err is not None:
            return events
        cutoff = self.now() - self.retention
        kept = []
        encoded = []
        size = 0
        for event in events:
            if event["Timestamp"] < cutoff:
                self._record_drop(event["UserID"], event["Timestamp"], 1)
                continue
            data = json.dumps(_event_to_json(event), ensure_ascii=False).encode() + b"\n"
            kept.append(event)
            encoded.append(data)
            size += len(data)
        if full:
            while size > self.max_bytes * 3 // 4 and kept:
                self._record_drop(kept[0]["UserID"], kept[0]["Timestamp"], 1)
                size -= len(encoded[0])
                kept, encoded = kept[1:], encoded[1:]
        self.oldest = None
        for event in kept:
            if self.oldest is None or event["Timestamp"] < self.oldest:
                self.oldest = event["Timestamp"]
        if len(kept) == len(events) and corrupt == 0:
            return kept
        if self._save_state() is not None:
            self.incomplete = True
            return events
        try:
            _write_atomic(self.path, b"".join(encoded))
        except OSError:
            self.incomplete = True
            return events
        self.size = size
        return kept

    def snapshot(self, user_id, from_dt, to_dt):
        events = self.compact(False)
        if from_dt is None:
            from_dt = self.now() - self.retention
        if to_dt is None:
            to_dt = self.now()
            for event in events:
                if event["UserID"] == user_id and event["Timestamp"] > to_dt:
                    to_dt = event["Timestamp"]
        result_events = []
        coverage = {"status": "complete", "records": 0, "dropped": 0, "writeErrors": 0, "bytes": 0,
                    "retentionHours": int(self.retention.total_seconds() // 3600), "maxBytes": self.max_bytes}
        cov_from = cov_to = None
        for event in events:
            if event["UserID"] != user_id or event["Timestamp"] < self.now() - self.retention \
                    or (from_dt is not None and event["Timestamp"] < from_dt) or (to_dt is not None and event["Timestamp"] > to_dt):
                continue
            result_events.append(event)
            coverage["bytes"] += len(json.dumps(_event_to_json(event), ensure_ascii=False).encode()) + 1
            stamp = event["Timestamp"]
            if cov_from is None or stamp < cov_from:
                cov_from = stamp
            if cov_to is None or stamp > cov_to:
                cov_to = stamp
        for owner in self.owners:
            if owner.user_id == user_id:
                if _range_intersects(*owner.dropped_range, from_dt, to_dt):
                    coverage["dropped"] = owner.dropped
                if _range_intersects(*owner.errors_range, from_dt, to_dt):
                    coverage["writeErrors"] = owner.write_errors
        coverage["records"] = len(result_events)
        if cov_from is not None:
            coverage["from"] = cov_from
        if cov_to is not None:
            coverage["to"] = cov_to
        if self.incomplete or coverage["dropped"] != 0 or coverage["writeErrors"] != 0:
            coverage["status"] = "partial"
        return {"events": result_events, "coverage": coverage}

    def sync(self):
        self._save_state()
        try:
            _regular_file(self.path)
        except FileNotFoundError:
            return
        fd = os.open(self.path, os.O_WRONLY, 0o600)
        with os.fdopen(fd, "ab") as handle:
            os.fsync(handle.fileno())


class Recorder:
    """诊断元数据录制器；start 同步落盘 start 检查点，finish 写 end（含时长/状态）。"""

    def __init__(self, data_dir, *, now=None):
        self.journal = Journal(data_dir, now=now)
        self.launch_id = _random_id()
        self.closed = False
        self._lock = threading.Lock()
        self.now = now or _now

    def enabled(self):
        with self._lock:
            return not self.closed

    def _reject(self, owner):
        with self._lock:
            if not self.closed and owner:
                self.journal.drop(owner, 1)

    def _record(self, event, durable):
        with self._lock:
            if not self.closed:
                self.journal.append(event, durable)

    def _fields(self, parent, name, fields):
        clean = clean_fields(fields)
        if parent.get("UserID") and clean.get("UserID") and parent["UserID"] != clean["UserID"]:
            self._reject(parent["UserID"])
            return None
        if fields.get("UserID") and not clean.get("UserID"):
            return None
        merged = merge_fields(parent, clean)
        if not merged.get("UserID") or not safe_value(name, True):
            self._reject(merged.get("UserID", ""))
            return None
        if {key: fields.get(key, "") for key in _FIELD_KEYS} != clean:
            self._reject(merged["UserID"])
        return merged

    def start(self, name, fields, parent=None):
        """Return (trace_id, span_id, finish(reason)). finish writes the end event once."""
        parent = parent or {}
        if not self.enabled():
            return "", "", lambda reason: None
        if parent.get("UserID") and fields.get("UserID") and parent["UserID"] != fields["UserID"]:
            self._reject(parent["UserID"])
            return "", "", lambda reason: None
        merged = self._fields(parent, name, fields)
        if merged is None:
            return "", "", lambda reason: None
        trace_id = parent.get("TraceID") or _hex_id(32)
        span_id = _hex_id(16)
        parent_span_id = parent.get("SpanID", "")
        started = self.now()
        self._record({**merged, "ID": _random_id(), "Timestamp": started, "Name": name, "Phase": "start",
                      "LaunchID": self.launch_id, "TraceID": trace_id, "SpanID": span_id, "ParentSpanID": parent_span_id}, True)
        done = []

        def finish(reason=""):
            if done:
                return
            done.append(True)
            status = "ok"
            clean_reason = ""
            if reason:
                clean_reason = safe_value(reason, True)
                if not clean_reason:
                    self._reject(merged["UserID"])
                    clean_reason = "diagnostic_reason_rejected"
                status = "error"
            ended = self.now()
            duration = max(0, int((ended - started).total_seconds() * 1000))
            event = {**merged, "ID": _random_id(), "Timestamp": ended, "Name": name, "Phase": "end",
                     "LaunchID": self.launch_id, "TraceID": trace_id, "SpanID": span_id, "ParentSpanID": parent_span_id,
                     "DurationMs": duration, "Status": status}
            if clean_reason:
                event["Reason"] = clean_reason
            self._record(event, False)

        return trace_id, span_id, finish

    def event(self, name, fields, parent=None):
        if not self.enabled():
            return
        merged = self._fields(parent or {}, name, fields)
        if merged is None:
            return
        self._record({**merged, "ID": _random_id(), "Timestamp": self.now(), "Name": name, "Phase": "event",
                      "LaunchID": self.launch_id, "TraceID": (parent or {}).get("TraceID", ""), "SpanID": (parent or {}).get("SpanID", "")}, False)

    def snapshot(self, user_id, from_dt, to_dt):
        if not user_id or safe_value(user_id) != user_id:
            return {"events": [], "coverage": {"status": "unavailable"}}, ValueError("invalid support trace owner")
        with self._lock:
            return self.journal.snapshot(user_id, from_dt, to_dt), None

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            self.journal.sync()