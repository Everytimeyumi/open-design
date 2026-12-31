# Third-Party Notices / 第三方声明

openDesign 自有代码适用 [Apache License 2.0](LICENSE)，署名见 [NOTICE](NOTICE)。第三方组件保留各自许可。下列清单仅覆盖主要组件，分发前还需核对实际打包的直接与传递依赖、许可全文及对应源码。

## 上游项目与插件 / Projects and plugins

- [Open AI Canvas](https://github.com/ddcat-ai/open-ai-canvas)（MIT）提供了 66 个协议插件的基础。全部 73 个协议包均声明 Apache-2.0，派生包在各自的 LICENSE 中另保留上游 MIT 全文。上游单独署名的 3D World Engine 未包含在本项目中。
- [openDesign Skills](plugins/opendesign-skills/LICENSE) 采用 MIT，保留 EveryTime玉米、openDesign contributors、basketikun、ddcat 和 Open AI Canvas contributors 的署名。
- [AgentScope](https://github.com/agentscope-ai/agentscope)（SysML team of Alibaba Tongyi Lab，Apache-2.0）是 Python 运行时依赖。分发 2.0.13 时保留包内的 `agentscope-2.0.13.dist-info/licenses/LICENSE`。
- SDK、其他插件及运行包请同时查阅各自随附的 LICENSE 和适用的 NOTICE。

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

## 运行时与媒体组件 / Runtime and media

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

依赖版本见 [Web](web/bun.lock) 和 [Python](backend-py/uv.lock) 锁文件。分发 FFmpeg 二进制时须按适用许可提供对应源码或符合条件的源码获取方式，并核对组合分发的许可兼容性。

## 随附素材 / Bundled assets

- Quaternius 人物模型（CC0 1.0）见[男款](web/public/canvas/models/quaternius-standard-male.LICENSE.md)和[女款](web/public/canvas/models/quaternius-standard-female.LICENSE.md)的来源说明。

## 分发前待核实 / Pending review

以下记录不构成授权。无法确认分发权的内容应先移出分发包或替换。

| 路径 | 待核实事项 |
| --- | --- |
| [Runway 插件](plugin-packages/runway-video/LICENSE) | 旧清单提及 LiteLLM 派生映射，当前包内未见该声明。核实来源，如有复用，补齐对应版本的版权与许可全文 |
| `web/public/{short-drama-styles,lighting-presets,images/canvas}/` | 30 张图片需补充原创记录或授权依据 |
| `web/public/canvas/models/` 下的 `facecap.glb`、`blaze-face-full-range-sparse.tflite`、`director-repro-triangle.gltf` | 确认各文件来源和再分发许可 |
| `web/public/mediapipe/wasm/` | JS 和 WASM 与本地 tasks-vision 1.0.1 文件不同，需追溯实际版本及许可 |
| `web/public/three/basis/` | 两个转码文件与 three 0.185.1 所附文件一致，需核对 [Basis Universal](https://github.com/BinomialLLC/basis_universal) 的独立许可及声明 |
| `web/public/icons/`、`assets/`、`desktop/build-resources/` | 核对第三方标识的商标使用条件以及品牌、原型和桌面图标的分发权 |
