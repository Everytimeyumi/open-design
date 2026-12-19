"""环境自检。

固定顺序的本地检查；repair 仅重建缺失的 tmp/downloads 目录（0o750），
绝不替换已有文件/符号链接。catalog 来自只读 cases.json 引用快照。
"""
import json
import os
import platform
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

_CASES_PATH = Path(__file__).resolve().parent.parent / "diagnostics_cases.json"
_DEPTH_MODEL_REL = "models/video-depth-anything-small/v1/checkpoints/video_depth_anything_vits.pth"
_DEPTH_MODEL_SIZE = 116440756


def catalog():
    return json.loads(_CASES_PATH.read_text(encoding="utf-8"))


def _host_os_arch():
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return system, arch


def _proxy_status():
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        if os.environ.get(key, "").strip():
            return {"mode": "environment", "autoConfigOnly": False}
    return {"mode": "direct", "autoConfigOnly": False}


def _resolve_ffmpeg():
    return shutil.which("ffmpeg") or ""


def _free_bytes(path):
    return shutil.disk_usage(path).free


def inspect(data_dir, repair=False, *, now=None, free_bytes=None, ffmpeg_path=None, proxy_status=None):
    now = now or (lambda: datetime.now(timezone.utc))
    free_bytes = free_bytes or _free_bytes
    ffmpeg_path = ffmpeg_path if ffmpeg_path is not None else _resolve_ffmpeg()
    proxy_status = proxy_status or _proxy_status()
    host_os, host_arch = _host_os_arch()
    checks = []

    def add(check_id, title, status, detail, *cases):
        checks.append({"id": check_id, "title": title, "status": status, "detail": detail, "cases": list(cases)})

    report = {"checkedAt": now(), "os": host_os, "arch": host_arch, "catalog": catalog(), "checks": checks}
    if not data_dir:
        add("workspace", "本地存储", "skipped", "当前服务未提供本机工作区检查。", "ENV-0007")
        return report
    root = Path(data_dir)
    if not root.is_dir():
        add("workspace", "本地存储", "error", "无法打开当前数据目录。请检查磁盘连接和访问权限，不要新建空目录替代原项目。", "ENV-0007")
        return report
    if _probe_write(root):
        add("storage-write", "存储写入", "pass", "已完成临时文件写入、同步和清理。", "ENV-0009")
    else:
        add("storage-write", "存储写入", "error", "当前数据目录无法完成文件写入和同步。请检查磁盘空间、权限或只读状态。", "ENV-0009")
    try:
        free = free_bytes(str(root))
    except OSError:
        free = None
    if free is None:
        add("disk-space", "磁盘剩余空间", "unknown", "无法读取剩余空间，未判定磁盘正常。", "ENV-0009")
    elif free < (1 << 30):
        add("disk-space", "磁盘剩余空间", "warning", "可用空间不足 1 GB，下载或保存大文件可能失败。请释放空间或在存储设置中迁移目录。", "ENV-0009", "ENV-0022")
    else:
        add("disk-space", "磁盘剩余空间", "pass", "当前可用空间超过 1 GB；大型素材和组件仍需要额外空间。", "ENV-0009")
    for name, title in (("tmp", "临时文件目录"), ("downloads", "组件下载目录")):
        status, detail = _scratch_directory(root, name, repair)
        add("directory-" + name, title, status, detail, "ENV-0006", "ENV-0046")
    if _media_tool_ok(ffmpeg_path, host_os):
        add("media-tool", "视频处理工具", "pass", "已找到工具文件；具体素材的编解码能力仍在使用时检查。", "ENV-0014", "ENV-0015")
    else:
        add("media-tool", "视频处理工具", "warning", "未找到可执行的视频处理工具。部分视频预览、转码和导出将不可用，请从官方安装包重新安装。", "ENV-0014", "ENV-0015", "ENV-0016")
    status, detail = _depth_model(root)
    add("depth-model", "可选深度模型", status, detail, *(("ENV-0011",) if status != "warning" else ("ENV-0011", "ENV-0046")))
    if proxy_status.get("autoConfigOnly"):
        add("proxy", "下载代理", "warning", "系统仅配置了自动代理脚本，当前下载器不能解析。请配置可用的静态系统代理或明确的代理环境变量。", "ENV-0010", "ENV-0011")
    else:
        mode_text = {"environment": "沿用明确配置的代理环境变量。", "system": "沿用系统静态代理，并向组件下载子进程传递。", "direct": "未发现静态代理配置，当前使用直连。"}.get(proxy_status.get("mode", "direct"), "")
        add("proxy", "下载代理", "pass", mode_text + "此项没有测试外网连通性。", "ENV-0010", "ENV-0011")
    return report


def _probe_write(root):
    try:
        fd, name = tempfile.mkstemp(prefix=".opendesign-environment-", dir=str(root))
        try:
            os.write(fd, b"environment-check")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.remove(name)
        return True
    except OSError:
        return False


def _scratch_directory(root, name, repair):
    path = root / name
    if not path.exists() and not path.is_symlink():
        if not repair:
            return "warning", "目录缺失，可由应用安全重建。"
        try:
            path.mkdir(mode=0o750)
        except FileExistsError:
            pass
        except OSError:
            return "error", "目录重建失败，请检查写入权限。"
        if path.is_dir() and not path.is_symlink():
            return "repaired", "已重建缺失目录并复检；未改动已有文件。"
    if path.is_symlink() or not path.is_dir():
        return "error", "此位置不是普通目录或无法访问，未自动替换。"
    return "pass", "目录存在，未改动已有内容。"


def _media_tool_ok(ffmpeg_path, host_os):
    if not ffmpeg_path:
        return False
    try:
        info = os.stat(ffmpeg_path)
    except OSError:
        return False
    import stat as stat_mod
    if not stat_mod.S_ISREG(info.st_mode):
        return False
    if host_os != "windows" and not (info.st_mode & 0o111):
        return False
    return True


def _depth_model(root):
    path = root / _DEPTH_MODEL_REL
    if not path.exists():
        return "skipped", "尚未安装，首次使用深度动作捕捉时按官方清单下载和校验。"
    try:
        info = path.stat()
    except OSError:
        return "warning", "模型文件不可读或大小不完整。再次使用深度动作捕捉时将由组件安装器校验并恢复；自检不会删除或下载模型。"
    import stat as stat_mod
    if not stat_mod.S_ISREG(info.st_mode) or info.st_size != _DEPTH_MODEL_SIZE:
        return "warning", "模型文件不可读或大小不完整。再次使用深度动作捕捉时将由组件安装器校验并恢复；自检不会删除或下载模型。"
    return "pass", "模型文件大小正常，运行前仍需组件安装器校验哈希。"