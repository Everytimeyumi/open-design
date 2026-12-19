# openDesign Skills 官方接入包

提供 openDesign 画布工作 Skill 和两个通用 Skill。市场 MCP 连接在真实服务地址确认前保持停用，不提供占位远程地址。公共查询不需要模型 Key、投稿凭据或运行中的 openDesign。投稿通过独立的 CLI 浏览器授权进行。

`skills/opendesign-canvas` 是桌面版「一键接入 Claude Code / Codex」安装的同一份技能：桌面端接入时把它写入对应 Agent 的用户级技能目录，断开时移除。这里的文件是唯一可编辑来源，后端嵌入副本由 `scripts/sync-agent-skill.mjs` 同步。

此目录是待审查的接入包源码，不代表公共目录已上架或生产服务已开放。生产地址在后端和官网完成部署、联调后才可填写到 `mcp.json` / `mcp.claude.json` 并启用 MCP；当前空配置表示停用。

- `plugin.json`、`mcp.json`：Agent Plugins 1.0 格式，Codex 使用；MCP 待配置。
- `.claude-plugin/plugin.json`、`mcp.claude.json`：Claude Code 适配，复用同一份 Skill；清单未引用 MCP。
- 仓库 `.agents/plugins/marketplace.json` 与 `.claude-plugin/marketplace.json`：各宿主的仓库来源入口。
- `skills/`：openDesign 画布工作方法、寻找技能、整理投稿的三个工作流，不打包整个社区目录。

本地构建 CLI：在仓库根目录执行 `go -C backend build -o ../.local/bin/opendesign ./cmd/opendesign`，然后运行 `.local/bin/opendesign skills help`。只读 MCP 路径为 `/api/opendesign/skillhub/v1/mcp`；远程地址待配置，测试时可显式指定本机市场。安装包不运行 shell hook 或 npm 生命周期脚本。

宿主校验使用其实际提供的命令：Claude Code 为 `claude plugin validate ./plugins/opendesign-skills --strict`；Codex 的清单以官方 Agent Plugins schema 和实际宿主版本为准。清单校验不等于已安装、已启用或进入官方精选目录。

规范来源：[OpenAI 插件打包](https://developers.openai.com/plugins/build/plugins)、[Claude 插件清单](https://code.claude.com/docs/en/plugins-reference)。
