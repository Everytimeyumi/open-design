"""独立设备码授权。凭据由官方进程经系统凭据库管理，应用只持有短期挑战状态。"""
import asyncio
from contextlib import asynccontextmanager, suppress
import os
from uuid import uuid4
from pathlib import Path

from ...runtime import workspace_lock
from .protocol import DeviceChallenge, ProtocolError
from .transport import binary_path, open_server

RECHECK_SECONDS = 8
LOGIN_TIMEOUT = 15 * 60


def account_root():
    return Path.home() / ".config" / "opendesign" / "codex-engine"


def _prepare_root():
    root = account_root()
    home = root / "codex"
    for path in (root, home):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.resolve() != path or not path.is_dir():
            raise ProtocolError("unsafe_home")
        if os.name != "nt" and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077):
            raise ProtocolError("unsafe_home")
    # 不导入旧登录资料或个人配置；发现冲突保留原文件并阻止启动。
    if any(os.path.lexists(path) for path in (
            home / "auth.json", home / "config.toml", root / ".codex")):
        raise ProtocolError("unsafe_home")
    if workspace_lock.lock_path(str(home)).is_symlink():
        raise ProtocolError("unsafe_home")
    return root


def _signal(name, value):
    # 专用目录只交换随机轮次标记，不写入账号、设备码或官方登录 ID。
    root = account_root()
    temp = root / uuid4().hex
    with temp.open("x") as stream:
        stream.write(value)
    temp.replace(root / name)


def _marker(name):
    path = account_root() / name
    if path.is_symlink() or not path.is_file():
        return ""
    with path.open("rb") as stream:
        value = stream.read(33)
    return value.decode("ascii") if len(value) == 32 and value.isalnum() else ""


async def connect(root):
    server, _ = await open_server(binary_path(), root)
    return server


@asynccontextmanager
async def _exclusive():
    root = _prepare_root()
    # 桌面与开发服务可以使用不同工作区。整个登录期间对专属账号目录持有同一把锁。
    with workspace_lock.acquire(str(root / "codex")):
        server = await connect(root)
        try:
            yield server
        finally:
            await server.close()


async def _connected(server):
    result = await server.request("account/read", {"refreshToken": False})
    account = result.get("account")
    if result.get("requiresOpenaiAuth") is not True:
        raise ProtocolError("unexpected_auth")
    if account is None:
        return False
    if not isinstance(account, dict) or account.get("type") != "chatgpt":
        raise ProtocolError("unexpected_auth")
    return True


async def _persisted():
    # 已持有专用锁。独立进程验证重启后仍可读取账号，不与授权进程争读通知。
    verifier = await connect(_prepare_root())
    try:
        return await _connected(verifier)
    finally:
        await verifier.close()


def _failure_notice(error):
    """仅识别官方错误类别，原始错误可能包含身份资料，不回传也不记录。"""
    text = error.lower() if isinstance(error, str) else ""
    if any(word in text for word in ("keyring", "keychain", "save credentials", "persist auth", "save auth")):
        return "storage_failed"
    if "token exchange" in text or "exchange code" in text:
        return "exchange_failed"
    return "failed"


class AccountService:
    """每个后端只允许一个登录任务，设备码只返回到首次发起请求。"""

    def __init__(self):
        self.waiter = None
        self._guard = asyncio.Lock()
        self._notice = None

    async def _authorize(self, ready):
        try:
            async with _exclusive() as server:
                if await _connected(server):
                    ready.set_result({"state": "connected"})
                    return
                challenge = DeviceChallenge.parse(await server.request(
                    "account/login/start", {"type": "chatgptDeviceCode"}))
                try:
                    generation = uuid4().hex
                    _signal("pending", generation)
                    ready.set_result({"state": "pending", "userCode": challenge.code})
                    clock = asyncio.get_running_loop().time
                    check_at = clock() + RECHECK_SECONDS
                    while challenge.pending:
                        if _marker("cancel") == generation:
                            return
                        try:
                            event = await asyncio.wait_for(server.completion(), 0.4)
                        except TimeoutError:
                            if clock() >= check_at:
                                if await _persisted():
                                    challenge.pending = False
                                    challenge.code = ""
                                    return
                                check_at = clock() + RECHECK_SECONDS
                            continue
                        if challenge.accept(event):
                            if not await _persisted():
                                self._notice = "unsaved"
                            return
                    self._notice = _failure_notice(event.get("error"))
                finally:
                    cancel = challenge.cancel()
                    if cancel:
                        with suppress(OSError, ProtocolError, TimeoutError):
                            await asyncio.wait_for(server.request("account/login/cancel", cancel), 3)
                        # 进入设备码流程前已确认专属账号为空，且仍持有跨进程锁。
                        # 取消刚好晚于凭据写入时，只退出这次新授权。
                        if await _connected(server):
                            await server.request("account/logout", {})
                            if await _connected(server):
                                raise ProtocolError("logout_failed")
        except workspace_lock.WorkspaceLockedError:
            if not ready.done():
                ready.set_result({"state": "busy"})
        except (ProtocolError, OSError) as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                self._notice = "failed"

    async def _login(self, ready):
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT):
                await self._authorize(ready)
        except TimeoutError:
            self._notice = "expired"
        finally:
            if not ready.done():
                ready.set_result({"state": "failed"})

    async def close(self):
        """关闭服务时使待处理设备码失效，不对已连接的账户执行退出。"""
        if self.waiter and not self.waiter.done():
            self.waiter.cancel()
            with suppress(asyncio.CancelledError):
                await self.waiter

    async def action(self, action):
        """执行固定动作，状态响应不含用户资料、登录 ID、认证令牌或服务端报文。"""
        async with self._guard:
            if action not in ("status", "start", "cancel", "logout"):
                raise ProtocolError("invalid_action")
            if self.waiter and not self.waiter.done():
                if action in ("status", "start"):
                    return {"state": "pending"}
                await self.close()
            if action == "start":
                self._notice = None
                ready = asyncio.get_running_loop().create_future()
                self.waiter = asyncio.create_task(self._login(ready))
                try:
                    return await asyncio.shield(ready)
                except asyncio.CancelledError:
                    await self.close()
                    raise
            # 在尝试获取锁前绑定轮次，旧取消请求不会影响随后发起的新登录。
            if action == "cancel":
                _prepare_root()
                generation = _marker("pending")
                if generation:
                    _signal("cancel", generation)
                    for _ in range(30):
                        try:
                            with workspace_lock.acquire(str(account_root() / "codex")):
                                break
                        except workspace_lock.WorkspaceLockedError:
                            await asyncio.sleep(0.1)
            try:
                async with _exclusive() as server:
                    signed = await _connected(server)
                    # 其他窗口可能已经连上，实际连接优先于历史失败。轮询不能消费提示。
                    if signed or action != "status":
                        self._notice = None
                    elif self._notice:
                        return {"state": self._notice}
                    if signed and action == "logout":
                        await server.request("account/logout", {})
                        signed = await _connected(server)
                        if signed:
                            raise ProtocolError("logout_failed")
                    return {"state": "connected" if signed else "disconnected"}
            except workspace_lock.WorkspaceLockedError:
                return {"state": "busy"}
