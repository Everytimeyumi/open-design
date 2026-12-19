# 阿里云 Token Plan 图片

该目录是 openDesign 声明式协议插件源码。后端从生成的 `dashscope-token-plan-image.opendesign-plugin` 包加载。

本插件为 OpenDesign 自研协议，适配阿里云百炼 **Token Plan** 网关的原生图片生成接口；不表示 openDesign 与该服务商存在隶属、授权或合作关系。

Token Plan 网关只暴露原生 DashScope 路径做媒体能力：OpenAI 兼容的 `/images/generations` 会返回 `url error`，因此这里走 `/api/v1/services/aigc/multimodal-generation/generation`。

完整接口见 [docs/interface.md](docs/interface.md)。
