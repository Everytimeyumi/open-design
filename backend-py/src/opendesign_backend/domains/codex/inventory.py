"""专用账号能力诊断。仅查询目录与用量，不创建线程，不推断计费资格。"""
import asyncio
import json
import re

from ...runtime.workspace_lock import WorkspaceLockedError
from .account import _connected, _exclusive
from .protocol import ProtocolError


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._/-]{1,120}", value)


async def inspect_inventory(server):
    """返回公开模型及默认用量窗口。空窗口表示未知，图片输入不证明能生成图片。"""
    if not await _connected(server):
        return {"connected": False}
    result = {"connected": True, "models": await list_models(server), "windows": []}
    return await _windows(server, result)


async def list_models(server):
    """按游标读取可见目录，仅提取选择器允许使用的字段。"""
    models = []
    params = {"includeHidden": False}
    seen = set()
    while True:
        page = await server.request("model/list", params.copy())
        if not isinstance(page.get("data"), list):
            raise ProtocolError("invalid_catalog")
        for row in page["data"]:
            if not isinstance(row, dict) or row.get("hidden") or not _identifier(row.get("model")):
                continue
            efforts = row.get("supportedReasoningEfforts")
            inputs = row.get("inputModalities")
            tiers = row.get("serviceTiers")
            speeds = list(dict.fromkeys(t["id"] for t in tiers if isinstance(t, dict)
                                        and _identifier(t.get("id")))) if isinstance(tiers, list) else []
            models.append({
                "model": row["model"], "speeds": speeds,
                "efforts": [e["reasoningEffort"] for e in efforts if isinstance(e, dict)
                            and _identifier(e.get("reasoningEffort"))] if isinstance(efforts, list) else [],
                "imageInput": isinstance(inputs, list) and "image" in inputs,
            })
        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) >= 20:
            raise ProtocolError("invalid_cursor")
        seen.add(cursor)
        params["cursor"] = cursor
    return models


async def _windows(server, result):
    try:
        limits = (await server.request("account/rateLimits/read", {})).get("rateLimits")
    except (ProtocolError, TimeoutError):
        return result
    if isinstance(limits, dict):
        for key in ("primary", "secondary"):
            window = limits.get(key)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if type(used) in (float, int) and 0 <= used <= 100:
                result["windows"].append({"usedPercent": used, **{
                    k: window[k] for k in ("windowDurationMins", "resetsAt")
                    if type(window.get(k)) is int and window[k] > 0}})
    return result


async def read_inventory():
    """复用跨进程账号锁，查询期间不得取消或替换正在进行的登录。"""
    try:
        async with asyncio.timeout(22):
            async with _exclusive() as server:
                return await inspect_inventory(server)
    except WorkspaceLockedError:
        raise ProtocolError("account_busy") from None
    except TimeoutError:
        raise ProtocolError("inventory_timeout") from None


async def main():
    """只输出白名单字段。无法读取账号、目录或用量时以非零状态退出。"""
    try:
        result = await read_inventory()
    except Exception:
        print('{"error":"inventory_unavailable"}')
        return 1
    print(json.dumps(result))
    return 0 if result.get("models") and result.get("windows") else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
