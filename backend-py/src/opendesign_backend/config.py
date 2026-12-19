"""启动配置：从环境变量装配监听地址、数据目录等，含回环默认值。"""
import os
from dataclasses import dataclass, field

DEFAULT_SERVER_LISTEN_ADDR = "127.0.0.1:8080"


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw == "":
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass
class Config:
    profile: str = "server"
    data_dir: str = ""
    listen_addr: str = ""
    launch_token: str = ""
    ui_bootstrap_token: str = ""
    instance_nonce: str = ""
    listen_fd: int = 0
    lifetime_stdin: bool = False
    storage_root: str = ""
    auto_migrate: bool = False
    worker_concurrency: int = 3
    shutdown_timeout_s: float = 600.0
    extra: dict = field(default_factory=dict)

    def with_defaults(self) -> "Config":
        if not self.listen_addr:
            self.listen_addr = "127.0.0.1:0" if self.profile == "desktop" else DEFAULT_SERVER_LISTEN_ADDR
        return self


def _first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def from_env(profile: str = "server") -> Config:
    desktop = profile == "desktop"
    # 桌面壳注入的 env 优先；
    # 握手字段名沿用与桌面壳的约定，端口从不经 argv 传递。
    listen_addr = _first_env("CANVAS_DESKTOP_BACKEND_ADDR", "CANVAS_BACKEND_ADDR") if desktop \
        else os.environ.get("CANVAS_BACKEND_ADDR", "").strip()
    data_dir = _first_env("OPENDESIGN_DATA_DIR", "CANVAS_DESKTOP_DATA_DIR", "CANVAS_BACKEND_DATA_DIR") \
        if desktop else os.environ.get("CANVAS_BACKEND_DATA_DIR", "").strip()
    return Config(
        profile=profile,
        data_dir=data_dir,
        listen_addr=listen_addr,
        launch_token=_first_env("CANVAS_DESKTOP_LAUNCH_TOKEN", "OPENDESIGN_AGENT_DESKTOP_TOKEN"),
        ui_bootstrap_token=os.environ.get("CANVAS_DESKTOP_UI_BOOTSTRAP_TOKEN", "").strip(),
        instance_nonce=os.environ.get("OPENDESIGN_AGENT_INSTANCE_NONCE", "").strip(),
        listen_fd=int(os.environ.get("OPENDESIGN_AGENT_LISTEN_FD", "0") or 0),
        lifetime_stdin=os.environ.get("OPENDESIGN_AGENT_LIFETIME_STDIN", "").strip() == "1",
        storage_root=os.environ.get("CANVAS_DESKTOP_STORAGE_ROOT", "").strip(),
        auto_migrate=_bool_env("CANVAS_AUTO_MIGRATE"),
        worker_concurrency=int(os.environ.get("CANVAS_WORKER_CONCURRENCY", "3") or 3),
    ).with_defaults()