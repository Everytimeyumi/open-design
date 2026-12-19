# 阿里云 Token Plan 图片接口字段

## 协议身份

- 插件 ID：`dashscope-token-plan-image`。
- Provider ID：`dashscope-token-plan-image`。
- 能力：`image`。
- 默认 Base URL：`https://token-plan.cn-beijing.maas.aliyuncs.com`。
- 鉴权驱动：`bearer`。
- 创建：`POST /api/v1/services/aigc/multimodal-generation/generation`（同步出图）。

## 配置字段

| 字段 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `apiKey` | secret | 是 | API Key（`sk-sp-` 开头，Token Plan 个人版）。 |

## 统一字段映射

| 统一字段 | 类型 | 必填 | 上游映射 | 说明 |
| --- | --- | --- | --- | --- |
| `model` | string | 是 | `model` | 图片模型 ID，如 `qwen-image-3.0-pro`、`wan2.7-image`。 |
| `prompt` | string | 是 | `input.messages[].content[].text` | 文生图提示词。 |
| `aspectRatio` | string | 否 | `parameters.size` | 画幅比例或尺寸；上游只认 `<宽>*<高>`。 |

## 上游要点

- `parameters.size` 必须是 `<宽>*<高>`（如 `1024*1024`），写成 `1024x1024` 上游会报 `Expected format: '<width>*<height>'`。
- 出图结果在 `output.choices[0].message.content[].image`，是带时效的 OSS 地址，用后需及时下载。
- 响应里的 `usage.output_image_count` / `output_width` / `output_height` 可用于对账。

<!-- OPENDESIGN_PLUGIN_MANIFEST_START -->
## Manifest 完整接口定义

以下 JSON 与插件包内实际 `manifest.json` 逐字段一致，覆盖插件身份、权限、配置、鉴权、参数、校验、创建、Agent、查询、取消、结果下载、响应和 Agent 响应映射。`documentation` 字段的值就是当前完整文档；为避免文档在自身内部无限递归，JSON 中仅用等义占位文本表示正文。

```json
{
  "apiVersion": "opendesign.plugin/v2",
  "id": "dashscope-token-plan-image",
  "name": "阿里云 Token Plan 图片",
  "version": "1.0.0",
  "author": "OpenDesign Contributors",
  "license": "Apache-2.0",
  "description": "阿里云百炼 Token Plan 原生图片生成协议（multimodal-generation）。",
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
        "id": "dashscope-token-plan-image",
        "label": "阿里云 Token Plan 图片",
        "capabilities": [
          "image"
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
            "description": "图片模型 ID，如 qwen-image-3.0-pro、wan2.7-image。"
          },
          {
            "name": "prompt",
            "type": "string",
            "required": true,
            "mapping": "input.messages[].content[].text",
            "description": "文生图提示词。"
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
          "path": "/api/v1/services/aigc/multimodal-generation/generation",
          "contentType": "application/json",
          "body": {
            "model": {
              "$ref": "request.model"
            },
            "input": {
              "messages": [
                {
                  "role": "user",
                  "content": [
                    {
                      "text": {
                        "$ref": "request.prompt"
                      }
                    }
                  ]
                }
              ]
            },
            "parameters": {
              "n": 1,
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
                            "1:1"
                          ]
                        },
                        "then": "1024*1024"
                      },
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "16:9"
                          ]
                        },
                        "then": "1536*864"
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
                        "then": "864*1536"
                      },
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "4:3"
                          ]
                        },
                        "then": "1280*960"
                      },
                      {
                        "when": {
                          "$eq": [
                            {
                              "$ref": "request.aspectRatio"
                            },
                            "3:4"
                          ]
                        },
                        "then": "960*1280"
                      }
                    ],
                    "default": "1024*1024"
                  }
                }
              }
            }
          }
        },
        "response": {
          "status": "succeeded",
          "images": {
            "$map": {
              "from": {
                "$ref": "response.output.choices.0.message.content"
              },
              "as": "item",
              "in": {
                "url": {
                  "$omitEmpty": {
                    "$ref": "item.image"
                  }
                }
              }
            }
          },
          "usage": {
            "$ref": "response.usage"
          },
          "errorPaths": [
            "code",
            "output.code"
          ],
          "resultEphemeral": true,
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
