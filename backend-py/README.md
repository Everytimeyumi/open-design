# backend-py



## AgentScope 防腐层（ACL）

`src/opendesign_backend/domains/assistant_engine/` 是全库唯一允许接触 AgentScope 的地方：

- `engine_port.py`：本库自有稳定类型（`AgentEngine` / `EngineEvent` / `ToolSpec`），**不 import agentscope**。
- `agentscope_adapter.py`：**全库唯一 `import agentscope` 的模块**，并声明所用 AgentScope 稳定面（台账）：
  `Agent`（`InjectionConfig` / `ReActConfig`）、`Toolkit` / `FunctionTool` / `ToolBase` / `ToolChunk`、
  `AgentState`、`Msg`（`UserMsg` / `TextBlock` / `ToolResultBlock` / `ToolResultState`）、
  `event`（`ReplyStart` / `TextBlockDelta` / `ThinkingBlockDelta` / `ToolCallStart` / `ToolResultEnd` /
  `RequireExternalExecution` / `ExternalExecutionResult` / `ExceedMaxIters` / `ReplyEnd` / `UserInterrupt`）、
  `permission`（`Mode` / `Context` / `Decision` / `Behavior`）、`credential.OpenAICredential`、
  `model.OpenAIChatModel`、`middleware.MiddlewareBase`。
- `assistant_tools.py` / `assistant_chat.py` / ops 域：只依赖端口类型与框架无关钩子（如 `ops_acting_hook`）。

边界由 import-linter 合同机器守卫（契约声明在 `pyproject.toml` 的 `[tool.importlinter]`）：

```bash
uv run lint-imports      # 期望：AgentScope 防腐层（ACL）单点隔离 KEPT
```

## 升级 AgentScope

1. 改 `pyproject.toml` 的 `agentscope==<新版本>`（当前钉 `2.0.13`，禁 `>=` 无上界）→ `uv lock` → `uv sync`。
   注意 `requirements-runtime.txt` 仍钉 `2.0.12`，两份清单需人工对齐后再升级。
2. `uv run lint-imports` + `uv run pytest tests/ -q`。
3. 跑 `uv run pytest tests/ -q`（含 `tests/agentscope/` 引擎行为用例与 `tests/test_wire_format.py` 线格式不变量：NDJSON / ops 序列 / DB 态 / 上游请求体）。
4. 红了**只改 `agentscope_adapter.py`**（事件改名、状态信封迁移 shim 都在这层）；业务域与端口不动。
5. 状态信封带版本：`{"engine": "agentscope", "engine_version": ..., "state": ...}`（`dump_state`），
   跨版本 schema 漂移在 adapter 内迁移，不落业务层。
6. 定制一律走 middleware / hooks 扩展点，禁止 patch 上游源码或 vendored 改源码。
