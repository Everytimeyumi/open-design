# openDesign · 你的开源 AI 设计工作室

**简体中文** · [English](README.md)

**组建自己的 AI 设计团队。** 在同一张无限画布上，从一句设计简报出发，和 AI 助手一起比较方向、修改文案、整理素材。下一个项目可以直接复用你的团队和工作流。

[快速开始](#start) · [品牌案例](#luma) · [自定义助手](#agents) · [组建团队](#teams) · [接入模型](#models) · [安装部署](#setup)

[![Apache 2.0](https://img.shields.io/badge/license-Apache_2.0-3264aa)](LICENSE) [![AgentScope](https://img.shields.io/badge/agents-AgentScope-6941c6)](#agents) [![ModelScope](https://img.shields.io/badge/models-ModelScope-087e8b)](#models)

| 16 位设计助手 | 7 支内置团队 | 本地优先的无限画布 |
| --- | --- | --- |
| 基于 AgentScope 定义角色、工具、技能和模型 | 自选成员，委派任务，汇总方案 | 连接简报、参考素材与草稿，保留版本 |

通过 **ModelScope（魔搭社区）** 等渠道调用文本、视觉、图像、视频和音乐模型。项目与素材默认保存在本机。云端模型会收到请求所需的内容，调用可能计费。

<a id="start"></a>

## 快速开始

1. 在仓库根目录准备好 Bun 1.3.9、Node.js 20+、Python 3.12+ 和 uv，运行 `./start-web.sh`（Windows 用 `start-web.bat`）。[桌面端和 Docker 安装](#setup)。
2. 打开 [本地工作台](http://localhost:3000)，在「模型配置 → 模型服务（渠道）」添加自己的模型凭据并启用对话模型。
3. 新建画布，打开助手，选择「品牌设计团队」，试试下面的简报。

<a id="luma"></a>

## LUMA 咖啡品牌设计示例

> 为社区咖啡店 LUMA 提出两套视觉方向。顾客主要是附近上班族，风格要简洁、温暖。请先比较两套方案在纸杯和门店海报上的辨识度，按推荐方向细化并准备生成一张海报。

下图是示例流程。下方截图来自真实的助手与团队配置界面，未展示 LUMA 实际生成结果。

```mermaid
flowchart TD
    A["品牌简报"]
    B["策略与文案"]
    C["品牌视觉方案"]
    D["采用推荐方向"]
    E["画布整理与迭代"]
    F["确认生成并评审"]
    A --> B --> C --> D --> E --> F
    F -->|修订| E
```

例如，选定暖白与深棕配色后，可以请团队检查小尺寸杯身上的字标是否清晰，在画布上对照两版草稿。需要效果图时，再选择兼容的 ModelScope 图像模型。助手先准备草稿，在右侧汇总模型和数量。展开查看提示词和参数，点一次「确认生成」提交本轮任务。取消会保留草稿，不会生成。

| 自定义助手 | 自定义团队 |
| --- | --- |
| ![自定义 Agent 编辑抽屉：名称、描述、人设、能力范围、限定可用工具、模型与技能](docs/assets/readme/screenshots/04-agent-editor.png) | ![团队编辑抽屉：名称、描述、团队人设、能力范围、模型与技能、3 位团队成员与添加成员入口](docs/assets/readme/screenshots/05-team-editor.png) |

<a id="agents"></a>

## 用 AgentScope 自定义 AI 助手

新建对话默认使用 **openDesign**。在画布助手标题处切换 16 位设计助手或 7 支内置团队。打开「创作助手 → 设计模板」可以改显示名、补充要求、模型和工具，设置请求和工具限额，调整成员顺序或恢复默认。可复制模板，也可从空白创建团队。清空工具后仅可咨询。停用成员会使相关团队暂时不可用。

| 配置项 | 说明 |
| --- | --- |
| 名称与描述 | 名称在同用户内唯一；描述概述职责 |
| 人设（Persona） | 用自然语言描述职责、语气与工作方式，只影响助手的职责与语气，不改变画布数据 |
| 能力范围 | 只读 / 可编辑画布；导演权限由内置导演独占，自定义助手最高为「可编辑画布」 |
| 可用工具 | 按能力上限过滤 AgentScope 内置工具：Read、Glob、Grep、FileWrite、FileEdit、Bash、PowerShell、AskUser；`Bash` / `PowerShell` 执行需确认，写入类工具走审批；Plan Mode 下只暴露只读工具与 AskUser |
| 技能与模型 | 可使用全部技能或指定技能，并选择跟随默认或指定已启用的模型 |
| 助手管理 | 支持新建、编辑、复制、停用、删除；预置助手不可删除、不可获得导演权限或编成团队，可复制为自定义助手后继续调整 |

<details>
<summary>操作示例、团队推进与恢复</summary>

- **单人试用**　选中文本节点，输入“把标题的周五改成周六”，核对画布上的改动，需要时点「撤销这一轮」。可用操作由角色和本轮权限决定，包括创建文本或图片草稿、连接已选节点、移动选区、配置媒体草稿、绑定已引用素材和准备生成提案。图片草稿尚无生成结果。素材引用不能证明模型看过图片或视频。
- **单图观察**　默认关闭。管理员可将后端环境变量 `OPENDESIGN_DESIGN_VISION_MODEL` 设为已核实支持图片的模型键。具备看图权限的设计助手在非计划模式下，收到 `/看图 描述构图` 和一份本地 PNG 分析附件（最多 2 MiB）时，会向匹配的模型发送图片和问题，可能额外计费。清空变量并重启后端可关闭。
- **团队协作**　发送简报后，设计团队默认连续调用模型，可能产生费用。开始前可展开「查看工作计划」预选交付范围，或取消勾选「按推荐方向自动推进」改为逐步协作。中间阶段不重发附件或技能，交付后负责人可按简报处理最初选中的节点。点「停止后续推进」会让当前阶段结束后停下。预算用尽、评审阻塞、错误或断线时停止，重连不会自动继续。暂停后可补充要求，恢复后手动继续。输入 @ 可搜索成员或素材，咨询不推进阶段，安排任务才会指派。手动开启连续推进时，均衡模式在评审和汇总前停下，自主模式可继续这两步。
- **团队试用**　选择品牌设计团队，发送品牌、受众、载体与约束。点击头像查看成员和交接，点击顶部进度查看阶段详情。在「成果」按阶段筛选并返回原消息，在「工作记录」查看用量。默认采用首选方向和推荐选项。缺少必选推荐时，按底部待办补充。交付范围默认全部，勾选后可预览前置任务，取消所有勾选时需重新选择或点击「恢复全部交付」。团队自动保留前置步骤和评审。界面团队沿用推荐的代表页面。自动选择仅用于本次任务。逐步模式可自行选择方向和页面，开启长期记忆并勾选保存才会把方向用于后续项目对话。评审发现阻塞问题时，按问题单退回作者修订。同一成果连续两次出现相同阻塞问题时，请人工核对后新建对话。取消团队任务会停止后续阶段，使未执行提案失效，保留已有操作。返工前先核对受影响的版本。历史稿保留，返工不回滚用户已编辑的画布。运行中修改团队配置后请新建对话。每次继续都可能调用配置的模型并产生费用。
- **分镜**　选择影视或分镜角色，用 `/分镜 ` 加需求明确开启本轮脚本工具，例如“/分镜 新建三行脚本”。修改已有脚本时先选中节点。改动首帧或视频提示词可能同步关联草稿，需要同时选中关联节点。
- **配置试跑**　在设计模板中按类型、领域、工具或可用性筛选。展开“本地试跑”，核对各模式的可用工具、阶段依赖、确认点与请求限额。试跑不保存设置，不发送简报。保存两次后，展开“比较个人修订”，输入旧修订号，可对照当时的个人设置和当前已保存的设置。比较不会套用旧权限或丢弃草稿。
- **继续和恢复**　用阶段按钮推进时，默认不附带输入区资料。需要时勾选本次共享的节点、附件和技能，不会发送未提交的文字。展开阶段记录可核对用量、版本和授权引用。重选方向后，已移出范围的阶段仍可查看历史用量。若显示中断，先查画布与历史，再结算用量。结算不会重发操作。相同原稿在同一助手会话中重试会复用节点，需要副本时请明确要求使用新批次。
- **设计方法**　24 项本地方法在技能页按需添加，在对话中选择版本。若无法校验版本或正文，请核对安装状态并重新选择。团队阶段内容保存在本机，参与模型会收到相关资料。不要在简报中加入凭据。

</details>

<details>
<summary>内置角色、审批、记忆与工作区</summary>

openDesign 的 Agent 运行时基于 **AgentScope**（Apache-2.0，SysML team of Alibaba Tongyi Lab）：[项目仓库](https://github.com/agentscope-ai/agentscope) · [官方文档](https://docs.agentscope.io/)。后端通过 `agentscope==2.0.13` 接入，并且只允许由 `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py` 单点适配。

- **内置与预置助手**：内置「导演」负责统筹画布创作，可读取、编辑并准备生成方案；其身份、工具边界与启用状态由代码锁定，只能调整名称、描述、人设、技能与模型。另内置「视觉分析」「分镜策划」「提示词工程」三位预置助手。

- **创作与安全机制**：生成方案先冻结为待确认提案，用户确认后才提交执行；设计草稿默认直接写入。单独开启逐项询问时仍会显示写入确认卡。命令执行与技能脚本保留原审批；支持 Plan Mode、AskUser 问询停泊与回答 / 取消续跑、上下文自动与手动压缩、轮次预算、会话持久化与中断续跑。
- **长期记忆与工作区沙箱**：长期记忆以本地 Markdown 文件保存在 `<dataDir>/agent-memory/<userId>/<agentId>/Memory/`（按用户与助手隔离，可查看与清除本助手记忆）；文件 / 命令工具默认限制在 `<dataDir>/assistant-workspace/<userId>/` 及用户额外配置的工作区根目录内，经 `realpath` 约束并过滤敏感文件。

| 创作助手列表（含新建助手 / 组建团队入口） | 自定义 Agent 编辑抽屉（人设、能力范围、工具、模型与技能） |
| --- | --- |
| ![创作助手列表：内置助手、自定义助手、团队卡片，以及新建助手和组建团队入口](docs/assets/readme/screenshots/03-agents-list.png) | ![自定义 Agent 编辑抽屉：名称、描述、人设、能力范围、限定可用工具、模型与技能](docs/assets/readme/screenshots/04-agent-editor.png) |

</details>

<a id="teams"></a>

## 组建自己的多 Agent 设计团队

| 内置设计团队 | 可以交给团队的任务 |
| --- | --- |
| 品牌设计 | 比较品牌定位、配色与包装方向 |
| 平面设计 | 制定海报版式和信息层级 |
| UI/UX 设计 | 梳理用户流程与界面规范 |
| 电商设计 | 规划商品主图与详情页 |
| 插画与 IP | 统一角色设定和不同视图 |
| 产品设计 | 探索外观、材料与使用场景 |
| 影视创作 | 将剧本拆成分镜和镜头计划 |

在「创作助手」中选择「组建团队」，为团队设定职责，再添加已启用的助手。例如，让文案助手拟定标题，让评审助手检查标题是否符合品牌语气。

- **组建团队**：可创建团队并添加最多 **8 名成员**；只允许选择已启用、非导演、非团队、非自己的助手。团队领导由可编辑权限上限约束，团队成员按各自的 `toolMode` / `toolIds` 拥有独立权限与工具；团队深度固定为 1，成员不能再带团队或获得导演权限。
- **委派与汇总**：团队使用 AgentScope `TeamPipeline`，由领导委派任务、汇总成员结论；委派卡展示成员状态与任务摘要，成员工具日志不外泄到主对话。
- **对话切换与上下文**：画布 Agent 侧栏可按回合切换助手身份（流式回复期间禁用切换，切换只影响下一条消息）；上下文按「会话 + 助手」分区存储，历史恢复时重建身份标签与委派卡。
- **审批与确认**：团队领导可修改画布并准备生成提案；提案经用户点击「确认生成」后才提交任务，取消不会产生生成。设计团队的草稿阶段只读，交付后由负责人按简报编辑。其他团队的工具权限不变。

<details>
<summary>短片团队与生成审批示例</summary>

| 团队编辑抽屉（团队人设与成员） | 画布 Agent 侧栏（团队发起 3 次委派） | 生成提案确认卡（真实运行状态） |
| --- | --- | --- |
| ![团队编辑抽屉：名称、描述、团队人设、能力范围、模型与技能、3 位团队成员与添加成员入口](docs/assets/readme/screenshots/05-team-editor.png) | ![画布内 Agent 侧栏：团队「短片组」正在处理，分镜策划师、美术指导、剪辑导演同时处理中](docs/assets/readme/screenshots/06-agent-team-demo.png) | ![团队汇总后的「确认生成」提案卡：模型、5 秒、16:9、720p、英文提示词与确认按钮](docs/assets/readme/screenshots/06b-generation-proposal.png) |

> 说明：提案卡截图来自一次真实运行，该轮中「剪辑导演」显示未完成、团队状态为「部分完成」，截图如实保留了这一状态。

</details>

<a id="models"></a>

## 接入 ModelScope 魔搭社区模型

内置 ModelScope 渠道可使用你自己的 Access Token 调用 API-Inference。下表列出插件预设，实际可用性以平台为准。

| 能力 | 内置预设模型 | 说明 |
| --- | --- | --- |
| 文本 + 视觉多模态 | `Qwen/Qwen3.5-35B-A3B` | OpenAI 兼容对话，参考图以 `image_url` content 数组传入，可用于看图与反推提示词 |
| 异步生图 / 图片编辑 | `MiniMax/MiniMax-H3-Image`、`Qwen/Qwen-Image-2.1-Turbo`、`openmoss/MOSS-Image-SFT` | 异步任务；参考图上限随模型预置（如 H3-Image 支持 1 张，Qwen-Image-2.1-Turbo 支持 2 张，MOSS-Image-SFT 仅支持文生图） |
| 异步视频生成 | `MiniMax/MiniMax-H3` | 支持文生视频与单张图生视频；时长 3 / 5 / 10 秒、多种画幅与 480p / 720p / 1080p 档位 |
| 异步音乐生成 | `ACE-Step/acestep-v15-xl-sft`、`MiniMax/MiniMax-Music3` | 异步任务，使用 `prompt` + `lyrics` + `duration` |

> 模型 ID 会随 ModelScope 上下线变化，请以模型页右侧的 API-Inference 范例为准。

1. 注册并登录 ModelScope 账号，**绑定阿里云账号并完成实名认证**（免费推理 API 由阿里云提供算力支持）。
2. 在 [Access Token 页面](https://modelscope.cn/my/myaccesstoken) 获取访问令牌（`ms-...`）。
3. 在「模型配置 → 模型服务（渠道）」选择 **ModelScope**，填入 API Key；Base URL 保持默认 `https://api-inference.modelscope.cn/v1`，勾选要启用的预设模型并保存。
4. 密钥保存在本机 `<dataDir>/local-model-config.json`（AES-256-GCM 本地加密、文件权限 `0600`，读回时脱敏为占位值），不会明文回显。

自动拉取仅列出对话模型。图像、视频和音乐可选用预设，未列出的兼容模型需按模型 ID 手动添加，分别选择 `modelscope-image`、`modelscope-video` 或 `modelscope-audio`。

<details>
<summary>额度、使用限制与官方文档</summary>

- ModelScope API-Inference 面向注册用户免费提供，定位为**非商业、非盈利**产品，**不提供 SLA**，并发按平台压力动态限流，建议单并发使用；高并发或大额度需求请改用 [API-Provider](https://www.modelscope.cn/docs/model-service/API-Inference/api-provider)。
- 免费额度、魔粒兑换与扣费规则以平台最新说明为准。
- 上游错误会带可读原因（如额度不足或队列已满）并透传到任务失败诊断与重试入口。

- [API 推理介绍](https://www.modelscope.cn/docs/model-service/API-Inference/intro) · [API-Inference 使用限制](https://www.modelscope.cn/docs/model-service/API-Inference/limits)
- [AIGC 模型库](https://www.modelscope.cn/aigc/models) · [Token 管理](https://www.modelscope.cn/docs/accounts/token)
- [账号注册与登录](https://www.modelscope.cn/docs/accounts/registration) · [绑定阿里云账号](https://www.modelscope.cn/docs/accounts/aliyun-binding-and-authorization)
- [魔粒体系说明](https://www.modelscope.cn/docs/magicube/intro) · [问题反馈](https://www.modelscope.cn/docs/community/contact-us)

</details>

## 无限画布与本地存储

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

## 技能、插件、工作流与成片

- **技能系统（SKILL.md）**：导入与归档、版本记录、版本切换与回滚、私人改写副本、助手按需钉选技能、GitHub 仓库导入与同步；技能调用经确认后执行。技能市场与投稿依赖外部 hub 端点（见「当前限制」）。
- **插件与多模型渠道**：仓库包含 73 个 `manifest.json` 声明式协议插件与 4 个代码插件（`opendesign-plugin-ll2`、`opendesign-plugin-market`、`opendesign-plugin-modelscope`、`opendesign-plugin-slot-test`）；内置插件 SDK 与插槽机制，支持自定义渠道、Base URL、密钥本地加密、连通性测试、自定义代理与出网白名单、模型能力准入。

![插件页：应用插件列表、状态与安装入口](docs/assets/readme/screenshots/09-plugins.png)

- **从剧本到成片**：项目库与项目模板、角色与镜头、项目素材与候选、章节应用与项目工作流、风格档案、提示词模板；时间线渲染计划、时间线任务与浏览器端 FFmpeg（wasm）导出；视频智能擦除、视频超分（按渠道 + 模型配置）及 `tools/depth-capture/` 深度采集工具源码。
- **可靠的任务运行时**：任务落库与租约领取 / 续期、崩溃后租约回收、取消状态机、幂等提交、结果物化回填、失败分类与中文原因、后端定价 / 额度校验与费用预估（界面不展示计费文案）。真实界面会在失败卡片中保留原因与重试 / 查看详情入口。
- **工程与安全**：AgentScope 单点防腐层由 import-linter 强制校验；提供机密扫描、公共文档审计、公开导出审计、结构预算、品牌审计脚本；诊断采集与脱敏诊断包导出；Electron 桌面打包与自动更新框架；插件 SDK、本地 HTTP API 与只读客户端写闸门。

<details>
<summary>更多桌面端截图与图注</summary>

以下截图均来自真实运行的 openDesign 桌面端（深色主题，1440×1260 内容区、2× DPR、2880×2520 输出），未对界面或结果做伪造、拼接；完整图注与更多说明见 [captions.md](docs/assets/readme/captions.md)。

| 首页 / 工作台总览 | 自由无限画布 |
| --- | --- |
| ![首页工作台：新建画布入口、快捷创作入口与最近项目](docs/assets/readme/screenshots/01-home-overview.png) | ![无限画布：创作简报、分镜脚本、参考首帧与视频节点及连线](docs/assets/readme/screenshots/02-canvas-overview.png) |

> 画布截图展示工作区中此前真实生成的猫咪图片与视频素材及其节点连线布局；这些素材用于呈现画布组织方式，并非某次新生成任务的实时结果。

</details>

<a id="setup"></a>

## 安装与部署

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

<details>
<summary>环境变量与开发者参考</summary>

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

</details>

## 当前限制

- **技能市场 / 社区端点**：未配置 `OPENDESIGN_SKILLHUB_URL` 时，技能市场、投稿与设备码授权相关 hub 路由返回 503（`market_not_configured`）；本地技能导入 / 管理、GitHub 导入与版本回滚仍可用。插件精选仓库等外部发现端点也仍待权威配置。
- **随包 CLI**：当前安装包不包含 `opendesign` CLI，外部 Agent 的一键接入返回 `cli_unavailable`；本地 HTTP API、客户端注册与只读客户端写闸门可用。
- **官方托管算力**：官方托管算力渠道未启用，官方托管媒体服务已下线；生成能力依赖用户自配渠道（内置 ModelScope 预设可直接填写 Token 使用，桌面端不内置免配置模型或密钥）。
- **安装包签名与公证**：首个 macOS 包未完成正式签名与 Apple 公证（`identity: null`、`hardenedRuntime: false`），Windows 安装包默认未签名；正式分发前需配置平台签名证书与公证流程。
- **专业媒体处理**：视频超分 / 智能擦除等处理类能力依赖自配「渠道 + 模型」；深度采集组件下载与部分专用运行时依赖外部组件或权威下载源，并非全部开箱即用。
- **ModelScope AIGC 模型发现**：`/v1/models` 仅返回对话模型，可使用预设，其他兼容的 AIGC 模型需手动按模型页 ID 添加并选择正确协议；模型上下线与额度规则由 ModelScope 控制。

## 社区与交流

- **QQ 交流群：663050824**
- GitHub 仓库：[Everytimeyumi/open-design](https://github.com/Everytimeyumi/open-design)
- 欢迎提交 Issue 与 Pull Request；安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提交 issue。

## 开源协议与致谢

- **openDesign**：Apache License 2.0，Copyright 2026 EveryTime玉米。见根目录 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。
- **Open AI Canvas**（[ddcat-ai/open-ai-canvas](https://github.com/ddcat-ai/open-ai-canvas)，MIT License，Copyright (c) 2026 ddcat and Open AI Canvas contributors）：本项目 66 个 `plugin-packages/*` 声明式协议插件派生自该项目，相关包内保留上游 MIT 声明；`plugins/opendesign-skills` 也保留 MIT 署名。
- **AgentScope**（[agentscope-ai/agentscope](https://github.com/agentscope-ai/agentscope)，Apache-2.0，SysML team of Alibaba Tongyi Lab；[官方文档](https://docs.agentscope.io/)）：通过 `agentscope==2.0.13` 运行时依赖使用，仅由 `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py` 单点适配。
- 其余第三方组件、字体、模型与素材声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 贡献、安全与治理

- 贡献指引：[CONTRIBUTING.md](CONTRIBUTING.md)
- 安全漏洞报告：[SECURITY.md](SECURITY.md)
- 项目治理：[GOVERNANCE.md](GOVERNANCE.md)
- 行为准则：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
