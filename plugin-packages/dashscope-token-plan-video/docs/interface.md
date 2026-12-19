# 阿里云 Token Plan 视频接口字段

## 协议身份

- 插件 ID：`dashscope-token-plan-video`。
- Provider ID：`dashscope-token-plan-video`。
- 能力：`video`。
- 默认 Base URL：`https://token-plan.cn-beijing.maas.aliyuncs.com`。
- 鉴权驱动：`bearer`。
- 创建：`POST /api/v1/services/aigc/video-generation/video-synthesis`。
- 查询：`GET /api/v1/tasks/{{taskId}}`。

## 配置字段

| 字段 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `apiKey` | secret | 是 | API Key（`sk-sp-` 开头，Token Plan 个人版）。 |

## 统一字段映射

| 统一字段 | 类型 | 必填 | 上游映射 | 说明 |
| --- | --- | --- | --- | --- |
| `model` | string | 是 | `model` | 视频模型 ID，如 `wan3.0-video`。 |
| `prompt` | string | 是 | `input.prompt` | 视频提示词。 |
| `aspectRatio` | string | 否 | `parameters.size` | 画幅比例或尺寸；上游只认 `<宽>*<高>`。 |

## 上游要点

- 提交必须带请求头 `X-DashScope-Async: enable`，否则网关返回 403「current user api does not support synchronous calls」。
- 提交返回 `output.task_id` 与 `output.task_status`；轮询 `/api/v1/tasks/{task_id}`，`output.task_status` 终态为 `SUCCEEDED`，视频地址在 `output.video_url`。
- 视频出片耗时以分钟计（实测约 3 分钟），调用方需要给足轮询时间。
- 结果地址有时效，用后需及时下载。

<!-- OPENDESIGN_PLUGIN_MANIFEST_START -->
## Manifest 完整接口定义

以下 JSON 与插件包内实际 `manifest.json` 逐字段一致，覆盖插件身份、权限、配置、鉴权、参数、校验、创建、Agent、查询、取消、结果下载、响应和 Agent 响应映射。`documentation` 字段的值就是当前完整文档；为避免文档在自身内部无限递归，JSON 中仅用等义占位文本表示正文。

```json
{
  "apiVersion": "opendesign.plugin/v2",
  "id": "dashscope-token-plan-video",
  "name": "阿里云 Token Plan 视频",
  "version": "1.0.0",
  "author": "OpenDesign Contributors",
  "license": "Apache-2.0",
  "description": "阿里云百炼 Token Plan 原生视频生成协议（video-synthesis 异步任务）。",
  "permissions": [
    "generation.run",
    "media.read"
  ],
  "configuration": {
    "fields": [
      {
        "name": "apiKey",
        "type": "secret",
        "label": "API Key",
        "required": true
      }
    ]
  },
  "contributes": {
    "providers": [
      {
        "id": "dashscope-token-plan-video",
        "label": "阿里云 Token Plan 视频",
        "capabilities": [
          "video"
        ],
        "scopes": [
          "admin.system-channel",
          "user.custom-channel",
          "canvas",
          "creation",
          "agent"
        ],
        "baseUrl": "https://token-plan.cn-beijing.maas.aliyuncs.com",
        "requiresPublicMediaUrls": true,
        "mediaTransport": {
          "image": "inline",
          "video": "url",
          "audio": "url"
        },
        "auth": {
          "type": "bearer",
          "field": "apiKey"
        },
        "parameters": [
          {
            "name": "model",
            "type": "string",
            "required": true,
            "mapping": "model",
            "description": "视频模型 ID，如 wan3.0-video。"
          },
          {
            "name": "prompt",
            "type": "string",
            "required": true,
            "mapping": "input.prompt",
            "description": "视频提示词。"
          },
          {
            "name": "aspectRatio",
            "type": "string",
            "required": false,
            "mapping": "parameters.size",
            "description": "画幅比例或尺寸；上游只认 <宽>*<高>。"
          }
        ],
        "create": {
          "method": "POST",
          "path": "/api/v1/services/aigc/video-generation/video-synthesis",
          "contentType": "application/json",
          "headers": {
            "X-DashScope-Async": "enable"
          },
          "body": {
            "model": {
              "$ref": "request.model"
            },
            "input": {
              "prompt": {
                "$ref": "request.prompt"
              }
            },
            "parameters": {
              "size": {
                "$omitEmpty": {
                  "$switch": {
                    "cases": [
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "16:9"
                          ]
                        },
                        "then": "1920*1080"
                      },
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "9:16"
                          ]
                        },
                        "then": "1080*1920"
                      },
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "1:1"
                          ]
                        },
                        "then": "1440*1440"
                      }
                    ],
                    "default": "1920*1080"
                  }
                }
              }
            }
          }
        },
        "poll": {
          "method": "GET",
          "path": "/api/v1/tasks/{{taskId}}"
        },
        "response": {
          "taskId": {
            "$coalesce": [
              {
                "$ref": "response.output.task_id"
              },
              {
                "$ref": "response.task_id"
              },
              {
                "$ref": "taskId"
              }
            ]
          },
          "status": {
            "$coalesce": [
              {
                "$ref": "response.output.task_status"
              },
              {
                "$ref": "response.status"
              },
              "pending"
            ]
          },
          "message": {
            "$coalesce": [
              {
                "$ref": "response.error.message"
              },
              {
                "$ref": "response.message"
              },
              {
                "$ref": "response.code"
              }
            ]
          },
          "videos": {
            "$coalesce": [
              {
                "$ref": "response.output.video_url"
              },
              {
                "$ref": "response.video_url"
              }
            ]
          },
          "errorPaths": [
            "code"
          ],
          "resultEphemeral": true,
          "usage": {
            "$ref": "response.usage"
          },
          "messagePaths": [
            "message",
            "output.message"
          ]
        }
      }
    ]
  },
  "documentation": "<当前插件的完整 documentation，由 README.md 与 docs/interface.md 拼接而成；为避免 JSON 递归，此处不重复展开正文。>"
}
```
<!-- OPENDESIGN_PLUGIN_MANIFEST_END -->
