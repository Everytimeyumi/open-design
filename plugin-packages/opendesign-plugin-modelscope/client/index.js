// ModelScope（魔搭）内置模型渠道：图片/视频/音频走 /v1/{images,videos,audios}/generations 异步任务
// （宿主协议 modelscope-image / modelscope-video / modelscope-audio），文本与视觉走 OpenAI 兼容
// chat-completion。密钥由用户在设置页填写，存服务端 local-model-config。
// 接口契约见 docs/modelscope-api-inference.md。
//
// capabilityConfig 由后端 modelcatalog 默认值生成（backend-py/src/opendesign_backend/domains/modelcatalog/defaults.py）
// 再叠加实测覆盖，必须是完整结构：BYOK 视频任务准入会直接校验它，残缺对象会让生成在准入阶段 500。
export const DEFAULT_BASE_URL = "https://api-inference.modelscope.cn/v1";
export const MODELSCOPE_CHANNEL_ID = "modelscope";
export const MODELSCOPE_CHANNEL_NAME = "ModelScope";

export const MODELSCOPE_PRESET_MODELS = [
  {
    model: "MiniMax/MiniMax-H3-Image",
    displayName: "MiniMax H3 Image",
    family: "MiniMax 图片",
    capability: "image",
    protocol: "modelscope-image",
    endpoint: "POST /v1/images/generations",
    // 官方 prompt 上限 2000；接口无蒙版字段，局部重绘必须在准入阶段拒绝。maxImages=1 为 2026-12-10 实测（接受 base64 image_url 并沿用主体构图）。
    capabilityConfig: {
      "version": 1,
      "image": {
        "references": {
          "promptMaxChars": 2000,
          "maxImages": 1,
          "maxImageBytes": 31457280,
          "maskSupported": false
        },
        "size": {
          "parameter": "size",
          "values": [
            "auto",
            "1:1",
            "3:2",
            "2:3",
            "4:3",
            "3:4",
            "16:9",
            "21:9",
            "9:16",
            "1024x1024",
            "1360x1024",
            "1024x1360",
            "1536x1024",
            "1024x1536",
            "1024x1280",
            "1280x1024",
            "2048x880",
            "1824x1024",
            "1024x1824",
            "2048x2048",
            "2304x1728",
            "1728x2304",
            "2496x1664",
            "1664x2496",
            "1792x2240",
            "2240x1792",
            "3136x1344",
            "2752x1536",
            "1536x2752",
            "2880x2880",
            "3264x2448",
            "2448x3264",
            "3504x2336",
            "2336x3504",
            "2560x3200",
            "3200x2560",
            "3808x1632",
            "3840x2160",
            "2160x3840"
          ],
          "default": "1:1",
          "allowCustom": true,
          "presets": null
        },
        "quality": {
          "supported": false,
          "values": [],
          "default": "auto"
        },
        "transparentBackground": {
          "supported": false,
          "default": false
        },
        "sequentialGeneration": {
          "supported": false,
          "default": false
        },
        "responseFormat": {
          "supported": false,
          "value": ""
        },
        "outputFormat": {
          "supported": false
        },
        "maxOutputs": 1,
        "generationOutputs": null,
        "fixedOutputs": 0
      }
    },
  },
  {
    model: "openmoss/MOSS-Image-SFT",
    displayName: "MOSS Image SFT",
    family: "MOSS 图片",
    capability: "image",
    protocol: "modelscope-image",
    endpoint: "POST /v1/images/generations",
    // 官方示例只有 prompt + loras；实测带 image_url 会被接受但任务最终 FAILED（generate task failed）→ 纯文生图，maxImages=0。
    capabilityConfig: {
      "version": 1,
      "image": {
        "references": {
          "promptMaxChars": 4000,
          "maxImages": 0,
          "maxImageBytes": 0,
          "maskSupported": false
        },
        "size": {
          "parameter": "size",
          "values": [
            "1:1",
            "3:2",
            "2:3",
            "4:3",
            "3:4",
            "16:9",
            "9:16",
            "1024x1024",
            "1024x768",
            "768x1024",
            "1360x1024",
            "1024x1360",
            "1280x720",
            "720x1280",
            "1536x1024",
            "1024x1536",
            "1824x1024",
            "1024x1824",
            "2048x2048"
          ],
          "default": "1:1",
          "allowCustom": true,
          "presets": null
        },
        "quality": {
          "supported": false,
          "values": [],
          "default": "auto"
        },
        "transparentBackground": {
          "supported": false,
          "default": false
        },
        "sequentialGeneration": {
          "supported": false,
          "default": false
        },
        "responseFormat": {
          "supported": true,
          "value": "url"
        },
        "outputFormat": {
          "supported": false
        },
        "maxOutputs": 1,
        "generationOutputs": null,
        "fixedOutputs": 0
      }
    },
  },
  {
    model: "Qwen/Qwen-Image-2.1-Turbo",
    displayName: "Qwen Image 2.1 Turbo",
    family: "Qwen 图片编辑",
    capability: "image",
    protocol: "modelscope-image",
    endpoint: "POST /v1/images/generations",
    // 实测单张与两张参考图都能出片（图1 的狗去追图2 的飞盘）→ maxImages 覆盖协议默认的 1。
    capabilityConfig: {
      "version": 1,
      "image": {
        "references": {
          "promptMaxChars": 2000,
          "maxImages": 2,
          "maxImageBytes": 31457280,
          "maskSupported": false
        },
        "size": {
          "parameter": "size",
          "values": [
            "auto",
            "1:1",
            "3:2",
            "2:3",
            "4:3",
            "3:4",
            "16:9",
            "21:9",
            "9:16",
            "1024x1024",
            "1360x1024",
            "1024x1360",
            "1536x1024",
            "1024x1536",
            "1024x1280",
            "1280x1024",
            "2048x880",
            "1824x1024",
            "1024x1824",
            "2048x2048",
            "2304x1728",
            "1728x2304",
            "2496x1664",
            "1664x2496",
            "1792x2240",
            "2240x1792",
            "3136x1344",
            "2752x1536",
            "1536x2752",
            "2880x2880",
            "3264x2448",
            "2448x3264",
            "3504x2336",
            "2336x3504",
            "2560x3200",
            "3200x2560",
            "3808x1632",
            "3840x2160",
            "2160x3840"
          ],
          "default": "1:1",
          "allowCustom": true,
          "presets": null
        },
        "quality": {
          "supported": false,
          "values": [],
          "default": "auto"
        },
        "transparentBackground": {
          "supported": false,
          "default": false
        },
        "sequentialGeneration": {
          "supported": false,
          "default": false
        },
        "responseFormat": {
          "supported": false,
          "value": ""
        },
        "outputFormat": {
          "supported": false
        },
        "maxOutputs": 1,
        "generationOutputs": null,
        "fixedOutputs": 0
      }
    },
  },
  {
    model: "MiniMax/MiniMax-H3",
    displayName: "MiniMax H3 Video",
    family: "MiniMax 视频",
    capability: "video",
    protocol: "modelscope-video",
    endpoint: "POST /v1/videos/generations",
    // media 只接受一张图（无参考视频/音频）；MiniMax 系列时长限定 3/5/10 秒（文档 §8）。
    capabilityConfig: {
      "version": 1,
      "video": {
        "references": {
          "promptMaxChars": 0,
          "promptMaxUtf16Units": 0,
          "minImages": 0,
          "maxImages": 1,
          "maxImageBytes": 0,
          "minImageWidth": 0,
          "maxImageWidth": 0,
          "minImageHeight": 0,
          "maxImageHeight": 0,
          "minImageAspect": 0.0,
          "maxImageAspect": 0.0,
          "minImagePixels": 0,
          "maxImagePixels": 0,
          "maxVideos": 0,
          "maxVideoBytes": 0,
          "maxVideoDurationSeconds": 0,
          "minVideoDurationSeconds": 0,
          "maxVideoTotalDurationSeconds": 0,
          "minVideoWidth": 0,
          "maxVideoWidth": 0,
          "minVideoHeight": 0,
          "maxVideoHeight": 0,
          "minVideoAspect": 0.0,
          "maxVideoAspect": 0.0,
          "minVideoPixels": 0,
          "maxVideoPixels": 0,
          "maxAudios": 0,
          "maxAudioBytes": 0,
          "maxAudioDurationSeconds": 0,
          "minAudioDurationSeconds": 0.0,
          "maxAudioTotalDurationSeconds": 0
        },
        "operationReferences": null,
        "duration": {
          "selection": "enum",
          "min": 0,
          "max": 0,
          "step": 0,
          "fractionalMin": 0.0,
          "continuous": false,
          "values": [
            3,
            5,
            10
          ],
          "default": 5
        },
        "durationSupported": null,
        "ratios": [
          "16:9",
          "9:16",
          "1:1",
          "4:3",
          "3:4"
        ],
        "defaultRatio": "16:9",
        "resolutions": [
          "480p",
          "720p",
          "1080p"
        ],
        "defaultResolution": "720p",
        "generateAudio": {
          "supported": false,
          "default": false
        },
        "watermark": {
          "supported": false,
          "default": false
        },
        "draft": {
          "supported": false,
          "default": false
        },
        "returnLastFrame": {
          "supported": false,
          "default": false
        },
        "operations": [
          "text_to_video",
          "image_to_video"
        ],
        "defaultOperation": "text_to_video",
        "taskTypeConstraints": false,
        "middleFrame": null
      }
    },
  },
  {
    model: "ACE-Step/acestep-v15-xl-sft",
    displayName: "ACE-Step v1.5 XL",
    family: "ACE-Step 音乐",
    capability: "audio",
    protocol: "modelscope-audio",
    endpoint: "POST /v1/audios/generations",
    // 音乐模型走 prompt（风格）+ lyrics（歌词）+ duration（秒，必填）；宿主没有音频能力配置结构，故不带 capabilityConfig。
    capabilityConfig: undefined,
  },
  {
    model: "MiniMax/MiniMax-Music3",
    displayName: "MiniMax Music 3",
    family: "MiniMax 音乐",
    capability: "audio",
    protocol: "modelscope-audio",
    endpoint: "POST /v1/audios/generations",
    // 同上；实测约 5 分钟出 30 秒 mp3，比 ACE-Step 慢一个量级。
    capabilityConfig: undefined,
  },
  {
    model: "Qwen/Qwen3.5-35B-A3B",
    displayName: "Qwen3.5 35B A3B",
    family: "Qwen 文本与视觉",
    capability: "text",
    protocol: "chat-completion",
    endpoint: "POST /v1/chat/completions",
    // 文档 §5：视觉模型支持 base64 data URL 传图，反推提示词依赖这条链路。
    capabilityConfig: {
      "version": 1,
      "text": {
        "streaming": true,
        "thinking": false,
        "references": {
          "promptMaxChars": 12000,
          "maxImages": 8,
          "maxImageBytes": 10485760,
          "maxVideos": 0,
          "maxVideoBytes": 0
        }
      }
    },
  },
];

