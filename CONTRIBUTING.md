# Contributing to openDesign

感谢你愿意参与 openDesign。提交贡献前请先阅读本文件、[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) 与 [SECURITY.md](SECURITY.md)。

## 开发流程

1. 从默认分支创建主题分支，保持改动聚焦；不要在同一提交中混入无关重构。
2. 安装依赖：
   - Web：`cd web && bun install --frozen-lockfile`
   - 后端：`cd backend-py && uv sync --frozen`
   - 桌面：`cd desktop && bun install --frozen-lockfile`
3. 修改后运行相关检查（按改动范围选择）：
   - `OPENDESIGN_GATE_MODE=strict node scripts/audit-secrets.mjs`
   - `sh scripts/audit-public-docs.sh .`
   - `cd web && bun run typecheck && bun run lint && bun run test`
   - `cd backend-py && uv run lint-imports && uv run pytest tests/ -q`
   - `cd desktop && bun run typecheck && bun test test/`
   - 涉及公开导出边界时：`sh scripts/public-release-export.sh "$PWD" /tmp/opendesign-public-export && sh scripts/public-release-audit.sh /tmp/opendesign-public-export`
4. 提交 PR 时说明动机、行为变化、测试结果与未验证项。不要伪造测试通过结果；缺少依赖或环境无法执行的测试请如实说明。

## 禁止提交的内容

- `.env`、`.env.*`（示例模板除外）、`.local/`、`data/`、`artifacts/`、`test-evidence/`、本地数据库、日志与构建产物。
- 真实 API Key、访问令牌、私钥、Cookie、会话标识、个人邮箱、个人绝对路径、内网地址或私有 CI 密钥名/值。
- 打包生成的 `*.opendesign-plugin`、`*.dmg`、`node_modules/`、`.venv/`、`__pycache__/`、`dist/`。
- 未经确认的第三方素材或模型文件；新增素材时请在 PR 中写明来源、作者与许可证。

## 代码与插件约定

- 后端：遵守 `backend-py/pyproject.toml` 中的 import-linter 约束，AgentScope 只允许出现在 `domains/assistant_engine/agentscope_adapter.py`；不要静默放宽架构边界。
- 前端：保持现有 TypeScript/ESLint 规则，避免为临时需求引入不必要的大依赖。
- 插件：使用 `packages/plugin-sdk` 的类型；在 `package.json` 或清单中准确声明作者、版本、许可证与第三方来源；不要修改既有协议行为来掩盖不兼容。
- 根目录 `VERSION` 与桌面版本保持一致；不要把组件内部版本随意改写为全局版本。
- 不要改写既有许可证、版权声明或第三方声明文件，除非你同时在 PR 中给出权利依据。

## 许可证与贡献授权

本项目采用 Apache License 2.0（见 [LICENSE](LICENSE)，版权人 EveryTime玉米）。请确保你有权按 Apache-2.0 许可提交你的贡献；若贡献包含第三方代码、素材或模型，请同时提供其许可证与署名信息。不要在未确认的情况下替项目新增或改写许可证声明。

## 行为准则与安全问题

- 参与讨论和贡献即表示同意遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
- 发现安全漏洞请勿公开提交 issue，按 [SECURITY.md](SECURITY.md) 私下报告。