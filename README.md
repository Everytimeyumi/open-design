# openDesign

**本地优先的 AI 设计与创作工作台**。在自由画布中连接简报、文本、素材、模型与生成任务，让一次生成变成可继续编辑、迭代和积累的创作工程。

**简体中文** | [English](#english)

**核心特性：** 可自定义 Agent 与多 Agent 团队 · ModelScope 免费 API-Inference / 魔粒 · 无限画布与本地优先存储 · 插件、技能与从剧本到成片的工作流。

> 最快上手：Web 开发运行 `./start-web.sh`，桌面端运行 `./package-desktop.sh --installer`。加入 QQ 交流群：**663050824**。开源协议：Apache-2.0。

## 简体中文

### 核心亮点

- **可自定义 Agent 与多 Agent 团队**：基于 [AgentScope](https://github.com/agentscope-ai/agentscope) 构建 Agent 运行时；内置导演与预置助手，支持创建自定义助手、配置人设 / 能力范围 / 工具 / 技能 / 模型，以及把最多 8 名成员编成可委派、可汇总的团队。
- **ModelScope 免费 API-Inference 与魔粒**：内置 ModelScope 渠道，覆盖文本与视觉多模态、异步生图 / 图片编辑、异步视频生成、异步音乐生成；可使用 ModelScope 免费 API-Inference 额度，并支持用魔粒兑换调用额度。
- **自由无限画布与本地优先**：缩放、平移、节点连线、撤销重做与工作流复用；内置 22 类节点，插件可扩展节点类型。数据默认留在本机：SQLite WAL 主库、媒体落盘、AES-256-GCM 加密保存模型密钥。
- **多模型渠道与插件生态**：73 个 `manifest.json` 声明式协议插件 + 4 个代码插件，内置插件 SDK，支持自定义渠道、Base URL、连通性测试、代理与出网白名单。
- **从剧本到成片的一体化流程**：项目库、角色与镜头、分镜表、章节工作流、风格档案、提示词模板、时间线与浏览器端 FFmpeg（wasm）导出，以及视频超分 / 智能擦除等专用媒体能力。
- **面向长期创作的任务运行时与技能系统**：任务持久化与租约、崩溃恢复、取消状态机、幂等提交、结果物化回填、失败分类与中文原因；SKILL.md 技能版本、回滚、私人副本、助手钉选与 GitHub 导入。

### 界面预览

以下截图均来自真实运行的 openDesign 桌面端（深色主题，1440×1260 内容区、2× DPR、2880×2520 输出），未对界面或结果做伪造、拼接；完整图注与更多说明见 [captions.md](docs/assets/readme/captions.md)。

| 首页 / 工作台总览 | 自由无限画布 |
| --- | --- |
| ![首页工作台：新建画布入口、快捷创作入口与最近项目](docs/assets/readme/screenshots/01-home-overview.png) | ![无限画布：创作简报、分镜脚本、参考首帧与视频节点及连线](docs/assets/readme/screenshots/02-canvas-overview.png) |

> 画布截图展示工作区中此前真实生成的猫咪图片与视频素材及其节点连线布局；这些素材用于呈现画布组织方式，并非某次新生成任务的实时结果。

### 可自定义 Agent

新建对话默认使用 **openDesign**。在画布助手标题处切换 16 位设计助手或 7 支内置团队。打开「创作助手 → 设计模板」可以改显示名、补充要求、模型和工具，设置请求和工具限额，调整成员顺序或恢复默认。可复制模板，也可从空白创建团队。清空工具后仅可咨询。停用成员会使相关团队暂时不可用。

- **单人试用**　选中文本节点，输入“把标题的周五改成周六”，核对写入确认卡。可用操作由角色和本轮权限决定，包括创建文本或图片草稿、连接已选节点、移动选区、配置媒体草稿、绑定已引用素材和准备生成提案。图片草稿尚无生成结果。素材引用不能证明模型看过图片或视频。
- **单图观察**　默认关闭。管理员可将后端环境变量 `OPENDESIGN_DESIGN_VISION_MODEL` 设为已核实支持图片的模型键。具备看图权限的设计助手在非计划模式下，收到 `/看图 描述构图` 和一份本地 PNG 分析附件（最多 2 MiB）时，会向匹配的模型发送图片和问题，可能额外计费。清空变量并重启后端可关闭。
- **团队协作**　发简报前可预选交付范围。输入 @ 搜索成员或画布素材。咨询成员不会推进阶段，选择安排任务才会指派。暂停后可补充要求，恢复后仍需手动继续。默认逐步推进。选好协作方式并点击「开始连续推进」才会连续调用模型，可能产生费用。均衡模式在评审和汇总前停下，自主模式可继续这两步。方向确认、预算用尽、异常或断线都会停止推进，重连不会自行重启。「停止后续推进」允许当前阶段完成。生成和画布写入仍需分别审批。
- **团队试用**　选择品牌设计团队，发送品牌、受众、载体与约束。点击头像查看成员和交接，点击顶部进度查看阶段详情。在「成果」按阶段筛选并返回原消息，在「工作记录」查看用量。按底部待办逐步继续，选用候选方向或手填要求。如有必选问题，填入推荐后仍需确认。交付范围默认全部，勾选后可预览前置任务，取消所有勾选时需重新选择或点击「恢复全部交付」。团队自动保留前置步骤和评审。界面团队扩展页面前还会要求确认代表页面。方向、画布写入和付费生成分别确认。开启长期记忆后，勾选保存才会把方向用于后续项目对话。评审发现阻塞问题时，按问题单退回作者修订。同一成果连续两次出现相同阻塞问题时，请人工核对后新建对话。取消团队任务会停止后续阶段，使未执行提案失效，保留已有操作。返工前先核对受影响的版本。历史稿保留，返工不回滚用户已编辑的画布。运行中修改团队配置后请新建对话。每次继续都可能调用配置的模型并产生费用。
- **分镜**　选择影视或分镜角色，用 `/分镜 ` 加需求明确开启本轮脚本工具，例如“/分镜 新建三行脚本”。修改已有脚本时先选中节点。改动首帧或视频提示词可能同步关联草稿，需要同时选中关联节点。
- **配置试跑**　在设计模板中按类型、领域、工具或可用性筛选。展开“本地试跑”，核对各模式的可用工具、阶段依赖、确认点与请求限额。试跑不保存设置，不发送简报。保存两次后，展开“比较个人修订”，输入旧修订号，可对照当时的个人设置和当前已保存的设置。比较不会套用旧权限或丢弃草稿。
- **继续和恢复**　用阶段按钮推进时，默认不附带输入区资料。需要时勾选本次共享的节点、附件和技能，不会发送未提交的文字。展开阶段记录可核对用量、版本和授权引用。重选方向后，已移出范围的阶段仍可查看历史用量。若显示中断，先查画布与历史，再结算用量。结算不会重发操作。相同原稿在同一助手会话中重试会复用节点，需要副本时请明确要求使用新批次。
- **设计方法**　24 项本地方法在技能页按需添加，在对话中选择版本。若无法校验版本或正文，请核对安装状态并重新选择。团队阶段内容保存在本机，参与模型会收到相关资料。不要在简报中加入凭据。

openDesign 的 Agent 运行时基于 **AgentScope**（Apache-2.0，SysML team of Alibaba Tongyi Lab）：[项目仓库](https://github.com/agentscope-ai/agentscope) · [官方文档](https://docs.agentscope.io/)。后端通过 `agentscope==2.0.13` 接入，并且只允许由 `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py` 单点适配。

- **内置与预置助手**：内置「导演」负责统筹画布创作，可读取、编辑并准备生成方案；其身份、工具边界与启用状态由代码锁定，只能调整名称、描述、人设、技能与模型。另内置「视觉分析」「分镜策划」「提示词工程」三位预置助手。
- **自定义 Agent 配置**：

| 配置项 | 说明 |
| --- | --- |
| 名称与描述 | 名称在同用户内唯一；描述概述职责 |
| 人设（Persona） | 用自然语言描述职责、语气与工作方式，只影响助手的职责与语气，不改变画布数据 |
| 能力范围 | 只读 / 可编辑画布；导演权限由内置导演独占，自定义助手最高为「可编辑画布」 |
| 可用工具 | 按能力上限过滤 AgentScope 内置工具：Read、Glob、Grep、FileWrite、FileEdit、Bash、PowerShell、AskUser；`Bash` / `PowerShell` 执行需确认，写入类工具走审批；Plan Mode 下只暴露只读工具与 AskUser |
| 技能与模型 | 可使用全部技能或指定技能，并选择跟随默认或指定已启用的模型 |
| 助手管理 | 支持新建、编辑、复制、停用、删除；预置助手不可删除、不可获得导演权限或编成团队，可复制为自定义助手后继续调整 |

- **创作与安全机制**：生成方案先冻结为待确认提案，用户确认后才提交执行；写操作、命令执行与技能脚本运行都经过确认卡 / 审批弹窗；支持 Plan Mode、AskUser 问询停泊与回答 / 取消续跑、上下文自动与手动压缩、轮次预算、会话持久化与中断续跑。
- **长期记忆与工作区沙箱**：长期记忆以本地 Markdown 文件保存在 `<dataDir>/agent-memory/<userId>/<agentId>/Memory/`（按用户与助手隔离，可查看与清除本助手记忆）；文件 / 命令工具默认限制在 `<dataDir>/assistant-workspace/<userId>/` 及用户额外配置的工作区根目录内，经 `realpath` 约束并过滤敏感文件。

| 创作助手列表（含新建助手 / 组建团队入口） | 自定义 Agent 编辑抽屉（人设、能力范围、工具、模型与技能） |
| --- | --- |
| ![创作助手列表：内置助手、自定义助手、团队卡片，以及新建助手和组建团队入口](docs/assets/readme/screenshots/03-agents-list.png) | ![自定义 Agent 编辑抽屉：名称、描述、人设、能力范围、限定可用工具、模型与技能](docs/assets/readme/screenshots/04-agent-editor.png) |

### 多 Agent 团队协作

- **组建团队**：可创建团队并添加最多 **8 名成员**；只允许选择已启用、非导演、非团队、非自己的助手。团队领导由可编辑权限上限约束，团队成员按各自的 `toolMode` / `toolIds` 拥有独立权限与工具；团队深度固定为 1，成员不能再带团队或获得导演权限。
- **委派与汇总**：团队使用 AgentScope `TeamPipeline`，由领导委派任务、汇总成员结论；委派卡展示成员状态与任务摘要，成员工具日志不外泄到主对话。
- **对话切换与上下文**：画布 Agent 侧栏可按回合切换助手身份（流式回复期间禁用切换，切换只影响下一条消息）；上下文按「会话 + 助手」分区存储，历史恢复时重建身份标签与委派卡。
- **审批与确认**：团队领导可修改画布并准备生成提案；提案经用户点击「确认生成」后才提交任务，取消不会产生生成。团队写操作与成员确认同样经过确认卡流程。

| 团队编辑抽屉（团队人设与成员） | 画布 Agent 侧栏（团队发起 3 次委派） | 生成提案确认卡（真实运行状态） |
| --- | --- | --- |
| ![团队编辑抽屉：名称、描述、团队人设、能力范围、模型与技能、3 位团队成员与添加成员入口](docs/assets/readme/screenshots/05-team-editor.png) | ![画布内 Agent 侧栏：团队「短片组」正在处理，分镜策划师、美术指导、剪辑导演同时处理中](docs/assets/readme/screenshots/06-agent-team-demo.png) | ![团队汇总后的「确认生成」提案卡：模型、5 秒、16:9、720p、英文提示词与确认按钮](docs/assets/readme/screenshots/06b-generation-proposal.png) |

> 说明：提案卡截图来自一次真实运行，该轮中「剪辑导演」显示未完成、团队状态为「部分完成」，截图如实保留了这一状态。

### ModelScope 免费魔粒 / 免费 API-Inference

openDesign 已内置 ModelScope 渠道（插件 `plugin-packages/opendesign-plugin-modelscope`，已列入后端内置插件清单），在 App 中进入 **「模型配置 → 模型服务（渠道）→ ModelScope」** 即可配置使用魔搭社区的免费 API-Inference 能力。

**四类能力与内置预设模型示例：**

| 能力 | 内置预设模型 | 说明 |
| --- | --- | --- |
| 文本 + 视觉多模态 | `Qwen/Qwen3.5-35B-A3B` | OpenAI 兼容对话，参考图以 `image_url` content 数组传入，可用于看图与反推提示词 |
| 异步生图 / 图片编辑 | `MiniMax/MiniMax-H3-Image`、`Qwen/Qwen-Image-2.1-Turbo`、`openmoss/MOSS-Image-SFT` | 异步任务；参考图上限随模型预置（如 H3-Image 支持 1 张，Qwen-Image-2.1-Turbo 支持 2 张，MOSS-Image-SFT 仅支持文生图） |
| 异步视频生成 | `MiniMax/MiniMax-H3` | 支持文生视频与单张图生视频；时长 3 / 5 / 10 秒、多种画幅与 480p / 720p / 1080p 档位 |
| 异步音乐生成 | `ACE-Step/acestep-v15-xl-sft`、`MiniMax/MiniMax-Music3` | 异步任务，使用 `prompt` + `lyrics` + `duration` |

> 模型 ID 会随 ModelScope 上下线变化，请以模型页右侧的 API-Inference 范例为准。

**前提条件与配置步骤：**

1. 注册并登录 ModelScope 账号，**绑定阿里云账号并完成实名认证**（免费推理 API 由阿里云提供算力支持）。
2. 在 [Access Token 页面](https://modelscope.cn/my/myaccesstoken) 获取访问令牌（`ms-...`）。
3. 在「模型配置 → 模型服务（渠道）」选择 **ModelScope**，填入 API Key；Base URL 保持默认 `https://api-inference.modelscope.cn/v1`，勾选要启用的预设模型并保存。
4. 密钥保存在本机 `<dataDir>/local-model-config.json`（AES-256-GCM 本地加密、文件权限 `0600`，读回时脱敏为占位值），不会明文回显。
5. 从渠道拉取模型只返回对话类模型；AIGC 生图 / 生视频 / 音乐模型需**手动按模型页上的 ID 添加，并选择正确协议**（`modelscope-image` / `modelscope-video` / `modelscope-audio`）。

**免费额度与使用边界：**

- ModelScope API-Inference 面向注册用户免费提供，定位为**非商业、非盈利**产品，**不提供 SLA**，并发按平台压力动态限流，建议单并发使用；高并发或大额度需求请改用 [API-Provider](https://www.modelscope.cn/docs/model-service/API-Inference/api-provider)。
- 支持用**魔粒**兑换调用额度，官方规则按模型档位按次扣减：轻量模型 0.5 魔粒/次、主流模型 1 魔粒/次、旗舰模型 2 魔粒/次；具体以 ModelScope 官方页面为准。
- 上游错误会带可读原因（如额度不足或队列已满）并透传到任务失败诊断与重试入口。

**官方文档与项目说明：**

- [API 推理介绍](https://www.modelscope.cn/docs/model-service/API-Inference/intro) · [API-Inference 使用限制](https://www.modelscope.cn/docs/model-service/API-Inference/limits)
- [AIGC 模型库](https://www.modelscope.cn/aigc/models) · [Token 管理](https://www.modelscope.cn/docs/accounts/token)
- [账号注册与登录](https://www.modelscope.cn/docs/accounts/registration) · [绑定阿里云账号](https://www.modelscope.cn/docs/accounts/aliyun-binding-and-authorization)
- [魔粒体系说明](https://www.modelscope.cn/docs/magicube/intro) · [问题反馈](https://www.modelscope.cn/docs/community/contact-us)
- 项目内整理与实测对照：[docs/modelscope-api-inference.md](docs/modelscope-api-inference.md)

### 无限画布与本地存储

画布、项目、素材、任务与模型配置默认保存在本机工作区；密钥只保存在本地，不写入画布、素材或任务记录。

- **自由无限画布**：支持缩放、平移、节点连线、撤销 / 重做与工作流复用；画布修订号 CAS 冲突检测、快照与版本历史、节点媒体投影与参考素材审核。
- **22 类内置节点**：图片、文本、绘图、分镜脚本（含分镜表）、技能、生成配置、视频、音频、背板、可复用工作流、工作流进度、Markdown、SVG、HTML、全景、对比、图表、调色、媒体转换、AI 超分、批量创作表、导演台；插件可通过节点注册表注册新的命名空间节点类型。
- **本地优先的数据边界**：

| 数据 | 位置与机制 |
| --- | --- |
| 主库 | `<dataDir>/open_ai_canvas.db`（单文件 SQLite，WAL 模式，`busy_timeout=5000`） |
| 媒体与产物 | 由 `resource_store` / `resource_derive` 落盘到 `<dataDir>/` 下的资源存储 |
| 模型配置与密钥 | `<dataDir>/local-model-config.json`（磁盘上为加密信封）与 `<dataDir>/.settings-key`（`0600`，AES-256-GCM）；密钥仅存本机，不进入画布、素材或任务记录 |
| 助手长期记忆 | `<dataDir>/agent-memory/<userId>/<agentId>/Memory/`（Markdown + `MEMORY.md` 索引，按用户与助手隔离） |
| 助手工作区沙箱 | `<dataDir>/assistant-workspace/<userId>/`，支持额外配置最多 8 个工作区根目录，所有路径经 `realpath` 约束并过滤敏感文件 |

- **默认数据目录**：macOS `~/Library/Application Support/openDesign`、Windows `%APPDATA%\openDesign`、Linux `${XDG_CONFIG_HOME:-~/.config}/openDesign`。
- **Web 与桌面共享**：Web 开发后端与 Electron 桌面端默认使用同一个本地数据目录，共用 `open_ai_canvas.db` 与加密模型配置；同一目录有实例锁，不能同时打开，需要并行运行时可用 `--data-dir <目录>`（桌面端）或 `CANVAS_BACKEND_DATA_DIR=<目录>`（Web 后端）指定独立目录。
- **断网可用**：断网时可继续编辑画布、浏览本地资产与配置本地渠道；仅在发起生成、访问市场等动作时出网。桌面端不内置免配置模型，模型渠道由用户自行配置。

### 技能、插件、工作流与成片

- **技能系统（SKILL.md）**：导入与归档、版本记录、版本切换与回滚、私人改写副本、助手按需钉选技能、GitHub 仓库导入与同步；技能调用经确认后执行。技能市场与投稿依赖外部 hub 端点（见「当前限制」）。
- **插件与多模型渠道**：仓库包含 73 个 `manifest.json` 声明式协议插件与 4 个代码插件（`opendesign-plugin-ll2`、`opendesign-plugin-market`、`opendesign-plugin-modelscope`、`opendesign-plugin-slot-test`）；内置插件 SDK 与插槽机制，支持自定义渠道、Base URL、密钥本地加密、连通性测试、自定义代理与出网白名单、模型能力准入。

![插件页：应用插件列表、状态与安装入口](docs/assets/readme/screenshots/09-plugins.png)

- **从剧本到成片**：项目库与项目模板、角色与镜头、项目素材与候选、章节应用与项目工作流、风格档案、提示词模板；时间线渲染计划、时间线任务与浏览器端 FFmpeg（wasm）导出；视频智能擦除、视频超分（按渠道 + 模型配置）及 `tools/depth-capture/` 深度采集工具源码。
- **可靠的任务运行时**：任务落库与租约领取 / 续期、崩溃后租约回收、取消状态机、幂等提交、结果物化回填、失败分类与中文原因、后端定价 / 额度校验与费用预估（界面不展示计费文案）。真实界面会在失败卡片中保留原因与重试 / 查看详情入口。
- **工程与安全**：AgentScope 单点防腐层由 import-linter 强制校验；提供机密扫描、公共文档审计、公开导出审计、结构预算、品牌审计脚本；诊断采集与脱敏诊断包导出；Electron 桌面打包与自动更新框架；插件 SDK、本地 HTTP API 与只读客户端写闸门。

### 快速开始

**环境要求：**

- **Bun** 1.3.9（`web/package.json` 指定 `bun@1.3.9`；Docker 镜像使用 `oven/bun:1.3.13`）
- **Node.js 20+**（运行 `scripts/*.mjs` 辅助脚本与部分测试）
- **Python 3.12+**（后端与 `tools/depth-capture`；`backend-py/.python-version` 为 `3.12`）
- **uv**（Python 依赖同步与运行）
- **Docker**（可选，用于 Compose 启动前后端）
- 桌面端打包需要平台原生构建工具；桌面安装包未内置 ffmpeg / ffprobe，需要视频截帧或转码时请安装 ffmpeg 并加入 `PATH`，或设置 `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH`。

**桌面端（当前平台构建安装包）：**

```bash
# macOS / Linux；Windows 使用 package-desktop.ps1 或 package-desktop.bat，需在目标平台构建
./package-desktop.sh --installer   # 生成当前平台安装包；--dir 只生成未打包目录
```

更完整的桌面端步骤、Windows 原生 / 交叉构建与回环通道排查见 [docs/desktop-and-windows.md](docs/desktop-and-windows.md)。Electron 桌面端构建脚本覆盖 macOS / Windows / Linux，Python sidecar 需在目标操作系统上原生打包。

**Web 开发模式（macOS / Linux）：**

```bash
./start-web.sh                     # Windows 使用 start-web.ps1 或 start-web.bat
```

脚本会自动安装依赖、同时启动 Python 后端（默认 `127.0.0.1:8080`）与 Vite 前端（默认 `http://localhost:3000`），并注入本机联调所需的 `OPENDESIGN_UI_BOOTSTRAP`、`OPENDESIGN_ALLOWED_ORIGINS` 与 `VITE_OWNER_TOKEN`。

**Docker Compose：**

```bash
# 本地镜像模式
docker compose -f docker-compose.local.yml up --build

# 开发热更新模式（需先创建本地挂载目录）
mkdir -p .local/project-workbench-debug .local/cache/uv .local/cache/backend-venv
docker compose -f docker-compose.dev.yml up
```

默认访问 `http://localhost:3000`。服务端 profile 没有启动令牌，不要把后端直接暴露到公网；开发用的 Compose 已将后端端口绑定到 `127.0.0.1`。

### 环境变量

下表只列变量名与用途，不包含任何值。请把本地配置放在被忽略的 `.env` 或 shell 环境中，不要提交。

| 变量名 | 用途 |
| --- | --- |
| `CANVAS_PROFILE` | 后端运行 profile（例如本地或 `server` 模式） |
| `CANVAS_BACKEND_ADDR` | 后端监听地址（容器内通常由 Compose 注入） |
| `CANVAS_BACKEND_DATA_DIR` | 后端本地数据目录 |
| `CANVAS_WORKER_CONCURRENCY` | 后台任务 worker 并发数 |
| `CANVAS_ALLOW_PRIVATE_UPSTREAMS` | 是否允许访问私有网段上游（本地调试谨慎开启） |
| `CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS` | 私有上游允许列表 |
| `CANVAS_BUILD_VERSION` | 覆盖构建 / 运行时版本；未设置时读取根目录 `VERSION` |
| `VITE_API_PROXY_TARGET` | Vite 开发服务器 `/api` 代理目标 |
| `VITE_CANVAS_BACKEND_URL` | 前端显式指定的后端地址 |
| `OPENDESIGN_FULL_MEDIA_RESOURCES` | 是否构建 / 打包完整媒体资源（设为 `0` 构建精简版） |
| `OPENDESIGN_DIST_PLATFORM` | 生成第三方声明与 sidecar 时的目标平台；交叉构建 Windows sidecar 时设为 `windows-amd64` |
| `OPENDESIGN_GATE_MODE` | 机密扫描门禁模式；发布审计使用 `strict` |
| `MODELSCOPE_ACCESS_TOKEN` | 仅本地探测脚本可能使用的 ModelScope 令牌；不要提交，若曾分发请轮换 |
| `OPENDESIGN_OWNER_TOKEN` / `VITE_OWNER_TOKEN` | 本地运维接口鉴权令牌；不要提交。Web 开发时 `VITE_OWNER_TOKEN` 需取后端数据目录 `agent_owner_token` 的值 |
| `OPENDESIGN_UI_BOOTSTRAP` | 设为 `1` 时允许本机同源页面签发内置助手 UI 会话（仅本地 Web 开发使用） |
| `OPENDESIGN_ALLOWED_ORIGINS` | 逗号分隔的附加同源来源，本地 Web 开发时放行 Vite 开发地址 |
| `VITE_DESKTOP_LAUNCH_TOKEN` | 桌面壳启动 Web 时的本地启动令牌；不要提交 |
| `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` | 指定视频截帧 / 转码使用的 ffmpeg 可执行文件路径 |

> 不要把 `.env`、`.local/`、`data/`、`artifacts/` 中的任何内容提交到公开仓库。仓库根目录 `.gitignore` 与公开导出脚本已排除这些路径。

### 插件与 Agent 开发入口

- 插件 SDK 与类型：`packages/plugin-sdk/README.md`、`packages/plugin-sdk/index.d.ts`
- 声明式协议插件：`plugin-packages/*/manifest.json`、`plugin-packages/generate-catalog.mjs`、`plugin-packages/build-packages.sh`
- 内置代码插件示例：`plugin-packages/opendesign-plugin-ll2/`、`opendesign-plugin-market/`、`opendesign-plugin-modelscope/`、`opendesign-plugin-slot-test/`
- 插件开发文档：[docs/content/docs/plugins/plugin-development.mdx](docs/content/docs/plugins/plugin-development.mdx)
- 宿主插件安装与校验：`backend-py/src/opendesign_backend/domains/plugins/`
- Agent 运行时与单一适配层：`backend-py/src/opendesign_backend/domains/assistant_engine/`（AgentScope 只允许出现在 `agentscope_adapter.py`）
- 架构与功能事实来源：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)、[docs/FEATURES.md](docs/FEATURES.md)、[docs/features/M-05-builtin-assistant.md](docs/features/M-05-builtin-assistant.md)

提交插件前请确认包清单中的 `license`、作者与第三方来源声明；真实 API Key 不得写入源码或夹具。

### 测试、审计与版本

```bash
# 机密扫描（严格模式；非 git 工作区会自动跳过私有 / 生成目录）
OPENDESIGN_GATE_MODE=strict node scripts/audit-secrets.mjs

# 公共文档审计
sh scripts/audit-public-docs.sh .

# 公开导出与导出树审计
sh scripts/public-release-export.sh "$PWD" /tmp/opendesign-public-export
sh scripts/public-release-audit.sh /tmp/opendesign-public-export

# 结构预算
node scripts/structure-budget.mjs

# 前端
cd web && bun run typecheck && bun run lint && bun run test

# 后端
cd backend-py && PYTHONPATH=src uv run lint-imports && uv run pytest tests/ -q

# 桌面端
cd desktop && bun run typecheck && bun test test/

# 脚本单测
node --test scripts/audit-secrets.test.mjs scripts/audit-brand.test.mjs scripts/configure-ubuntu-apt.test.mjs
```

部分浏览器端测试依赖 Playwright / Chromium 与本机环境；若缺少浏览器或系统依赖，请按实际失败原因补装对应工具，不要跳过或伪造结果。

- 根目录 `VERSION` 是发布版本源（`vMAJOR.MINOR.PATCH`），当前为 `v1.0.0`。
- `desktop/package.json` 与桌面安装包版本跟随 `VERSION`（去掉前缀 `v`）；`web/package.json` 与 `backend-py/pyproject.toml` 在发布时与 `VERSION` 同步。
- `packages/plugin-sdk`、`plugins/*` 与 `plugin-packages/*` 是可独立演进的分发单元，保留各自版本号。

### 当前限制

- **技能市场 / 社区端点**：未配置 `OPENDESIGN_SKILLHUB_URL` 时，技能市场、投稿与设备码授权相关 hub 路由返回 503（`market_not_configured`）；本地技能导入 / 管理、GitHub 导入与版本回滚仍可用。插件精选仓库等外部发现端点也仍待权威配置。
- **随包 CLI**：当前安装包不包含 `opendesign` CLI，外部 Agent 的一键接入返回 `cli_unavailable`；本地 HTTP API、客户端注册与只读客户端写闸门可用。
- **官方托管算力**：官方托管算力渠道未启用，官方托管媒体服务已下线；生成能力依赖用户自配渠道（内置 ModelScope 预设可直接填写 Token 使用，桌面端不内置免配置模型或密钥）。
- **安装包签名与公证**：首个 macOS 包未完成正式签名与 Apple 公证（`identity: null`、`hardenedRuntime: false`），Windows 安装包默认未签名；正式分发前需配置平台签名证书与公证流程。
- **专业媒体处理**：视频超分 / 智能擦除等处理类能力依赖自配「渠道 + 模型」；深度采集组件下载与部分专用运行时依赖外部组件或权威下载源，并非全部开箱即用。
- **ModelScope AIGC 模型发现**：`/v1/models` 仅返回对话模型，AIGC 模型需手动按模型页 ID 添加并选择正确协议；模型上下线与额度规则由 ModelScope 控制。

### 社区与交流

- **QQ 交流群：663050824**
- GitHub 仓库：[Everytimeyumi/open-design](https://github.com/Everytimeyumi/open-design)
- 欢迎提交 Issue 与 Pull Request；安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提交 issue。

### 开源协议与致谢

- **openDesign**：Apache License 2.0，Copyright 2026 EveryTime玉米。见根目录 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。
- **Open AI Canvas**（[ddcat-ai/open-ai-canvas](https://github.com/ddcat-ai/open-ai-canvas)，MIT License，Copyright (c) 2026 ddcat and Open AI Canvas contributors）：本项目 66 个 `plugin-packages/*` 声明式协议插件派生自该项目，相关包内保留上游 MIT 声明；`plugins/opendesign-skills` 也保留 MIT 署名。
- **AgentScope**（[agentscope-ai/agentscope](https://github.com/agentscope-ai/agentscope)，Apache-2.0，SysML team of Alibaba Tongyi Lab；[官方文档](https://docs.agentscope.io/)）：通过 `agentscope==2.0.13` 运行时依赖使用，仅由 `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py` 单点适配。
- 其余第三方组件、字体、模型与素材声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 贡献、安全与治理

- 贡献指引：[CONTRIBUTING.md](CONTRIBUTING.md)
- 安全漏洞报告：[SECURITY.md](SECURITY.md)
- 项目治理：[GOVERNANCE.md](GOVERNANCE.md)
- 行为准则：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

---

## English

**A local-first AI design and creative workbench.** Connect briefs, text, assets, models, and generation tasks on a freeform infinite canvas, turning each generation into an editable, reusable creative project.

[简体中文](#简体中文) | **English**

**Highlights:** Customizable agents and multi-agent teams · ModelScope free API-Inference / Magicube · Infinite canvas and local-first storage · Plugins, skills, and an end-to-end script-to-final-cut workflow.

> Fastest start: run `./start-web.sh` for web development or `./package-desktop.sh --installer` for the desktop app. Join our QQ group: **663050824**. License: Apache-2.0.

### Highlights

- **Customizable agents and multi-agent teams**: Agent runtime built on [AgentScope](https://github.com/agentscope-ai/agentscope); includes a built-in Director and preset assistants, supports custom agents with configurable persona / capability scope / tools / skills / model, and teams of up to 8 members that delegate work and synthesize results.
- **ModelScope free API-Inference and Magicube**: Built-in ModelScope channel covering text + vision, asynchronous image generation / editing, asynchronous video generation, and asynchronous music generation; uses ModelScope's free API-Inference quota and supports Magicube (魔粒) credits.
- **Freeform infinite canvas with local-first storage**: Zoom, pan, node connections, undo / redo, and reusable workflows; 22 built-in node types plus plugin-extensible node types. Data stays on your machine: SQLite WAL database, media on disk, and AES-256-GCM encrypted model credentials.
- **Multi-provider plugins and protocols**: 73 declarative protocol plugins with `manifest.json` + 4 code plugins, a plugin SDK, custom channels, Base URLs, connection tests, proxies, and outbound allowlists.
- **Script-to-final-cut workflow**: Project library, characters and shots, storyboard tables, chapter workflows, style profiles, prompt templates, timeline and browser-side FFmpeg (wasm) export, plus specialized media capabilities such as video upscaling / smart erase.
- **Durable task runtime and skill system**: Persistent tasks and leases, crash recovery, cancellation state machine, idempotent submissions, result materialization, failure classification with readable Chinese reasons; SKILL.md versioning, rollback, private copies, assistant skill pinning, and GitHub import.

### Screenshots

All screenshots below come from the real openDesign desktop app (dark theme, 1440×1260 content area, 2× DPR, 2880×2520 output). No UI or result was fabricated or composited. See [captions.md](docs/assets/readme/captions.md) for full bilingual captions and additional notes.

| Home / workspace overview | Freeform infinite canvas |
| --- | --- |
| ![Home workspace with new canvas, quick actions, and recent projects](docs/assets/readme/screenshots/01-home-overview.png) | ![Infinite canvas with creative brief, storyboard script, reference frame, video node, and connections](docs/assets/readme/screenshots/02-canvas-overview.png) |

> The canvas screenshot shows cat image and video assets genuinely generated earlier in the workspace, arranged with nodes and connections; they demonstrate the canvas layout rather than a live result from a new generation run.

### Customizable Agents

New conversations start with **openDesign**. Use the canvas assistant header to choose from 16 assistants and 7 built-in teams. In Assistants → Design templates, edit the display name, instructions, model and tools, adjust usage limits, reorder members or restore defaults. You can copy templates or create a team from scratch. Clearing all tools limits the assistant to advice. Disabling a member makes dependent teams unavailable.

- **Solo** Select a text node, ask to change Friday to Saturday in its title and review the write request. Depending on the role, assistants can create text or image drafts, connect selected nodes, move selections, configure media drafts, bind referenced assets and propose generation. An image draft contains no generated output. A media reference alone does not establish visual access.
- **Image inspection** Disabled by default. An administrator can set `OPENDESIGN_DESIGN_VISION_MODEL` to a verified image-capable model key. Outside plan mode, a permitted role can send one local PNG analysis attachment (up to 2 MiB) and the question to that matching model when you type `/看图 Describe the layout`. This may incur an extra charge. Clear the variable and restart the backend to disable it.
- **Team controls** Select deliverables before sending the brief. Type @ to search members or canvas resources. Consult a member without advancing, or explicitly assign a ready task. Resuming a paused team still requires a manual step. Step-by-step is the default. Select a mode and start continuous execution to allow successive model charges. Balanced stops before review and delivery. Autonomous may include both. Decisions, budget limits, errors and disconnects stop the sequence. Reconnecting does not restart it. Stopping further steps lets the current one finish. Generation and canvas writes still require separate approval.
- **Team** Choose the brand team and supply a name, audience, applications and constraints. Open the avatars to inspect members and handoffs. Expand the progress header for stage details. Browse results by stage, return to the original messages or check usage in the work log. Follow the action at the bottom and confirm your direction. Suggested answers fill the form and still require confirmation. All deliverables are included by default. Selecting a subset previews prerequisites. After clearing a selection, choose an item or restore all deliverables. The team keeps prerequisites and review. The interface team asks for confirmation of a representative page before expanding variants. Direction, canvas writes and paid generation require separate decisions. With long-term memory enabled, opt in to reuse the direction in later project conversations. Return blocking review issues to their authors for revision. If the same blocker recurs on unchanged work, review it and start a new conversation. Cancelling the team run stops further stages and invalidates pending proposals while preserving completed operations. Check the affected versions before rework. Earlier drafts and manual canvas edits are preserved. Start a new conversation after changing the team configuration. Each step can incur model charges.
- **Storyboards** Select a film or storyboard role and start the message with `/分镜 ` to enable script tools for that turn. Select the script and any linked media whose draft prompts could be updated.
- **Preview** Filter templates by type, discipline, tool or availability. Open the local preview to check tool access, stage dependencies, decisions and request limits. It does not save settings or send a brief. After two saves, open the revision comparison and enter an earlier revision number. Comparing saved settings leaves permissions and unsaved edits unchanged.
- **Resume** Stage buttons omit composer data by default. Opt in to share selected nodes, attachments and pinned skills for one step. Unsent text stays in the composer. Expand a stage to inspect usage, versions and authorized references. Stages removed from the scope retain their usage history. After interruption, review the canvas and history before reconciling usage. Reconciliation never resends operations. Retrying the same draft with the same assistant in one conversation reuses its nodes. Ask for a new batch to create a separate copy.
- **Methods** Add any of the 24 local design methods on the Skills page and pin a version in chat. Check installation and reselect the version if validation fails. Stage records stay local, but participating models receive relevant material. Keep credentials out of briefs.

openDesign's agent runtime is built on **AgentScope** (Apache-2.0, SysML team of Alibaba Tongyi Lab): [repository](https://github.com/agentscope-ai/agentscope) · [official documentation](https://docs.agentscope.io/). The backend uses `agentscope==2.0.13`, isolated to a single adapter at `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py`.

- **Built-in and preset assistants**: The built-in "Director" coordinates canvas creation, can read and edit the canvas, and prepares generation proposals; its identity, tool boundaries, and enabled state are locked in code, while its name, description, persona, skills, and model can be adjusted. Three preset assistants are also seeded: "Visual Analysis", "Storyboard Planner", and "Prompt Engineer".
- **Custom agent configuration**:

| Field | Description |
| --- | --- |
| Name and description | Names are unique per user; description summarizes responsibilities |
| Persona | Natural-language responsibilities, tone, and working style; affects the assistant's behavior and voice without changing canvas data |
| Capability scope | Read-only or canvas editor; Director permission is reserved for the built-in Director, so custom agents top out at "Canvas Editor" |
| Allowed tools | Filtered from AgentScope built-in tools by the capability ceiling: Read, Glob, Grep, FileWrite, FileEdit, Bash, PowerShell, AskUser; `Bash` / `PowerShell` execution requires confirmation, and write tools go through approval; Plan Mode exposes only read-only tools plus AskUser |
| Skills and model | All skills or selected skills; default model or a specific enabled model |
| Management | Create, edit, copy, disable, and delete; preset assistants cannot be deleted, granted Director permission, or turned into teams, but can be copied into custom assistants for further changes |

- **Creation and safety mechanisms**: Generation plans are frozen as proposals and only submitted after explicit user confirmation; write actions, command execution, and skill script runs go through confirmation cards / approval dialogs; supports Plan Mode, AskUser parking with answer / cancel resume, automatic and manual context compaction, turn budgets, session persistence, and resume after interruption.
- **Long-term memory and workspace sandbox**: Long-term memory is stored as local Markdown files under `<dataDir>/agent-memory/<userId>/<agentId>/Memory/` (isolated by user and assistant, with view and clear actions scoped to that assistant). File / command tools are confined by default to `<dataDir>/assistant-workspace/<userId>/` plus up to 8 additional configured workspace roots, constrained with `realpath` and sensitive-file filtering.

| Assistants list (with New Assistant / Build Team) | Custom agent editor drawer (persona, capability, tools, model, skills) |
| --- | --- |
| ![Assistants list with built-in agents, custom agents, team card, and New Assistant / Build Team actions](docs/assets/readme/screenshots/03-agents-list.png) | ![Custom agent editor drawer showing name, description, persona, capability scope, allowed tools, model, and skills](docs/assets/readme/screenshots/04-agent-editor.png) |

### Multi-Agent Team Collaboration

- **Building a team**: Create teams with up to **8 members**, selected from enabled, non-Director, non-team, non-self assistants. Team leaders are bounded by the canvas-editor capability ceiling; each member has independent permissions and tools via their own `toolMode` / `toolIds`. Team depth is fixed at 1: members cannot own teams or obtain Director permission.
- **Delegation and synthesis**: Teams use AgentScope `TeamPipeline`; the leader delegates tasks and synthesizes member conclusions. Delegation cards show member status and task summaries, while member tool logs are not leaked into the main conversation.
- **Per-turn switching and context**: The in-canvas Agent sidebar can switch assistant identity per turn (switching is disabled while a reply is streaming and only affects the next message); context is partitioned per session + assistant, and history restores identity labels and delegation cards.
- **Approval and confirmation**: Team leaders can edit the canvas and prepare generation proposals; tasks are submitted only after the user clicks "Confirm generation", and cancelling produces no generation. Team write actions and member confirmations also use confirmation cards.

| Team editor drawer (persona and members) | In-canvas Agent sidebar (three team delegations) | Generation proposal card (actual run state) |
| --- | --- | --- |
| ![Team editor drawer with name, description, team persona, capability scope, model and skills, three team members, and Add member action](docs/assets/readme/screenshots/05-team-editor.png) | ![In-canvas Agent sidebar: team "短片组" processing, with Storyboard Planner, Art Director, and Edit Director all active](docs/assets/readme/screenshots/06-agent-team-demo.png) | ![Team-synthesized Confirm generation proposal card with model, 5 seconds, 16:9, 720p, English prompt, and confirmation button](docs/assets/readme/screenshots/06b-generation-proposal.png) |

> Note: the proposal card screenshot comes from an actual run in which the Edit Director was marked incomplete and the team status was "partially completed"; the screenshot preserves that state as-is.

### ModelScope Free API-Inference and Magicube

openDesign ships a built-in ModelScope channel (`plugin-packages/opendesign-plugin-modelscope`, registered in the backend's built-in plugin list). In the app, go to **Model Settings → Model Services (Channels) → ModelScope** to use ModelScope's free API-Inference capabilities.

**Four capability classes and sample built-in presets:**

| Capability | Built-in preset models | Notes |
| --- | --- | --- |
| Text + vision multimodal | `Qwen/Qwen3.5-35B-A3B` | OpenAI-compatible chat; reference images are passed as `image_url` content arrays for image understanding and prompt reverse-engineering |
| Async image generation / editing | `MiniMax/MiniMax-H3-Image`, `Qwen/Qwen-Image-2.1-Turbo`, `openmoss/MOSS-Image-SFT` | Async tasks; reference image limits depend on the preset (e.g. H3-Image supports 1 image, Qwen-Image-2.1-Turbo supports 2, MOSS-Image-SFT is text-to-image only) |
| Async video generation | `MiniMax/MiniMax-H3` | Text-to-video and single-image-to-video; durations 3 / 5 / 10 s, multiple aspect ratios, and 480p / 720p / 1080p tiers |
| Async music generation | `ACE-Step/acestep-v15-xl-sft`, `MiniMax/MiniMax-Music3` | Async tasks using `prompt` + `lyrics` + `duration` |

> Model IDs change as ModelScope adds or removes models; always check the API-Inference example on the model page.

**Prerequisites and setup:**

1. Register and sign in to a ModelScope account, **bind an Alibaba Cloud account, and complete real-name verification** (free inference is powered by Alibaba Cloud).
2. Obtain an Access Token (`ms-...`) from the [Access Token page](https://modelscope.cn/my/myaccesstoken).
3. In **Model Settings → Model Services (Channels)**, choose **ModelScope**, enter the API key, keep the default Base URL `https://api-inference.modelscope.cn/v1`, select the preset models to enable, and save.
4. Credentials are stored locally in `<dataDir>/local-model-config.json` (AES-256-GCM encrypted, file mode `0600`, masked as placeholders when read back) and are never echoed in plaintext.
5. Fetching models from the channel returns chat models only; AIGC image / video / music models must be **added manually by model-page ID with the correct protocol** (`modelscope-image` / `modelscope-video` / `modelscope-audio`).

**Free quota and usage boundaries:**

- ModelScope API-Inference is free for registered users and positioned as a **non-commercial, non-profit** service with **no SLA** and dynamic rate limiting based on platform load; single concurrency is recommended. Use [API-Provider](https://www.modelscope.cn/docs/model-service/API-Inference/api-provider) for high concurrency or larger quotas.
- **Magicube (魔粒)** credits can be exchanged for inference quota; official rules deduct per call by model tier: 0.5 credits for lightweight models, 1 for mainstream models, and 2 for flagship models. Refer to ModelScope's official pages for current rules.
- Upstream errors carry readable reasons (such as insufficient balance or a full queue) and are surfaced in task failure diagnostics and retry entry points.

**Official docs and project notes:**

- [API-Inference introduction](https://www.modelscope.cn/docs/model-service/API-Inference/intro) · [API-Inference limits](https://www.modelscope.cn/docs/model-service/API-Inference/limits)
- [AIGC model gallery](https://www.modelscope.cn/aigc/models) · [Token management](https://www.modelscope.cn/docs/accounts/token)
- [Account registration](https://www.modelscope.cn/docs/accounts/registration) · [Bind Alibaba Cloud account](https://www.modelscope.cn/docs/accounts/aliyun-binding-and-authorization)
- [Magicube overview](https://www.modelscope.cn/docs/magicube/intro) · [Feedback](https://www.modelscope.cn/docs/community/contact-us)
- Project guide and verified notes: [docs/modelscope-api-inference.md](docs/modelscope-api-inference.md)

### Infinite Canvas and Local-First Storage

Canvases, projects, assets, tasks, and model configuration live in the local workspace by default; credentials stay local and are never written into canvases, assets, or task records.

- **Freeform infinite canvas**: Zoom, pan, node connections, undo / redo, and reusable workflows; revision CAS conflict checks, snapshots and version history, node media projection, and reference asset review.
- **22 built-in node types**: Image, Text, Drawing, Storyboard Script (with storyboard table), Skill, Generation Config, Video, Audio, Backdrop/Frame, Reusable Workflow, Workflow Progress, Markdown, SVG, HTML, Panorama, Compare, Chart, Color Grade, Media Conversion, AI Upscale, Batch Creation Table, and 3D Director Stage; plugins can register new namespaced node types through the node registry.
- **Local-first data boundary**:

| Data | Location and mechanism |
| --- | --- |
| Main database | `<dataDir>/open_ai_canvas.db` (single-file SQLite, WAL mode, `busy_timeout=5000`) |
| Media and outputs | Materialized under `<dataDir>/` by `resource_store` / `resource_derive` |
| Model configuration and keys | `<dataDir>/local-model-config.json` (encrypted envelope on disk) and `<dataDir>/.settings-key` (`0600`, AES-256-GCM); keys stay local and never enter canvases, assets, or task records |
| Assistant long-term memory | `<dataDir>/agent-memory/<userId>/<agentId>/Memory/` (Markdown + `MEMORY.md` index, isolated by user and assistant) |
| Assistant workspace sandbox | `<dataDir>/assistant-workspace/<userId>/`, with up to 8 additional workspace roots; all paths are constrained via `realpath` with sensitive-file filtering |

- **Default data directories**: macOS `~/Library/Application Support/openDesign`, Windows `%APPDATA%\openDesign`, Linux `${XDG_CONFIG_HOME:-~/.config}/openDesign`.
- **Shared by web and desktop**: The web development backend and Electron desktop app use the same local data directory by default, sharing `open_ai_canvas.db` and encrypted model configuration. A workspace instance lock prevents two processes from opening the same directory; to run both simultaneously, give one side a separate directory with `--data-dir <dir>` (desktop) or `CANVAS_BACKEND_DATA_DIR=<dir>` (web backend).
- **Works offline**: Canvas editing, browsing local assets, and configuring local channels work offline; network access is needed only for generation, marketplaces, and similar actions. The desktop app does not bundle preconfigured models or keys; channels are configured by the user.

### Skills, Plugins, Workflows, and Production

- **Skill system (SKILL.md)**: Import and archive skills, record versions, switch and roll back versions, create private editable copies, pin skills to assistants, and import / sync from GitHub repositories; skill invocations run after confirmation. The skill marketplace and submissions depend on an external hub endpoint (see Current Limitations).
- **Plugins and multi-provider channels**: 73 declarative protocol plugins with `manifest.json` and 4 code plugins (`opendesign-plugin-ll2`, `opendesign-plugin-market`, `opendesign-plugin-modelscope`, `opendesign-plugin-slot-test`); plugin SDK and slot system; custom channels, Base URLs, locally encrypted keys, connectivity tests, custom proxies and outbound allowlists, and model capability admission.

![Plugins page: app plugin list, status, and install entry](docs/assets/readme/screenshots/09-plugins.png)

- **Script to final cut**: Project library and templates, characters and shots, project assets and candidates, chapter application and project workflows, style profiles, prompt templates; timeline render plans, timeline tasks, and browser-side FFmpeg (wasm) export; video smart erase, video upscaling (configured by channel + model), and the `tools/depth-capture/` tool source.
- **Durable task runtime**: Persistent tasks with leases and renewal, lease reclaim after crashes, cancellation state machine, idempotent submission, result materialization back into nodes, failure classification with readable Chinese reasons, and backend pricing / quota gates with cost estimation (the UI does not display billing copy). Failure cards in the real UI keep the reason plus retry / view-details actions.
- **Engineering and security**: AgentScope anti-corruption layer enforced by import-linter; secret scanning, public-doc audit, public-export audit, structure-budget, and brand audit scripts; diagnostics collection and redacted diagnostic-bundle export; Electron desktop packaging and auto-update framework; plugin SDK, local HTTP API, and read-only client write gate.

### Quick Start

**Requirements:**

- **Bun** 1.3.9 (`web/package.json` specifies `bun@1.3.9`; Docker images use `oven/bun:1.3.13`)
- **Node.js 20+** (for `scripts/*.mjs` helper scripts and some tests)
- **Python 3.12+** (backend and `tools/depth-capture`; `backend-py/.python-version` is `3.12`)
- **uv** (Python dependency sync and execution)
- **Docker** (optional, for running backend and web via Compose)
- Desktop packaging needs native platform build tools. Desktop installers do not bundle ffmpeg / ffprobe; install ffmpeg on `PATH` or set `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` when video frame extraction or transcoding is needed.

**Desktop (build an installer for the current platform):**

```bash
# macOS / Linux; on Windows use package-desktop.ps1 or package-desktop.bat and build on the target OS
./package-desktop.sh --installer   # build current-platform installer; --dir builds an unpacked app only
```

See [docs/desktop-and-windows.md](docs/desktop-and-windows.md) for detailed desktop steps, native / cross Windows builds, and loopback-channel troubleshooting. Electron desktop build scripts cover macOS / Windows / Linux, and the Python sidecar must be packaged natively on the target OS.

**Web development (macOS / Linux):**

```bash
./start-web.sh                     # on Windows use start-web.ps1 or start-web.bat
```

The script installs dependencies, starts the Python backend (default `127.0.0.1:8080`) and Vite frontend (default `http://localhost:3000`), and injects local development variables `OPENDESIGN_UI_BOOTSTRAP`, `OPENDESIGN_ALLOWED_ORIGINS`, and `VITE_OWNER_TOKEN`.

**Docker Compose:**

```bash
# Local image mode
docker compose -f docker-compose.local.yml up --build

# Dev hot-reload mode (create local bind-mount directories first)
mkdir -p .local/project-workbench-debug .local/cache/uv .local/cache/backend-venv
docker compose -f docker-compose.dev.yml up
```

Open `http://localhost:3000`. The server profile has no launch token, so never expose the backend publicly; the dev Compose file binds the backend port to `127.0.0.1`.

### Environment Variables

The table lists variable names and purposes only, never values. Put local configuration in the ignored `.env` or your shell environment; do not commit it.

| Variable | Purpose |
| --- | --- |
| `CANVAS_PROFILE` | Backend runtime profile (e.g. local or `server` mode) |
| `CANVAS_BACKEND_ADDR` | Backend listen address (usually injected by Compose in containers) |
| `CANVAS_BACKEND_DATA_DIR` | Backend local data directory |
| `CANVAS_WORKER_CONCURRENCY` | Background task worker concurrency |
| `CANVAS_ALLOW_PRIVATE_UPSTREAMS` | Allow upstreams on private networks (enable cautiously for local debugging) |
| `CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS` | Allowlist for private upstream hosts |
| `CANVAS_BUILD_VERSION` | Override build / runtime version; otherwise reads root `VERSION` |
| `VITE_API_PROXY_TARGET` | Vite dev-server `/api` proxy target |
| `VITE_CANVAS_BACKEND_URL` | Explicit backend URL for the frontend |
| `OPENDESIGN_FULL_MEDIA_RESOURCES` | Whether to build / package full media resources (`0` builds the slim variant) |
| `OPENDESIGN_DIST_PLATFORM` | Target platform for third-party notices and sidecar generation; set to `windows-amd64` for cross-built Windows sidecars |
| `OPENDESIGN_GATE_MODE` | Secret-scan gate mode; release audits use `strict` |
| `MODELSCOPE_ACCESS_TOKEN` | ModelScope token that local probe scripts may use; never commit, rotate if distributed |
| `OPENDESIGN_OWNER_TOKEN` / `VITE_OWNER_TOKEN` | Local admin API auth token; never commit. In web development, `VITE_OWNER_TOKEN` must equal `agent_owner_token` in the backend data directory |
| `OPENDESIGN_UI_BOOTSTRAP` | Set to `1` to allow local same-origin pages to issue built-in assistant UI sessions (local web development only) |
| `OPENDESIGN_ALLOWED_ORIGINS` | Comma-separated additional same-origin origins; allows the Vite dev URL in local web development |
| `VITE_DESKTOP_LAUNCH_TOKEN` | Local launch token used by the desktop shell when starting web; never commit |
| `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` | Path to the ffmpeg executable for video frame extraction / transcoding |

> Never commit anything from `.env`, `.local/`, `data/`, or `artifacts/`. The repository `.gitignore` and public-export scripts exclude these paths.

### Plugin and Agent Development Entry Points

- Plugin SDK and types: `packages/plugin-sdk/README.md`, `packages/plugin-sdk/index.d.ts`
- Declarative protocol plugins: `plugin-packages/*/manifest.json`, `plugin-packages/generate-catalog.mjs`, `plugin-packages/build-packages.sh`
- Built-in code plugin examples: `plugin-packages/opendesign-plugin-ll2/`, `opendesign-plugin-market/`, `opendesign-plugin-modelscope/`, `opendesign-plugin-slot-test/`
- Plugin development docs: [docs/content/docs/plugins/plugin-development.mdx](docs/content/docs/plugins/plugin-development.mdx)
- Host plugin installation and validation: `backend-py/src/opendesign_backend/domains/plugins/`
- Agent runtime and single adapter: `backend-py/src/opendesign_backend/domains/assistant_engine/` (AgentScope may appear only in `agentscope_adapter.py`)
- Architecture and feature sources of truth: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/FEATURES.md](docs/FEATURES.md), [docs/features/M-05-builtin-assistant.md](docs/features/M-05-builtin-assistant.md)

Before submitting a plugin, verify the manifest's `license`, author, and third-party origin notices. Never put real API keys in source code or fixtures.

### Tests, Audits, and Versioning

```bash
# Secret scan (strict mode; non-git workspaces skip private/generated directories)
OPENDESIGN_GATE_MODE=strict node scripts/audit-secrets.mjs

# Public docs audit
sh scripts/audit-public-docs.sh .

# Public export and exported-tree audit
sh scripts/public-release-export.sh "$PWD" /tmp/opendesign-public-export
sh scripts/public-release-audit.sh /tmp/opendesign-public-export

# Structure budget
node scripts/structure-budget.mjs

# Frontend
cd web && bun run typecheck && bun run lint && bun run test

# Backend
cd backend-py && PYTHONPATH=src uv run lint-imports && uv run pytest tests/ -q

# Desktop
cd desktop && bun run typecheck && bun test test/

# Script unit tests
node --test scripts/audit-secrets.test.mjs scripts/audit-brand.test.mjs scripts/configure-ubuntu-apt.test.mjs
```

Some browser tests depend on Playwright / Chromium and local system dependencies; if a browser or system dependency is missing, install what the failure requires rather than skipping or faking results.

- Root `VERSION` is the release version source (`vMAJOR.MINOR.PATCH`), currently `v1.0.0`.
- `desktop/package.json` and desktop installer versions follow `VERSION` (without the `v` prefix); `web/package.json` and `backend-py/pyproject.toml` are synced with `VERSION` at release.
- `packages/plugin-sdk`, `plugins/*`, and `plugin-packages/*` are independently versioned distribution units.

### Current Limitations

- **Skill marketplace / community endpoints**: Without `OPENDESIGN_SKILLHUB_URL`, skill-market, submission, and device-code routes return 503 (`market_not_configured`); local skill import / management, GitHub import, and version rollback remain available. External discovery endpoints such as the featured plugin repository also await authoritative configuration.
- **Bundled CLI**: The installer does not include an `opendesign` CLI; one-click external-agent onboarding returns `cli_unavailable`. The local HTTP API, client registration, and read-only client write gate are available.
- **Official hosted compute**: The official hosted compute channel is not enabled, and official hosted media services have been retired. Generation relies on user-configured channels (the built-in ModelScope preset works by entering your own token; the desktop app bundles no preconfigured models or keys).
- **Installer signing and notarization**: The first macOS package is not formally signed or notarized (`identity: null`, `hardenedRuntime: false`), and Windows installers are unsigned by default. Configure platform signing certificates and notarization before formal distribution.
- **Specialized media processing**: Processing capabilities such as video upscaling / smart erase depend on user-configured channel + model pairs; depth-capture component downloads and some specialized runtimes depend on external components or authoritative download sources and are not all turnkey out of the box.
- **ModelScope AIGC model discovery**: `/v1/models` returns chat models only; add AIGC models manually by model-page ID with the correct protocol. Model availability and credit rules are controlled by ModelScope.

### Community

- **QQ group: 663050824**
- GitHub repository: [Everytimeyumi/open-design](https://github.com/Everytimeyumi/open-design)
- Issues and pull requests are welcome. Report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a public issue.

### License and Acknowledgements

- **openDesign**: Apache License 2.0, Copyright 2026 EveryTime玉米. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
- **Open AI Canvas** ([ddcat-ai/open-ai-canvas](https://github.com/ddcat-ai/open-ai-canvas), MIT License, Copyright (c) 2026 ddcat and Open AI Canvas contributors): 66 of this project's `plugin-packages/*` declarative protocol plugins are derived from it, and the upstream MIT notice is retained in those packages; `plugins/opendesign-skills` also retains MIT attribution.
- **AgentScope** ([agentscope-ai/agentscope](https://github.com/agentscope-ai/agentscope), Apache-2.0, SysML team of Alibaba Tongyi Lab; [official documentation](https://docs.agentscope.io/)): used through the `agentscope==2.0.13` runtime dependency and adapted only by `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py`.
- Notices for other third-party components, fonts, models, and assets are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Contributing, Security, and Governance

- Contributing guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security reporting: [SECURITY.md](SECURITY.md)
- Project governance: [GOVERNANCE.md](GOVERNANCE.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)