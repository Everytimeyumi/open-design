# 阿里云 Token Plan 视频

该目录是 openDesign 声明式协议插件源码。后端从生成的 `dashscope-token-plan-video.opendesign-plugin` 包加载。

本插件为 OpenDesign 自研协议，适配阿里云百炼 **Token Plan** 网关的原生视频生成接口；不表示 openDesign 与该服务商存在隶属、授权或合作关系。

Token Plan 网关只暴露原生 DashScope 路径做媒体能力，并且只接受**异步**提交（必须带 `X-DashScope-Async: enable`），任务结果通过 `/api/v1/tasks/{task_id}` 轮询。

完整接口见 [docs/interface.md](docs/interface.md)。