export function upgradeModelScopeModelProfile(profile) {
  if (!profile || typeof profile !== "object") return profile;
  const preset = MODELSCOPE_PRESET_MODELS.find((item) => item.model === profile.model && item.protocol === profile.protocol);
  if (!preset) return profile;
  if (!profile.capabilityConfig) {
    return { ...profile, capability: preset.capability, capabilityConfig: preset.capabilityConfig };
  }
  return profile;
}

export function buildModelScopeModelChannel({ apiKey, baseUrl, selectedModels }) {
  const cleanUrl = String(baseUrl || DEFAULT_BASE_URL).trim().replace(/\/+$/, "") || DEFAULT_BASE_URL;
  const cleanKey = String(apiKey || "").trim();
  const chosenSet = new Set(
    Array.isArray(selectedModels) && selectedModels.length
      ? selectedModels
      : MODELSCOPE_PRESET_MODELS.map((item) => item.model),
  );
  const activePresets = MODELSCOPE_PRESET_MODELS.filter((item) => chosenSet.has(item.model));
  const models = activePresets.map((item) => item.model);
  const modelProfiles = activePresets.map((item) => ({
    model: item.model,
    displayName: item.displayName,
    capability: item.capability,
    protocol: item.protocol,
    authType: "bearer",
    capabilityConfig: item.capabilityConfig,
  }));

  return {
    id: MODELSCOPE_CHANNEL_ID,
    name: MODELSCOPE_CHANNEL_NAME,
    scope: "user",
    baseUrl: cleanUrl,
    apiKey: cleanKey,
    hasApiKey: Boolean(cleanKey),
    apiFormat: "openai",
    models,
    modelProfiles,
  };
}
