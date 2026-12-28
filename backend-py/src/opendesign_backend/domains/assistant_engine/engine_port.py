"""B0 探针 · 防腐层内部端口（全库稳定类型，禁止 import agentscope）。

升级隔离合同：业务侧只依赖本模块的 EngineEvent/ToolSpec/ParticipantSpec/AgentEngine；
AgentScope 事件改名/API 变更只影响 agentscope_adapter.py。
"""
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Protocol

# 进程内引擎能驱动的模型协议：
# 端口声明，adapter 与 /assistant/status 共用，避免两处各写一份漂移。
SUPPORTED_MODEL_PROTOCOLS = frozenset({"chat-completion", "openai-completions", "openai", ""})


@dataclass
class EngineEvent:
    """归一引擎事件（跨 AgentScope 版本稳定）。kind ∈ reply_start/text_delta/
    thinking_delta/tool_call/tool_result/require_external/reply_end/error/delegate。"""
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolSpec:
    """工具规格：业务逻辑在 handler（ops 域），与 AgentScope 无关。
    external=True 表示花钱闸门类（让出等用户确认，agent 停泊）。"""
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[..., Any]
    read_only: bool = False
    external: bool = False
    # 仅限宿主校验过的设计草稿操作，仍按写工具串行执行。
    direct_draft: bool = False


@dataclass(frozen=True)
class ParticipantSpec:
    """团队参与者规格：领导与成员各自带模型、提示词与工具表。

    asc_name 是 AgentScope 内的稳定名字（leader_<id>/member_<id>），display_name 只用于
    UI 与提示词；tools 里绝不能出现 external 工具，团队因此结构性不可能停泊。
    """
    agent_id: str
    asc_name: str
    display_name: str
    system_prompt: str
    tools: tuple[ToolSpec, ...]
    model: Any
    description: str = ""


class AgentEngine(Protocol):
    """引擎端口。reply_stream/resume_external 产 EngineEvent；状态带版本信封。"""

    def reply_stream(self, text: str) -> AsyncIterator[EngineEvent]: ...

    def resume_external(self, reply_id: str, results: list[dict]) -> AsyncIterator[EngineEvent]: ...

    def dump_state(self) -> dict: ...

    def parked_tool_calls(self) -> list[dict]: ...

    @property
    def session_id(self) -> str: ...

    @property
    def reply_id(self) -> str: ...

@dataclass(frozen=True)
class ImageInput:
    """宿主已核对所有权的单张图片。拒绝外部 URL 与用户提供的文件路径。"""
    resource_id: str
    mime: str
    data: bytes
