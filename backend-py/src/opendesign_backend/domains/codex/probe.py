"""开发者本机自检。只读取协议与空账号状态，不启动登录、模型回合或画布任务。"""
import asyncio
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .protocol import ProtocolError, SelectionTool
from .transport import binary_path, close_process, isolated_env, open_server


async def _handshake(binary, root):
    server, hello = await open_server(binary, root, ephemeral=True)
    try:
        send = server.request
        account = await send("account/read", {"refreshToken": False})
        if account.get("account") is not None or account.get("requiresOpenaiAuth") is not True:
            raise ProtocolError("unexpected_auth")
        version = re.match(r"opendesign_probe/([0-9][0-9a-zA-Z.+-]{0,63}) ", str(hello.get("userAgent")))
        if not version:
            raise ProtocolError("unknown_version")
        # 只建立临时线程，验证本机版本能注册受限工具。绝不发送 turn/start。
        try:
            info = await send("thread/start", {
                "ephemeral": True, "isolatedDynamicTools": True, "sandbox": "read-only", "approvalPolicy": "never",
                "baseInstructions": "Only use approved tools.",
                "developerInstructions": "Summarize the current selection.",
                "environments": [], "dynamicTools": [SelectionTool.spec()],
            })
            thread = info.get("thread")
            started = (isinstance(thread, dict) and bool(thread.get("id"))
                       and thread.get("ephemeral") is True and info.get("isolatedDynamicTools") is True)
        except (ProtocolError, TimeoutError):
            started = False
        return {"version": version[1], "emptyAccount": True, "temporaryToolThread": started}
    finally:
        await server.close()


def _contracts(folder: Path):
    def load(name):
        return json.loads((folder / name).read_bytes())

    def supports(schema, value):
        return any(value in x.get("properties", {}).get("type", {}).get("enum", [])
                   for x in schema.get("oneOf", []))

    try:
        login = load("v2/LoginAccountResponse.json")
        thread = load("v2/ThreadStartParams.json")
        events = load("v2/ItemCompletedNotification.json")["definitions"]
        image = next((x for x in events["ThreadItem"]["oneOf"]
                      if x.get("title") == "ImageGenerationThreadItem"), {})
        return {
            "deviceCode": supports(load("v2/LoginAccountParams.json"), "chatgptDeviceCode")
                          and supports(login, "chatgptDeviceCode"),
            "dynamicTools": {"dynamicTools", "isolatedDynamicTools"} <= thread["properties"].keys()
                            and {"threadId", "turnId", "callId", "arguments", "tool"}
                            <= set(load("DynamicToolCallParams.json")["required"]),
            "imageEvent": bool(image),
            "editInputEvidence": "inputImages" in image.get("properties", {}),
        }
    except (OSError, KeyError, ValueError, AttributeError, TypeError):
        raise ProtocolError("schema_incompatible") from None


async def check() -> dict:
    """仅限本机开发者运行。导出临时协议并验证真实 stdio 握手，协议存在不代表账号有权限。"""
    binary = binary_path()
    with TemporaryDirectory(prefix="opendesign-codex-probe-") as temp:
        root = Path(temp).resolve()
        env = isolated_env(root)
        Path(env["CODEX_HOME"]).mkdir(mode=0o700)
        folder = root / "schemas"
        proc = await asyncio.create_subprocess_exec(
            binary, "app-server", "generate-json-schema", "--experimental", "--out", str(folder),
            env=env, cwd=root, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            if await asyncio.wait_for(proc.wait(), timeout=20):
                raise ProtocolError("schema_export_failed")
        finally:
            await close_process(proc)
        contracts = _contracts(folder)
        return {"protocol": contracts, **await _handshake(binary, root),
                "live": {key: "unverified" for key in ("login", "chat", "canvas", "generate", "edit")}}


if __name__ == "__main__":
    try:
        report = asyncio.run(check())
    except (ProtocolError, OSError, TimeoutError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, ProtocolError) else type(exc).__name__}))
        raise SystemExit(1)
    print(json.dumps(report, indent=2))
    if not all(report["protocol"].values()) or not report["temporaryToolThread"]:
        raise SystemExit(2)
