# 阿里云 Token Plan 语音接口字段

## 协议身份

- 插件 ID：`dashscope-token-plan-tts`。
- Provider ID：`dashscope-token-plan-tts`。
- 能力：`audio`。
- 默认 Base URL：`https://token-plan.cn-beijing.maas.aliyuncs.com`。
- 鉴权驱动：`bearer`。
- 创建：`POST /api/v1/services/audio/tts/SpeechSynthesizer`（同步返回音频地址）。

## 配置字段

| 字段 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `apiKey` | secret | 是 | API Key（`sk-sp-` 开头，Token Plan 个人版）。 |

## 统一字段映射

| 统一字段 | 类型 | 必填 | 上游映射 | 说明 |
| --- | --- | --- | --- | --- |
| `model` | string | 是 | `model` | 语音模型 ID，如 `qwen-audio-3.0-tts-plus`。 |
| `prompt` | string | 是 | `input.text` | 配音文本。 |
| `audioVoice` | string | 否 | `input.voice` | 系统音色 ID；默认 `longanlingxin`。 |
| `audioFormat` | string | 否 | `input.format` | 输出格式：`wav` / `mp3`。 |

## 上游要点

- `voice`、`format`、`sample_rate` 必须写在 `input` 内，写在请求体顶层不生效。
- 音色要用系统音色 ID：`longanlingxin`、`longanhuan_v3.6` 实测可用；无效音色会返回 `[cosyvoice:]Engine error [411]`。
- 音频地址在 `output.audio.url`，是带时效的 OSS 地址，用后需及时下载；`usage.characters` 为计费字符数。

<!-- OPENDESIGN_PLUGIN_MANIFEST_START -->
## Manifest 完整接口定义

以下 JSON 与插件包内实际 `manifest.json` 逐字段一致，覆盖插件身份、权限、配置、鉴权、参数、校验、创建、Agent、查询、取消、结果下载、响应和 Agent 响应映射。`documentation` 字段的值就是当前完整文档；为避免文档在自身内部无限递归，JSON 中仅用等义占位文本表示正文。

```json
{
  "apiVersion": "opendesign.plugin/v2",
  "id": "dashscope-token-plan-tts",
  "name": "阿里云 Token Plan 语音",
  "version": "1.0.0",
  "author": "OpenDesign Contributors",
  "license": "Apache-2.0",
  "description": "阿里云百炼 Token Plan 原生语音合成协议（SpeechSynthesizer）。",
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
        "id": "dashscope-token-plan-tts",
        "label": "阿里云 Token Plan 语音",
        "capabilities": [
          "audio"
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
            "description": "语音模型 ID，如 qwen-audio-3.0-tts-plus。"
          },
          {
            "name": "prompt",
            "type": "string",
            "required": true,
            "mapping": "input.text",
            "description": "配音文本。"
          },
          {
            "name": "audioVoice",
            "type": "string",
            "required": false,
            "mapping": "input.voice",
            "description": "系统音色 ID；默认 longanlingxin。"
          },
          {
            "name": "audioFormat",
            "type": "string",
            "required": false,
            "mapping": "input.format",
            "description": "输出格式：wav / mp3。"
          }
        ],
        "create": {
          "method": "POST",
          "path": "/api/v1/services/audio/tts/SpeechSynthesizer",
          "contentType": "application/json",
          "body": {
            "model": {
              "$ref": "request.model"
            },
            "input": {
              "text": {
                "$ref": "request.prompt"
              },
              "voice": {
                "$omitEmpty": {
                  "$coalesce": [
                    {
                      "$ref": "request.audioVoice"
                    },
                    "longanlingxin"
                  ]
                }
              },
              "format": {
                "$omitEmpty": {
                  "$coalesce": [
                    {
                      "$ref": "request.audioFormat"
                    },
                    "wav"
                  ]
                }
              }
            }
          }
        },
        "response": {
          "status": "succeeded",
          "audios": {
            "$map": {
              "from": {
                "$ref": "response.output.audio"
              },
              "as": "item",
              "in": {
                "url": {
                  "$omitEmpty": {
                    "$ref": "item.url"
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
