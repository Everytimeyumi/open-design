"""operations 调用方身份合同。

Caller 三入口（manual/assistant/external）共用一套操作；Scope 是后端裁决的
Authorizer（allows/visible），模型参数无法扩大它。Result 信封提升 revision 供 UI CAS。
"""
from dataclasses import dataclass, field
from typing import Any, Protocol

CALLER_MANUAL = "manual"
CALLER_ASSISTANT = "assistant"
CALLER_EXTERNAL = "external"

APPROVAL_ASK = "ask"
APPROVAL_CALLER = "caller"
APPROVAL_AUTO = "auto"


class Authorizer(Protocol):
    def allows(self, op: Any, params: bytes) -> Any: ...
    def visible(self, op: Any) -> bool: ...


@dataclass
class Caller:
    kind: str = ""
    read_only: bool = False
    scope: Any = None
    client_id: str = ""
    client_label: str = ""
    approval_mode: str = ""

    def resolved(self) -> "Caller":
        if self.kind:
            return self
        if self.scope is not None:
            return Caller(self.kind or CALLER_ASSISTANT, self.read_only, self.scope,
                          self.client_id, self.client_label, self.approval_mode)
        return Caller(CALLER_MANUAL, self.read_only, None,
                      self.client_id, self.client_label, self.approval_mode)

    def known_kind(self) -> bool:
        return self.kind in (CALLER_MANUAL, CALLER_ASSISTANT, CALLER_EXTERNAL)

    def assistant_without_scope(self) -> bool:
        return self.kind == CALLER_ASSISTANT and self.scope is None

    def assistant_schema(self) -> bool:
        return self.resolved().kind == CALLER_ASSISTANT

    def effective_client_label(self) -> str:
        if self.client_label:
            return self.client_label
        if self.client_id:
            return self.client_id
        return self.resolved().kind

    def effective_approval_mode(self) -> str:
        if self.approval_mode in (APPROVAL_ASK, APPROVAL_CALLER, APPROVAL_AUTO):
            return self.approval_mode
        kind = self.resolved().kind
        if kind == CALLER_ASSISTANT:
            return APPROVAL_ASK
        return APPROVAL_CALLER


def manual_caller(read_only=False) -> Caller:
    return Caller(kind=CALLER_MANUAL, read_only=read_only)


def assistant_caller(scope, read_only=False) -> Caller:
    return Caller(kind=CALLER_ASSISTANT, read_only=read_only, scope=scope, approval_mode=APPROVAL_ASK)


def external_caller(read_only=False) -> Caller:
    return Caller(kind=CALLER_EXTERNAL, read_only=read_only, approval_mode=APPROVAL_CALLER)


@dataclass
class Request:
    user_id: str = ""
    op_id: str = ""
    op: str = ""
    caller: Caller = field(default_factory=Caller)
    read_only: bool = False
    params: bytes = b""
    turn_id: str = ""

    def resolved_caller(self) -> Caller:
        caller = self.caller
        if self.read_only:
            caller = Caller(caller.kind, True, caller.scope, caller.client_id,
                            caller.client_label, caller.approval_mode)
        return caller.resolved()


def revision_from_result(value: Any) -> int:
    if not isinstance(value, dict):
        return 0
    rev = value.get("revision")
    if isinstance(rev, bool):
        return 0
    if isinstance(rev, int):
        return rev
    if isinstance(rev, float):
        return int(rev)
    return 0


@dataclass
class Result:
    op: str = ""
    op_id: str = ""
    replayed: bool = False
    result: Any = None
    revision: int = 0
    caller: str = ""

    def to_dict(self) -> dict:
        out = {"op": self.op}
        if self.op_id:
            out["opId"] = self.op_id
        out["replayed"] = self.replayed
        out["result"] = self.result
        if self.revision:
            out["revision"] = self.revision
        if self.caller:
            out["caller"] = self.caller
        return out

    def receipt(self, turn_id: str) -> dict:
        out = {}
        if self.op_id:
            out["operationId"] = self.op_id
        out["op"] = self.op
        out["replayed"] = self.replayed
        if self.revision:
            out["revision"] = self.revision
        if self.caller:
            out["caller"] = self.caller
        if turn_id:
            out["turnId"] = turn_id
        out["result"] = self.result
        return out