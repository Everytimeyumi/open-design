"""Codex 协议边界。只解析当前请求，未经验证的路径、附件和工具不触发副作用。"""
import base64
import hashlib
from dataclasses import dataclass, field
import json
import re

from ..assistant_engine.engine_port import ToolSpec
from ..media.hydrate import image_dimensions

DEVICE_URL = "https://auth.openai.com/codex/device"
MAX_IMAGE_BYTES = 30 << 20


class ProtocolError(Exception):
    """仅向上层传递稳定原因码，禁止转发原始 RPC 内容。"""


@dataclass(slots=True)
class DeviceChallenge:
    """一次设备码授权。调用者仅可向发起端显示 code，成功事件后仍需复查账号类型。"""
    login_id: str = field(repr=False)
    code: str = field(repr=False)
    pending: bool = True

    @classmethod
    def parse(cls, result: dict):
        """校验 Codex 返回的设备码和固定官方地址，不接受外部跳转。"""
        if (not isinstance(result, dict) or result.get("type") != "chatgptDeviceCode"
                or result.get("verificationUrl") != DEVICE_URL):
            raise ProtocolError("invalid_verification")
        code, login_id = result.get("userCode"), result.get("loginId")
        if (not isinstance(login_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", login_id)
                or not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9-]{4,32}", code)):
            raise ProtocolError("invalid_challenge")
        return cls(login_id, code)

    def cancel(self):
        """先使当前授权失效，再由调用方提交一次取消请求。"""
        if not self.pending:
            return None
        self.pending = False
        self.code = ""
        return {"loginId": self.login_id}

    def accept(self, params: dict) -> bool:
        """只消费当前登录的首次完成通知，取消后或迟到的成功通知无效。"""
        if not self.pending or not isinstance(params, dict) or params.get("loginId") != self.login_id:
            return False
        self.pending = False
        self.code = ""
        return params.get("success") is True and params.get("error") is None


@dataclass(slots=True)
class SelectionTool:
    """P0 只读工具。画布由宿主绑定的 ToolSpec 指定，选区来自本轮快照。"""
    thread_id: str
    turn_id: str
    tool: ToolSpec
    selected_ids: tuple[str, ...]
    _used: bool = field(default=False, init=False)

    @staticmethod
    def spec():
        """动态工具只收空参数，拒绝模型指定画布、路径或节点。"""
        return {"type": "function", "name": "od_canvas_selection",
                "description": "查看当前已选节点的类型",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}

    async def call(self, params: dict):
        """仅执行一次获准的 canvas.get，结果不含画布正文、坐标、资源或节点 ID。"""
        denied = {"success": False, "errorMessage": "selection_unavailable"}
        if (self._used or not self.thread_id or not self.turn_id or not isinstance(params, dict)
                or params.get("threadId") != self.thread_id or params.get("turnId") != self.turn_id
                or not isinstance(params.get("callId"), str) or not params["callId"].strip()
                or params.get("namespace") is not None or params.get("tool") != self.spec()["name"]
                or params.get("arguments") != {} or not self.selected_ids
                or self.tool.name != "canvas.get" or not self.tool.read_only or self.tool.external):
            return denied
        self._used = True
        try:
            doc = json.loads(await self.tool.handler())["canvas"]
            nodes = {node["id"]: node["type"] for node in doc["nodes"]}
            kinds = [nodes[key] for key in self.selected_ids]
            if any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", k) for k in kinds):
                return denied
        except Exception:
            # 业务层记录拒绝原因，不能把异常正文或整个文档传给外部引擎。
            return denied
        return {"success": True, "contentItems": [
            {"type": "inputText", "text": json.dumps({"selectedTypes": kinds})}]}


def image_candidate(event: dict, thread: str, turn: str, source_digest: str | list[str] | None = None) -> bytes | None:
    """仅提取同回合的内联候选。改图逐张按序核对输入摘要；不解引用文件路径或远端 ID。

    限制编码大小和图像头尺寸，返回值仍须经完整图片解码与任务归属校验才能入库。
    """
    if not thread or not turn or not isinstance(event, dict) or event.get("method") != "item/completed":
        return None
    params = event.get("params")
    if not isinstance(params, dict) or params.get("threadId") != thread or params.get("turnId") != turn:
        return None
    item = params.get("item")
    if (not isinstance(item, dict) or item.get("type") != "imageGeneration"
            or not isinstance(item.get("id"), str) or not item["id"]
            or item.get("status") != "completed" or item.get("failure") is not None):
        return None
    sources = item.get("inputImages", [])
    if source_digest is None:
        if sources != []:
            return None
    else:
        expected = source_digest if isinstance(source_digest, list) else [source_digest]
        if not expected or not isinstance(sources, list) or len(expected) != len(sources):
            return None
        for src, digest in zip(sources, expected, strict=True):
            if (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                    or not isinstance(src, dict) or src.get("sha256") != digest):
                return None
    raw = item.get("result")
    if not isinstance(raw, str) or not raw or len(raw) > MAX_IMAGE_BYTES * 4 // 3:
        return None
    try:
        data = base64.b64decode(raw, validate=True)
    except ValueError:
        return None
    if len(data) < 24:
        return None
    width, height = image_dimensions(data)
    return data if 0 < width * height <= 32_000_000 else None


def inline_reference(data: bytes) -> tuple[dict, str]:
    """将已核实归属的 PNG 参考图编码为本轮输入并绑定源摘要，不传本机路径。"""
    if not isinstance(data, bytes) or not 24 <= len(data) <= MAX_IMAGE_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ProtocolError("invalid_reference")
    width, height = image_dimensions(data)
    if not 0 < width * height <= 32_000_000:
        raise ProtocolError("invalid_reference")
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image", "url": "data:image/png;base64," + encoded}, hashlib.sha256(data).hexdigest()
