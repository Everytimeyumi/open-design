# 火山引擎 AI MediaKit 字幕擦除接口字段

## 协议身份

- 插件 ID：`volcengine-mediakit-subtitle-erase`。
- Provider ID：`volcengine-subtitle-erase-standard`（标准版）、`volcengine-subtitle-erase-pro`（精细化版）。
- 支持的处理类操作：`subtitleErase`。
- 默认 Base URL：`https://mediakit.cn-beijing.volces.com`。
- 鉴权驱动：`bearer`。
- 创建：`POST /api/v1/tools/erase-video-subtitle`（标准版）、`POST /api/v1/tools/erase-video-subtitle-pro`（精细化版）。
- 查询：`GET /api/v1/tasks/{{taskId}}`。

## 配置字段

| 字段 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `apiKey` | secret | 是 | AI MediaKit 的 API Key。 |

## 统一字段映射

| 统一字段 | 类型 | 必填 | 上游映射 | 说明 |
| --- | --- | --- | --- | --- |
| `model` | string | 是 | `model` | 字幕擦除端点标识。 |
| `videos` | media[] | 是 | `video_url` | 待擦除字幕的视频。 |
| `modelVersion` | string | 否 | `model_version` | 精细化版的擦除算法版本：v4 / v5 / v5.6，默认 v5。 |
| `providerOptions` | object | 否 | `provider-specific fields` | 插件命名空间内的厂商扩展字段。 |

## 推荐模型

- `erase-video-subtitle`：字幕擦除标准版，速度快、成本低，适合通用场景。
- `erase-video-subtitle-pro`（v5）：字幕擦除精细化版，无痕修复、画质更高（默认推荐）。
- `erase-video-subtitle-pro`（v5.6）：精细化版新增多语种字幕支持，耗时更长。

## 响应与错误

创建返回 `task_id`；轮询 `GET /api/v1/tasks/{task_id}` 得到 `status`（running / completed / failed），完成后从 `result.video_url` 读取产物地址，`result.duration` 为输出时长。失败时 `error.message` 是上游原因。产物为临时链接，宿主会立即下载并持久化。

## 兼容边界

该包只代表字幕擦除（标准版 / 精细化版）两个端点；AI MediaKit 的画质增强、智能擦除等其他工具端点必须使用独立插件。

<!-- OPENDESIGN_PLUGIN_MANIFEST_START -->
## Manifest 完整接口定义

以下 JSON 与插件包内实际 `manifest.json` 逐字段一致，覆盖插件身份、权限、配置、鉴权、参数、校验、创建、Agent、查询、取消、结果下载、响应和 Agent 响应映射。`documentation` 字段的值就是当前完整文档；为避免文档在自身内部无限递归，JSON 中仅用等义占位文本表示正文。

