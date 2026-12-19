# Third-Party Notices / 第三方声明

> 状态：本文件是基于仓库现状整理的**初步清单**。正式公开发布前，请运行完整的 npm / Python 依赖许可证扫描，生成逐包清单后替换或补充本文件。

## Project license

openDesign 自身采用 Apache License 2.0，版权人 EveryTime玉米，见根目录 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。本文件不改变任何第三方组件自身的许可证。

## Upstream projects / 上游开源项目

openDesign 包含派生自以下上游开源项目的插件源码，并以运行时依赖方式使用 AgentScope。两者均按各自许可证保留署名与许可声明：

| Upstream project | License | Copyright / author | How it is used in openDesign |
| --- | --- | --- | --- |
| [Open AI Canvas](https://github.com/ddcat-ai/open-ai-canvas) | `MIT` | Copyright (c) 2026 ddcat and Open AI Canvas contributors | 66 个 `plugin-packages/*` 声明式协议插件派生自该项目（`manifest.json` 作者为「影策 / Open AI Canvas contributors」并声明 `Apache-2.0`）。每个派生包内的 `LICENSE` 保留上游 MIT 版权与许可全文，并附 openDesign 的 Apache-2.0 正文；`plugins/opendesign-skills/LICENSE` 也保留上游 MIT 署名 |
| [AgentScope](https://github.com/agentscope-ai/agentscope) | `Apache-2.0` | SysML team of Alibaba Tongyi Lab（PyPI 元数据 `Author-email`，Homepage 指向上游仓库） | `backend-py` 通过 `agentscope==2.0.13` 依赖使用（`backend-py/pyproject.toml`、`backend-py/uv.lock`），仅由 `domains/assistant_engine/agentscope_adapter.py` 导入；Python sidecar 随包携带 `agentscope-2.0.13.dist-info/licenses/LICENSE`；上游仓库无 NOTICE 文件，Apache-2.0 全文见根目录 [LICENSE](LICENSE) |

说明：

- 上游 Open AI Canvas 的 `NOTICE` 另注明其 3D World Engine（world engine / 3D previs stage）组件版权归上海造梦星辰数字科技有限公司并采用 MIT 许可；openDesign 未包含该组件。
- 两个上游项目的许可证均与 openDesign 的 Apache-2.0 兼容：MIT 允许在保留版权与许可声明的前提下再许可；Apache-2.0 作品可由 Apache-2.0 项目使用并保留署名。`plugin-packages/generate-catalog.mjs` 会为生成的派生包写出 `LICENSE`，`plugin-packages/build-packages.sh` 会将其打入 `.opendesign-plugin` 包。

### Open AI Canvas — MIT License

Copyright (c) 2026 ddcat and Open AI Canvas contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

### AgentScope — Apache License 2.0

AgentScope 采用 Apache License 2.0，全文与根目录 [LICENSE](LICENSE) 一致；其 Python 发行版内的副本位于 `agentscope-2.0.13.dist-info/licenses/LICENSE`，随 Python sidecar 一并分发。

## Runtime and media components (verified in repository metadata)

| Component | Version in lockfile / package.json | License | Notes |
| --- | --- | --- | --- |
| `@ffmpeg/core` | `0.12.10` | `GPL-2.0-or-later` | Web 端内置音视频处理核心；`scripts/distribution-notices.mjs` 对其版本和许可证有硬校验 |
| `@ffmpeg/ffmpeg` | `0.12.15` | `MIT` | FFmpeg.wasm 封装 |
| `@ffmpeg/util` | `0.12.2` | `MIT` | FFmpeg.wasm 工具库 |
| `@mediapipe/tasks-vision` | `1.0.1` | `Apache-2.0` | 人脸检测运行时依赖 |
| `three` | `0.185.1` | `MIT` | 3D 渲染 |
| `@fontsource-variable/inter` | `5.3.0` | `OFL-1.1` | Inter 可变字体 |
| `@fontsource-variable/jetbrains-mono` | `5.3.0` | `OFL-1.1` | JetBrains Mono 可变字体 |
| `@excalidraw/excalidraw` | `0.18.1` | `MIT` | 画布组件依赖 |
| `@lobehub/icons` | `5.16.0` | `MIT` | 图标集 |

FFmpeg 的 GPL/LGPL 许可证全文放在 `licenses/GPL-2.0.txt`、`licenses/GPL-3.0.txt`、`licenses/LGPL-2.1.txt`。macOS/Windows 原生媒体运行时的打包与源码供给要求见 `scripts/distribution-notices.mjs` 与 `scripts/package-media-runtime-*.sh|ps1`；`licenses/ffmpeg-windows.json` 当前缺失，Windows 媒体运行时打包前必须补齐并核对哈希。

其余 Web 依赖见 `web/package.json` 与 `web/bun.lock`，Python 依赖见 `backend-py/pyproject.toml` 与 `backend-py/uv.lock`。正式发布前需要从锁文件生成完整的逐包许可证清单；本文件不声称覆盖全部传递依赖。

## Bundled assets under `web/public/`

| Path | Status / attribution | Action needed |
| --- | --- | --- |
| `web/public/welcome/spring/*`, `welcome/charge/*`, `welcome/wing-it/*` | Blender 开放电影素材，来源与 CC BY 4.0 署名见 `web/public/welcome/credits.html` | 保留署名页与许可链接；发布前确认署名页随分发可达 |
| `web/public/canvas/models/quaternius-standard-male.glb`, `quaternius-standard-female.glb` | CC0 1.0，来源说明见同目录 `*.LICENSE.md` | 保留同目录许可说明 |
| `web/public/icons/*.svg` | 第三方模型/产品标识（Claude、DeepSeek、Gemini、GLM、Grok、LinuxDo、OpenAI） | 确认商标与图标使用许可；非本项目原创 |
| `web/public/short-drama-styles/*.jpg` | 仓库内未记录来源与许可证 | 发布前确认原创或补齐授权证据 |
| `web/public/lighting-presets/*.png` | 仓库内未记录来源与许可证 | 发布前确认原创或补齐授权证据 |
| `web/public/images/canvas/*.png` | 仓库内未记录来源与许可证 | 发布前确认原创或补齐授权证据 |
| `web/public/mediapipe/wasm/*` | 第三方 WASM 运行时代码（文件名指向 MediaPipe） | 确认具体上游版本与许可证，并随附许可文本 |
| `web/public/three/basis/*` | Three.js Basis 纹理转码器资源 | 确认上游版本与许可证，并随附许可文本 |
| `web/public/canvas/models/facecap.glb`, `blaze-face-full-range-sparse.tflite`, `director-repro-triangle.gltf` | 仓库内未记录来源与许可证 | 发布前确认模型来源与授权 |
| `web/public/opendesign-donation-qr.png`, `opendesign-wechat-qr.png` | 二维码图片，可能关联个人或社群账号 | 公开仓库前由维护者确认是否保留 |
| `assets/**`, `desktop/build-resources/**` | 项目品牌、原型与桌面图标素材 | 由维护者确认是否随公开仓库发布及采用何种许可 |

## Plugins and packages

- `plugin-packages/runway-video/LICENSE`：包含 Open AI Canvas MIT 许可声明（该包派生自 Open AI Canvas）、LiteLLM MIT 许可声明（Runway 派生协议映射部分）与 openDesign 的 Apache-2.0 正文，保留。
- 73 个 `plugin-packages/*/manifest.json` 均声明 `license: Apache-2.0`，并各自随附 `LICENSE`：其中 66 个派生自 Open AI Canvas 的包保留上游 MIT 版权与许可全文及 openDesign 的 Apache-2.0 正文；7 个作者为 openDesign contributors 的包为 Apache-2.0 全文。
- `plugins/opendesign-skills/LICENSE`：MIT，版权人包含 EveryTime玉米、openDesign contributors、basketikun、ddcat and Open AI Canvas contributors；保留 MIT 许可全文。
- `packages/plugin-sdk/LICENSE`、`plugin-packages/opendesign-plugin-ll2|market|modelscope|slot-test/LICENSE`、`plugins/deepseek-harness/LICENSE`：随包附带 openDesign 的 Apache-2.0 许可全文。
- `packages/plugin-sdk/package.json`、`plugin-packages/opendesign-plugin-ll2|market|modelscope|slot-test/package.json`：声明 `Apache-2.0`。
- `plugins/deepseek-harness/package.json` 声明 `Apache-2.0`，其运行包遵循随包的 openDesign LICENSE 与 NOTICE，第三方资源保留各自许可。