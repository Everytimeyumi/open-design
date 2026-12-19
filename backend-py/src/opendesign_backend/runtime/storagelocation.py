"""存储目录指针与默认根。

resolve 返回数据目录；resolve_desktop 额外返回 storageRoot——**显式 env/--data-dir 指定时
storageRoot 为空**，用户主动迁移与首次品牌迁移都必须据此拒绝（不能把显式目录当默认根搬走）。
默认根按平台取标准用户配置目录：macOS ~/Library/Application Support、Windows %AppData%、
Linux $XDG_CONFIG_HOME 或 ~/.config。品牌为 openDesign，旧 OpenDesign 根供首次启动自动迁移识别。
"""
import json
import os
import sys
from pathlib import Path

LOCATION_FILE = "storage-location.json"
BRAND = "openDesign"
LEGACY_BRAND = "OpenDesign"


def config_root() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def default_root() -> Path:
    return config_root() / BRAND


def legacy_root() -> Path:
    return config_root() / LEGACY_BRAND


def resolve(root: str) -> str:
    """解析存储指针得到数据目录：绝对性是硬要求，abspath 会把相对值伪装成合法目录。

    读指针失败与 JSON 损坏必须带业务上下文抛出——静默回落到 root 会让用户以为设置丢了。
    """
    root = os.path.normpath((root or "").strip())
    if not root or root == "." or not os.path.isabs(root):
        raise ValueError("存储目录设置无效")
    try:
        with open(os.path.join(root, LOCATION_FILE), "rb") as handle:
            body = handle.read()
    except FileNotFoundError:
        return root
    except OSError as err:
        raise ValueError(f"读取存储目录设置失败: {err}") from err
    try:
        location = json.loads(body.lstrip(b"\xef\xbb\xbf"))
    except ValueError as err:
        raise ValueError(f"存储目录设置损坏: {err}") from err
    data_dir = os.path.normpath((location.get("dataDir") or "").strip())
    if not data_dir or data_dir == "." or not os.path.isabs(data_dir) \
            or os.path.dirname(data_dir) == data_dir:
        raise ValueError("存储目录设置无效")
    if not os.path.isdir(data_dir):
        raise ValueError(f"存储目录无法访问，请连接对应磁盘后重试：{data_dir}")
    return data_dir


def explicit_data_dir(argv=None) -> str:
    """解析命令行显式数据目录：--data-dir[=] 必须绝对且非根。"""
    args = list(sys.argv[1:] if argv is None else argv)
    for index, arg in enumerate(args):
        value = ""
        if arg == "--data-dir":
            if index + 1 == len(args):
                raise ValueError("--data-dir 需要明确的绝对目录")
            value = args[index + 1]
        elif arg.startswith("--data-dir="):
            value = arg[len("--data-dir="):]
        else:
            continue
        value = value.strip()
        if not os.path.isabs(value):
            raise ValueError("--data-dir 需要明确的绝对目录")
        canonical = os.path.realpath(value)
        if os.path.dirname(canonical) == canonical:
            raise ValueError("--data-dir 不能是磁盘根目录")
        return canonical
    return ""


def resolve_desktop(argv=None):
    """返回 (dataDir, storageRoot)。显式指定时 storageRoot 为空 → 拒绝迁移。

    壳在默认根模式下声明 CANVAS_DESKTOP_STORAGE_ROOT：此时即便同时下发了数据目录，
    也按「可迁移的默认根」处理——首次品牌迁移必须能改写它，否则老用户升上来是空库。
    --data-dir 与裸的 CANVAS_DESKTOP_DATA_DIR 仍是显式指定，一律拒绝迁移。
    """
    explicit = explicit_data_dir(argv)
    if explicit:
        return explicit, ""
    declared = (os.environ.get("CANVAS_DESKTOP_STORAGE_ROOT") or "").strip()
    if declared:
        root = os.path.abspath(declared)
        return resolve(root), root
    override = (os.environ.get("OPENDESIGN_DATA_DIR") or os.environ.get("CANVAS_DESKTOP_DATA_DIR") or "").strip()
    if override:
        return override, ""
    root = default_root()
    return resolve(str(root)), str(root)


def default_data_dir() -> str:
    for name in ("OPENDESIGN_DATA_DIR", "CANVAS_DESKTOP_DATA_DIR"):
        override = os.environ.get(name, "").strip()
        if override:
            return override
    return resolve(str(default_root()))