```json
{
  "apiVersion": "opendesign.plugin/v2",
  "id": "volcengine-mediakit-subtitle-erase",
  "name": "Volcengine MediaKit 字幕擦除",
  "version": "1.0.0",
  "author": "影策 / Open AI Canvas contributors",
  "license": "Apache-2.0",
  "description": "火山引擎 AI MediaKit 字幕擦除独立请求协议插件。",
  "documentation": "<当前插件的完整 documentation，由 README.md 与 docs/interface.md 拼接而成；为避免 JSON 递归，此处不重复展开正文。>",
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
        "id": "volcengine-subtitle-erase-standard",
        "label": "火山 AI MediaKit 字幕擦除（标准版）",
        "capabilities": [
          "video"
        ],
        "operations": [
          "subtitleErase"
        ],
        "scopes": [
          "user.custom-channel",
          "canvas",
          "creation"
        ],
        "baseUrl": "https://mediakit.cn-beijing.volces.com",
        "requiresPublicMediaUrls": true,
        "auth": {
          "type": "bearer",
          "field": "apiKey"
        },
        "recommendedModels": [
          {
            "model": "erase-video-subtitle",
            "label": "字幕擦除（标准版）",
            "note": "速度快、成本低，适合通用场景"
          }
        ],
        "parameters": [
          {
            "name": "model",
            "type": "string",
            "required": true,
            "mapping": "model",
            "description": "字幕擦除端点标识。"
          },
          {
            "name": "videos",
            "type": "media[]",
            "required": true,
            "mapping": "video_url",
            "description": "待擦除字幕的视频。"
          },
          {
            "name": "providerOptions",
            "type": "object",
            "required": false,
            "mapping": "provider-specific fields",
            "description": "插件命名空间内的厂商扩展字段。"
          }
        ],
        "create": {
          "method": "POST",
          "path": "/api/v1/tools/erase-video-subtitle",
          "contentType": "application/json",
          "body": {
            "video_url": {
              "$omitEmpty": {
                "$first": {
                  "$map": {
                    "from": {
                      "$ref": "request.videos"
                    },
                    "as": "media",
                    "in": {
                      "$ref": "media.value"
                    }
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
              }
            ]
          },
          "videos": {
            "$coalesce": [
              {
                "$ref": "response.result.video_url"
              },
              {
                "$ref": "response.video_url"
              }
            ]
          },
          "errorPaths": [
            "error.code"
          ],
          "resultEphemeral": true
        }
      },
      {
        "id": "volcengine-subtitle-erase-pro",
        "label": "火山 AI MediaKit 字幕擦除（精细化版）",
        "capabilities": [
          "video"
        ],
        "operations": [
          "subtitleErase"
        ],
        "scopes": [
          "user.custom-channel",
          "canvas",
          "creation"
        ],
        "baseUrl": "https://mediakit.cn-beijing.volces.com",
        "requiresPublicMediaUrls": true,
        "auth": {
          "type": "bearer",
          "field": "apiKey"
        },
        "recommendedModels": [
          {
            "model": "erase-video-subtitle-pro",
            "label": "字幕擦除（精细化版，v5）",
            "note": "无痕修复，画质更高；默认推荐"
          },
          {
            "model": "erase-video-subtitle-pro",
            "label": "字幕擦除（精细化版，v5.6）",
            "note": "新增多语种字幕支持，耗时更长"
          }
        ],
        "parameters": [
          {
            "name": "model",
            "type": "string",
            "required": true,
            "mapping": "model",
            "description": "字幕擦除端点标识。"
          },
          {
            "name": "videos",
            "type": "media[]",
            "required": true,
            "mapping": "video_url",
            "description": "待擦除字幕的视频。"
          },
          {
            "name": "modelVersion",
            "type": "string",
            "required": false,
            "mapping": "model_version",
            "description": "擦除算法版本：v4 / v5 / v5.6。"
          },
          {
            "name": "providerOptions",
            "type": "object",
            "required": false,
            "mapping": "provider-specific fields",
            "description": "插件命名空间内的厂商扩展字段。"
          }
        ],
        "create": {
          "method": "POST",
          "path": "/api/v1/tools/erase-video-subtitle-pro",
          "contentType": "application/json",
          "body": {
            "video_url": {
              "$omitEmpty": {
                "$first": {
                  "$map": {
                    "from": {
                      "$ref": "request.videos"
                    },
                    "as": "media",
                    "in": {
                      "$ref": "media.value"
                    }
                  }
                }
              }
            },
            "model_version": {
              "$omitEmpty": {
                "$coalesce": [
                  {
                    "$ref": "request.providerOptions.volcengine-subtitle-erase-pro.model_version"
                  },
                  {
                    "$ref": "request.extra.modelVersion"
                  },
                  "v5"
                ]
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
              }
            ]
          },
          "videos": {
            "$coalesce": [
              {
                "$ref": "response.result.video_url"
              },
              {
                "$ref": "response.video_url"
              }
            ]
          },
          "errorPaths": [
            "error.code"
          ],
          "resultEphemeral": true
        }
      }
    ]
  }
}
```
<!-- OPENDESIGN_PLUGIN_MANIFEST_END -->
