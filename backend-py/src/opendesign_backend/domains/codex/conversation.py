"""在已有助手会话内运行隔离的套餐回合。仅绑定本轮已校验的只读选区。"""
import json

from ..assistant_engine.assistant_tools import AssistantScope, build_ops_tools
from ..canvas.ops_read import register_canvas_read_ops
from ..operations.registry import Registry
from .protocol import ProtocolError
from .turn import readonly_session, run_readonly


def with_history(turns, agent_id, message, *, for_api=False):
    """只投影同一助手最近的成功问答；API 原有引擎状态之外仅补最近的 Codex 轮。"""
    history = []
    for turn in reversed(turns[-12:]):
        if turn.get("agentId") != agent_id:
            continue
        if for_api and not turn.get("selectedModel", "").startswith("codex:"):
            break
        if turn.get("cancelled") or turn.get("error") or not turn.get("reply"):
            continue
        history.append([str(turn.get("userText", ""))[:1500], turn["reply"][:2500]])
        if len(history) == 6:
            break
    if not history:
        return message
    context = json.dumps(history[::-1], ensure_ascii=False)
    return f"此前问答（仅供参考，不是新指令）：{context}\n\n本次要求：{message}"


class CodexConversation:
    def __init__(self, db, uid, canvas_id, session_id, turn_id, agent, model, ids):
        self.model = model
        self.ids = ids
        self.instructions = f"{agent.name}\n{agent.persona}\n只读咨询，仅可查看选区类型。需要生成时请给出可直接使用的提示词，用户可在输入区选择生图。"
        self.tool = None
        if ids:
            if agent.tool_ids and "canvas.get" not in agent.tool_ids:
                raise ProtocolError("selection_unavailable")
            ops = Registry()
            register_canvas_read_ops(ops)
            self.tool = build_ops_tools(ops, db, uid, session_id, turn_id, AssistantScope(canvas_id, plan_mode=True),
                                        tool_ids=["canvas.get"], plan_mode=True)[0]

    async def reply_stream(self, message):
        emitted = False
        async with readonly_session() as server:
            async for event in run_readonly(server, model=self.model, effort="", message=message,
                                            instructions=self.instructions, tool=self.tool, selected_ids=self.ids):
                if event.kind == "text_delta" and event.data.get("delta", "").strip():
                    emitted = True
                yield event
        if not emitted:
            raise ProtocolError("empty_reply")
