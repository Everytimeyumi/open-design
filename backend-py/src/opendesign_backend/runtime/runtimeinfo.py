"""运行时描述文件：数据目录内 runtime.json（0600），壳据此读取 sidecar 地址与进程信息。"""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "runtime.json"


def _now_rfc3339() -> str:
    dt = datetime.now(timezone.utc)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{dt.microsecond:06d}000Z"


def path(data_dir: str) -> Path:
    if not data_dir.strip():
        raise ValueError("数据目录不能为空")
    return Path(data_dir) / FILE_NAME


def write(data_dir: str, base_url: str, pipe_path: str, version: str) -> None:
    payload = {
        "baseUrl": base_url,
        "pid": os.getpid(),
        "version": version,
        "startedAt": _now_rfc3339(),
    }
    pipe = pipe_path.strip()
    if pipe:
        payload["pipePath"] = pipe
    encoded = json.dumps(payload, indent=2, ensure_ascii=False)
    target = path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".runtime-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.chmod(tmp, 0o600)
            fh.write(encoded)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def load(data_dir: str) -> dict:
    return json.loads(path(data_dir).read_text(encoding="utf-8"))


def remove(data_dir: str) -> None:
    try:
        info = load(data_dir)
    except FileNotFoundError:
        return
    if info.get("pid") != os.getpid():
        return
    try:
        path(data_dir).unlink()
    except FileNotFoundError:
        pass