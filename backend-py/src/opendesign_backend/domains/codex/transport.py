"""本机 Codex stdio 客户端。逐条匹配响应，拒绝意外的服务端请求，不记录原始报文。"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

from .protocol import ProtocolError


def binary_path():
    """只使用本机可执行文件，兼容 macOS 从 Finder 启动时缺少命令行 PATH。"""
    if sys.platform == "darwin":
        bundled = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        if os.access(bundled, os.X_OK):
            return bundled
    binary = shutil.which("codex")
    if not binary or not os.path.isabs(binary):
        raise ProtocolError("codex_missing")
    return binary


def isolated_env(root: Path) -> dict[str, str]:
    """使用独立目录，不继承应用令牌、代理、模型参数或个人 Codex 配置。"""
    return {"HOME": str(root), "CODEX_HOME": str(root / "codex"), "PATH": os.defpath,
            "TMPDIR": str(root), "USERPROFILE": str(root),
            **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}}


async def _read(reader):
    try:
        msg = json.loads(await reader.readline())
    except (ValueError, RecursionError):
        raise ProtocolError("invalid_response") from None
    if not isinstance(msg, dict):
        raise ProtocolError("invalid_response")
    return msg


async def response(reader, expected: int, timeout: float = 10.0, on_event=None) -> dict:
    """登录与诊断串行调用。超时覆盖整个通知序列，失败不泄漏原始报文。"""
    async with asyncio.timeout(timeout):
        while True:
            msg = await _read(reader)
            if "id" not in msg and isinstance(msg.get("method"), str):
                if on_event:
                    on_event(msg)
                continue
            if (type(msg.get("id")) is not int or msg["id"] != expected or "method" in msg
                    or "error" in msg or not isinstance(msg.get("result"), dict)):
                raise ProtocolError("rpc_failed")
            return msg["result"]


async def close_process(proc):
    """只回收自己启动的进程，先结束标准输入，超时再强制退出。"""
    if proc.stdin:
        proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(), timeout=2)
    except TimeoutError:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


class Server:
    """单用途子进程，登录完成或探测结束即关闭。"""
    def __init__(self, proc):
        self.proc = proc
        self.serial = 0
        self.events = []

    async def close(self):
        await close_process(self.proc)

    def _observe(self, msg):
        if msg.get("method") == "account/login/completed" and isinstance(msg.get("params"), dict):
            if len(self.events) >= 8:
                raise ProtocolError("unexpected_notifications")
            self.events.append(msg["params"])

    async def completion(self):
        """消费设备码完成通知，包含先于 RPC 响应到达的事件。"""
        while not self.events:
            msg = await _read(self.proc.stdout)
            if "id" in msg or "method" not in msg:
                raise ProtocolError("unexpected_request")
            self._observe(msg)
        return self.events.pop(0)

    async def request(self, method, params):
        """当前仅支持初始化、账号管理与无模型调用的临时线程检查。"""
        message = {"method": method, "params": params}
        if method != "initialized":
            self.serial += 1
            message["id"] = self.serial
        self.proc.stdin.write(json.dumps(message).encode() + b"\n")
        await asyncio.wait_for(self.proc.stdin.drain(), 3)
        if "id" in message:
            return await response(self.proc.stdout, self.serial, on_event=self._observe)


async def open_server(binary, root, *, ephemeral=False, dynamic_tools=False, image_dir=None):
    """强制使用 ChatGPT 授权与指定凭据模式，核实生效目录后才能读取账号。"""
    store = "ephemeral" if ephemeral else "keyring"
    env = isolated_env(root)
    if sys.platform == "darwin" and not ephemeral:
        # 虚拟 HOME 会使 macOS 默认钥匙串查找失败。移除覆盖，由系统解析；
        # 保留专用 CODEX_HOME，并在下方核实实际路径及 keyring 策略。
        env.pop("HOME")
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", "--stdio", "--forced-login-method", "chatgpt",
        "-c", f'cli_auth_credentials_store="{store}"', cwd=image_dir or root, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=(45 if image_dir else 1) << 20)
    server = Server(proc)
    try:
        hello = await server.request("initialize", {
            "clientInfo": {"name": "opendesign_probe" if ephemeral else "opendesign", "version": "1.0.0"},
            "capabilities": {"experimentalApi": ephemeral or dynamic_tools}})
        if hello.get("codexHome") != env["CODEX_HOME"]:
            raise ProtocolError("unexpected_home")
        await server.request("initialized", {})
        # 托管环境可能强制覆盖命令行参数。实际设置不符时，不能继续账号操作。
        settings = await server.request("config/read", {"includeLayers": False, "excludeOrigins": True})
        cfg = settings.get("config")
        if not isinstance(cfg, dict) or cfg.get("cli_auth_credentials_store") != store:
            raise ProtocolError("unsafe_home")
        return server, hello
    except BaseException:
        await server.close()
        raise
