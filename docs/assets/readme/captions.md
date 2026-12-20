# openDesign README 截图与图注

所有截图均来自真实运行的 openDesign 桌面端（深色主题，窗口内容区 1440×1260，2× DPR，输出 2880×2520），未对界面或生成结果做拼接、PS 或替换。截图中的 API Key、Token、账号信息与模型配置页面均未出现。

## 截图清单

| 文件 | 说明 |
| --- | --- |
| `screenshots/01-home-overview.png` | 首页 / 工作台总览 |
| `screenshots/02-canvas-overview.png` | 无限画布总览 |
| `screenshots/03-agents-list.png` | 创作助手列表（内置、自定义、团队） |
| `screenshots/04-agent-editor.png` | 自定义 Agent 编辑抽屉 |
| `screenshots/05-team-editor.png` | 多 Agent 团队编辑抽屉 |
| `screenshots/06-agent-team-demo.png` | 画布内团队 Agent 侧栏与成员委派进行中 |
| `screenshots/06b-generation-proposal.png` | 团队汇总后的生成提案确认卡（真实状态） |
| `screenshots/07-cat-video-failed.png` | 猫咪视频真实生成失败现场（ModelScope 429 队列已满） |
| `screenshots/09-plugins.png` | 插件页 |

## 图注（中文 / English）

### 01-home-overview.png
**中文：** 首页工作台：新建画布入口、自由画布 / 视频生成 / 图片生成 / 音频生成 / 3D 导演台 / openDesign Agent / 项目库快捷入口，以及最近项目列表。截图中的项目封面来自工作区中此前已真实生成并保存的图片与视频素材。
**English:** Home workspace with quick actions for freeform canvas, video, image, audio, 3D director, openDesign Agent, and project library, plus recent projects. Project covers use assets that were genuinely generated and saved in the workspace earlier.

### 02-canvas-overview.png
**中文：** 无限画布：创作简报、美术设定、分镜脚本（3 个镜头）、参考首帧图片与成片视频节点通过连线组织在同一画布上，底部提供缩放、适配、素材与生成工具条。注意：此画布展示的是工作区中此前真实生成的猫咪图片与 8 秒视频素材，用于呈现多节点与连线布局，并非本次新生成的结果。
**English:** Infinite canvas organizing a creative brief, art direction, a 3-shot storyboard script, a reference first-frame image, and a finished video node with connecting edges, plus zoom/fit/asset tools at the bottom. Note: this canvas shows cat image/video assets genuinely generated earlier in the workspace to demonstrate the multi-node layout; they are not results from the latest generation run.

### 03-agents-list.png
**中文：** 创作助手列表：内置助手（导演、视觉分析、分镜策划、提示词工程）、自定义助手（分镜策划师、美术指导、剪辑导演）与团队卡片「短片组」，右上角提供「组建团队」和「新建助手」入口，并支持全部 / 我的助手 / 团队筛选与搜索。
**English:** Assistants list with built-in agents (Director, Visual Analysis, Storyboard Planner, Prompt Engineer), custom agents (Storyboard Planner, Art Director, Edit Director), and the "短片组" team card. Top-right actions provide "Build team" and "New assistant", with All / My assistants / Teams filters and search.

### 04-agent-editor.png
**中文：** 自定义 Agent 抽屉：名称、描述、人设、能力范围（只读 / 可编辑画布 / 导演，当前为可编辑画布）、高级限定可用操作工具、模型与技能配置。示例为自定义助手「分镜策划师」。
**English:** Custom agent editor drawer showing name, description, persona, capability scope (read-only / canvas editor / director; currently canvas editor), advanced allowed-tool restrictions, and model/skill settings, using the custom "Storyboard Planner" agent as an example.

### 05-team-editor.png
**中文：** 多 Agent 团队抽屉：团队名称「短片组」、描述、团队人设、能力范围、模型与技能，以及已添加的 3 位团队成员（分镜策划师、美术指导、剪辑导演）和「添加成员」入口。
**English:** Multi-agent team drawer for "短片组" showing team name, description, team persona, capability scope, model/skill settings, the three added members (Storyboard Planner, Art Director, Edit Director), and an "Add member" action.

### 06-agent-team-demo.png
**中文：** 在画布内打开 Agent 侧栏，选择团队「短片组」并发送猫咪短片创作需求后，团队领导发起 3 次委派，分镜策划师、美术指导、剪辑导演同时处于处理中状态。
**English:** In-canvas Agent sidebar after sending the cat short-film request to the "短片组" team: the team lead has created three delegations and the Storyboard Planner, Art Director, and Edit Director are all processing in parallel.

### 06b-generation-proposal.png
**中文：** 团队汇总后生成的「确认生成」提案卡：目标为「镜头 01 · 窗台上的小橘猫」，模型 MiniMax/MiniMax-H3，5 秒、16:9、720p、无声音、无水印，并附带英文提示词与参考素材；只有点击「确认生成」后才会真正提交任务。本轮真实对话中「剪辑导演」显示未完成，团队状态为「部分完成」，截图如实保留该状态。
**English:** The real "Confirm generation" proposal card produced after team synthesis: target "Shot 01 · Kitten on the windowsill", model MiniMax/MiniMax-H3, 5 s, 16:9, 720p, no audio, no watermark, with the English prompt and reference asset. Generation is submitted only after clicking "Confirm generation". In this actual run the Edit Director was marked incomplete and the team status was "partially completed"; the screenshot preserves that state as-is.

### 07-cat-video-failed.png
**中文：** 点击「确认生成」后的真实失败现场：视频节点及侧栏均显示未产生生成并已自动退回，上游返回「视频提交接口返回 429：video_generation queue is full」，界面提供「重新生成」和「查看详情」入口。任务记录累计尝试 6 次（含自动重试），均被同一 429 队列已满错误拒绝，因此本次无法如实提供「生成中」和「生成完成」截图。
**English:** Real failure state after clicking "Confirm generation": both the video node and sidebar show that no output was produced and the flow rolled back, with the upstream error "video submission API returned 429: video_generation queue is full" and actions to retry or view details. The task record shows six total attempts (including automatic retries), all rejected by the same 429 queue-full error, so truthful "generating" and "completed" screenshots could not be captured from this run.

### 09-plugins.png
**中文：** 插件页：展示已安装的应用插件「剪辑工作台」及其状态；右上角提供安装入口与筛选。
**English:** Plugins page showing the installed "Editing Workbench" app plugin and its status, with install and filter controls at the top right.

## README 截图使用

根目录 `README.md` 的中英文版本均引用了 `01`、`02`、`03`、`04`、`05`、`06`、`06b`、`09` 八张截图；`07-cat-video-failed.png` 作为真实失败现场保留在本目录，用于说明 ModelScope 429 队列已满时的界面表现，未用于冒充成功结果。

## 生成记录说明

- 猫咪短片通过画布内 Agent 侧栏的团队「短片组」真实发起，指定模型为已配置的 ModelScope `MiniMax/MiniMax-H3`，参数为 5 秒、16:9、720p。
- 生成提交在 ModelScope 侧返回 `429：video_generation queue is full`（`error_code=throttled`），累计 6 次尝试均失败；因此未产出 `07-cat-video-generating.png` 与 `08-cat-video-result.png`，也未用任何已有视频或外部素材冒充本次生成结果。
- 本次「可爱猫咪短片」画布、团队与自定义助手、对话、生成提案及失败任务记录已保留在工作区隔离数据副本中（尚未写入桌面端默认数据目录）；合并到默认数据目录后，可在队列恢复时打开 App 直接查看并点击「重新生成」自行生成与截图。