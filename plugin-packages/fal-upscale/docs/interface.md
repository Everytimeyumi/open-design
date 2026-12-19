# fal.ai 超分（Upscale）接口字段

## 协议身份

- 插件 ID：`fal-upscale`。
- Provider ID：`fal-upscale-image`（图片超分）、`fal-upscale-video`（视频超分）。
- 支持的处理类操作：`upscale`。
- 默认 Base URL：`https://queue.fal.run`。
- 鉴权驱动：`bearer`（请求头为 `Authorization: Key <FAL_KEY>`）。
- 创建：`POST /{{model}}`。
- 查询：`GET /{{model}}/requests/{{taskId}}`。

## 配置字段

| 字段 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `apiKey` | secret | 是 | fal.ai 的 FAL_KEY。 |

## 统一字段映射

| 统一字段 | 类型 | 必填 | 上游映射 | 说明 |
| --- | --- | --- | --- | --- |
| `model` | string | 是 | `model` | fal.ai 超分端点 ID。 |
| `images` | media[] | 是 | `image_url` | 待放大的图片（图片超分接口）。 |
| `videos` | media[] | 是 | `video_url` | 待放大的视频（视频超分接口）。 |
| `upscaleFactor` | number | 否 | `upscale_factor` | 放大倍率，1–4，默认 2。 |
| `providerOptions` | object | 否 | `provider-specific fields` | 插件命名空间内的厂商扩展字段。 |

## 推荐模型

- `fal-ai/topaz/upscale/image`：Topaz 图片超分，忠实放大、不改画面内容（默认推荐）。
- `fal-ai/real-esrgan/image`：Real-ESRGAN，通用放大，速度快、成本低。
- `fal-ai/topaz/upscale/video`：Topaz 视频超分（Proteus），忠实放大（默认推荐）。
- `fal-ai/topaz/upscale/video/creative`：Topaz 视频超分（生成式），会补充细节。

## 响应与错误

创建返回 `request_id` 与队列地址；轮询 `GET /{{model}}/requests/{{taskId}}` 得到任务状态，完成后从 `image.url` / `video.url` 读取产物地址。产物为临时链接，宿主会立即下载并持久化。

## 兼容边界

fal 的模型 ID 本身带斜杠（如 `fal-ai/topaz/upscale/video`），宿主按原样拼接请求路径，不做百分号编码。该包只代表上述线协议 profile；其他 fal endpoint 或云区域包装必须使用独立插件。

<!-- OPENDESIGN_PLUGIN_MANIFEST_START -->
## Manifest 完整接口定义

以下 JSON 与插件包内实际 `manifest.json` 逐字段一致，覆盖插件身份、权限、配置、鉴权、参数、校验、创建、Agent、查询、取消、结果下载、响应和 Agent 响应映射。`documentation` 字段的值就是当前完整文档；为避免文档在自身内部无限递归，JSON 中仅用等义占位文本表示正文。

