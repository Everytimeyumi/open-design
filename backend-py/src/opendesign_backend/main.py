"""进程入口：继承父预监听 socket（或自 bind）→ 先获实例锁再开库 → uvicorn(fd) → 写/删 runtime.json。

握手语义：端口经 env（OPENDESIGN_AGENT_PORT/LISTEN_FD）传递，
**从不经 argv**；父进程持 stdin 写端，OPENDESIGN_AGENT_LIFETIME_STDIN=1 时 stdin EOF 即优雅退出
——这是父进程被 SIGKILL 后唯一的「父死子死」机制，缺了它残留进程会持锁导致下次 workspace_locked。
"""
import os
import socket
import sys
import threading

import uvicorn

from .api.app import create_app
from .config import from_env
from .domains import desktop_storage
from .domains.assistant import continuation_worker as assistant_continuation_worker
from .runtime import runtimeinfo, storagelocation, workspace_lock

VERSION = os.environ.get("CANVAS_BUILD_VERSION", "0.1.0")


def _desktop_data_dir(argv) -> str:
    """开库前完成首次品牌迁移（OpenDesign 旧根 → openDesign 新根），再按迁移后的指针取数据目录。

    必须在实例锁之前：execute 自己锁源目录，且新根的锁文件路径取决于迁移结果。
    """
    migration = desktop_storage.plan_brand_migration(argv)
    if migration:
        desktop_storage.execute_brand_migration(migration)
    return storagelocation.resolve_desktop(argv)[0]


def _listening_socket(cfg):
    if cfg.listen_fd > 0:
        # 父进程已 bind+listen，这里只接管 fd；保持引用防 GC 关闭。
        return socket.socket(fileno=cfg.listen_fd), True
    host, port = cfg.listen_addr.rsplit(":", 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, int(port)))
    sock.listen(128)
    return sock, False


def _watch_lifetime_stdin(server):
    def watch():
        try:
            while sys.stdin.buffer.read(1):
                pass
        except (OSError, ValueError):
            pass
        server.should_exit = True

    threading.Thread(target=watch, name="sidecar-lifetime", daemon=True).start()


def _install_worker(app, data_dir):
    """B8 worker 启动：sidecar 起来后跑生成任务循环，否则准入的任务永远排队不执行。

    CANVAS_WORKER=0 关闭（测试默认置 0，避免 TestClient 自动执行期望 queued 的任务）。
    每次领取开新 sqlite 连接（请求 conn 跨 asyncio 任务不安全）；空闲 sleep 防忙等。
    """
    if os.environ.get("CANVAS_WORKER", "1") == "0":
        return
    import asyncio
    import json
    import secrets
    import sqlite3
    from pathlib import Path

    from .domains import localcrypto
    from .domains.task import worker_loop as task_worker_loop

    db_path = Path(data_dir) / "open_ai_canvas.db"
    owner = "worker:" + secrets.token_hex(8)

    def config_resolver(task):
        raw = localcrypto.decrypt_input_json(task.get("input_json") or "", data_dir)
        try:
            input_ = json.loads(raw) if raw.strip() else {}
        except ValueError:
            input_ = {}
        cfg = dict(input_.get("config") or {})
        cfg.setdefault("model", task.get("model") or "")
        cfg["protocol"] = (cfg.get("interfaceType") or cfg.get("protocol")
                           or input_.get("interfaceType") or "")
        return cfg

    async def _supervisor():
        while True:
            conn = None
            try:
                conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=5000")
                # run_worker_loop 排空队列才返回（返回值是轮询次数，空领取也计 1，
                # 不能当「处理了任务」判空闲）；返回时队列已空，固定 idle sleep 防忙等。
                await task_worker_loop.run_worker_loop(conn, data_dir, owner, config_resolver)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                if conn is not None:
                    conn.close()
            await asyncio.sleep(0.5)

    @app.on_event("startup")
    async def _start_worker():
        app.state.worker_task = asyncio.create_task(_supervisor())

    @app.on_event("shutdown")
    async def _stop_worker():
        task = getattr(app.state, "worker_task", None)
        if task is not None:
            task.cancel()


def _install_continuation_worker(app, data_dir):
    if os.environ.get("CANVAS_CONTINUATION_WORKER", "1") == "0":
        return
    import asyncio
    import secrets
    import sqlite3
    from pathlib import Path

    from .domains.assistant import continuation_worker

    db_path = Path(data_dir) / "open_ai_canvas.db"
    owner = "continuation:" + secrets.token_hex(8)

    async def _supervisor():
        while True:
            conn = None
            try:
                conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=5000")
                await assistant_continuation_worker.run_worker_loop(conn, data_dir, owner)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                if conn is not None:
                    conn.close()
            await asyncio.sleep(0.5)

    @app.on_event("startup")
    async def _start_continuation_worker():
        app.state.continuation_worker_task = asyncio.create_task(_supervisor())

    @app.on_event("shutdown")
    async def _stop_continuation_worker():
        task = getattr(app.state, "continuation_worker_task", None)
        if task is not None:
            task.cancel()


def _repair_legacy_audio_outputs(data_dir):
    """补齐旧版本成功音频任务缺失的 generation_output / 素材行，失败不阻塞启动。"""
    import sqlite3
    from .domains.task import worker as task_worker
    db_path = os.path.join(data_dir, "open_ai_canvas.db")
    if not os.path.exists(db_path):
        return
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        task_worker.repair_missing_audio_outputs(conn, data_dir)
    except Exception:
        pass
    finally:
        conn.close()


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    cfg = from_env(os.environ.get("CANVAS_PROFILE", "server"))
    if cfg.profile == "desktop" and cfg.storage_root:
        data_dir = _desktop_data_dir(args)
    else:
        data_dir = cfg.data_dir or storagelocation.default_data_dir()
    os.makedirs(data_dir, exist_ok=True)
    lock = workspace_lock.acquire(data_dir)
    try:
        app = create_app(cfg, data_dir)
        _repair_legacy_audio_outputs(data_dir)
        _install_worker(app, data_dir)
        _install_continuation_worker(app, data_dir)
        sock, inherited = _listening_socket(cfg)
        actual_host, actual_port = sock.getsockname()
        base_url = f"http://{actual_host}:{actual_port}"
        if cfg.profile == "desktop":
            runtimeinfo.write(data_dir, base_url + "/api", "", VERSION)
        server = uvicorn.Server(uvicorn.Config(
            app, fd=sock.fileno(), log_level="info",
            access_log=os.environ.get("CANVAS_ACCESS_LOG", "0") != "0"))
        if cfg.lifetime_stdin:
            _watch_lifetime_stdin(server)
        try:
            server.run()
        finally:
            if cfg.profile == "desktop":
                runtimeinfo.remove(data_dir)
            if not inherited:
                sock.close()
    finally:
        lock.close()


if __name__ == "__main__":
    main()