```json
{
  "apiVersion": "opendesign.plugin/v2",
  "id": "fal-upscale",
  "name": "fal.ai 超分（Upscale）",
  "version": "1.0.0",
  "author": "影策 / Open AI Canvas contributors",
  "license": "Apache-2.0",
  "description": "fal.ai 超分独立请求协议插件，支持图片与视频放大。",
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
        "label": "FAL_KEY",
        "required": true
      }
    ]
  },
  "contributes": {
    "providers": [
      {
        "id": "fal-upscale-image",
        "label": "fal.ai 超分（图片）",
        "capabilities": [
          "image"
        ],
        "operations": [
          "upscale"
        ],
        "scopes": [
          "user.custom-channel",
          "canvas",
          "creation"
        ],
        "baseUrl": "https://queue.fal.run",
        "requiresPublicMediaUrls": true,
        "auth": {
          "type": "bearer",
          "field": "apiKey",
          "prefix": "Key "
        },
        "recommendedModels": [
          {
            "model": "fal-ai/topaz/upscale/image",
            "label": "Topaz 图片超分",
            "note": "忠实放大，不改画面内容；默认推荐"
          },
          {
            "model": "fal-ai/real-esrgan/image",
            "label": "Real-ESRGAN",
            "note": "通用放大，速度快、成本低"
          }
        ],
        "parameters": [
          {
            "name": "model",
            "type": "string",
            "required": true,
            "mapping": "model",
            "description": "fal.ai 超分端点 ID。"
          },
          {
            "name": "images",
            "type": "media[]",
            "required": true,
            "mapping": "image_url",
            "description": "待放大的图片。"
          },
          {
            "name": "upscaleFactor",
            "type": "number",
            "required": false,
            "mapping": "upscale_factor",
            "description": "放大倍率，1–4。"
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
          "path": "/{{model}}",
          "contentType": "application/json",
          "body": {
            "image_url": {
              "$omitEmpty": {
                "$first": {
                  "$map": {
                    "from": {
                      "$ref": "request.images"
                    },
                    "as": "media",
                    "in": {
                      "$ref": "media.value"
                    }
                  }
                }
              }
            },
            "upscale_factor": {
              "$omitEmpty": {
                "$coalesce": [
                  {
                    "$ref": "request.providerOptions.fal-upscale-image.upscale_factor"
                  },
                  {
                    "$ref": "request.extra.upscaleFactor"
                  },
                  2
                ]
              }
            }
          }
        },
        "poll": {
          "method": "GET",
          "path": "/{{model}}/requests/{{taskId}}"
        },
        "response": {
          "taskId": {
            "$coalesce": [
              {
                "$ref": "response.request_id"
              },
              {
                "$ref": "response.id"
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
              {
                "$ref": "response.state"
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
          "images": {
            "$coalesce": [
              {
                "$ref": "response.image.url"
              },
              {
                "$ref": "response.images.0.url"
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
        "id": "fal-upscale-video",
        "label": "fal.ai 超分（视频）",
        "capabilities": [
          "video"
        ],
        "operations": [
          "upscale"
        ],
        "scopes": [
          "user.custom-channel",
          "canvas",
          "creation"
        ],
        "baseUrl": "https://queue.fal.run",
        "requiresPublicMediaUrls": true,
        "auth": {
          "type": "bearer",
          "field": "apiKey",
          "prefix": "Key "
        },
        "recommendedModels": [
          {
            "model": "fal-ai/topaz/upscale/video",
            "label": "Topaz 视频超分（Proteus）",
            "note": "忠实放大，不改画面内容；默认推荐"
          },
          {
            "model": "fal-ai/topaz/upscale/video/creative",
            "label": "Topaz 视频超分（生成式）",
            "note": "会补充细节，风格可能变化"
          }
        ],
        "parameters": [
          {
            "name": "model",
            "type": "string",
            "required": true,
            "mapping": "model",
            "description": "fal.ai 超分端点 ID。"
          },
          {
            "name": "videos",
            "type": "media[]",
            "required": true,
            "mapping": "video_url",
            "description": "待放大的视频。"
          },
          {
            "name": "upscaleFactor",
            "type": "number",
            "required": false,
            "mapping": "upscale_factor",
            "description": "放大倍率，1–4。"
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
          "path": "/{{model}}",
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
            "upscale_factor": {
              "$omitEmpty": {
                "$coalesce": [
                  {
                    "$ref": "request.providerOptions.fal-upscale-video.upscale_factor"
                  },
                  {
                    "$ref": "request.extra.upscaleFactor"
                  },
                  2
                ]
              }
            }
          }
        },
        "poll": {
          "method": "GET",
          "path": "/{{model}}/requests/{{taskId}}"
        },
        "response": {
          "taskId": {
            "$coalesce": [
              {
                "$ref": "response.request_id"
              },
              {
                "$ref": "response.id"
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
              {
                "$ref": "response.state"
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
                "$ref": "response.video.url"
              },
              {
                "$ref": "response.videos.0.url"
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
