import { describe, expect, test } from "bun:test";

import { audioSpeechProfile, normalizeAudioFormatValue, normalizeAudioVoiceValue, resolveAudioSpeechSettings } from "@/lib/audio-generation";
import { applyFetchedChannelModelCatalog } from "@/lib/channel-model-catalog";
import { isDashscopeTokenPlanBaseUrl, modelProtocolCapability, type ModelProtocolDefinition } from "@/lib/model-protocols";
import { serviceModelProfile } from "@/lib/model-service-presets";
import { createModelChannel, defaultConfig, normalizeConfigSnapshot } from "@/stores/use-config-store";

// 阿里云 Token Plan 原生媒体协议：协议能力推断 + DashScope 音色/格式。
// 这些能力 id 在本次适配前不存在，所以本文件本身就是「先红后绿」的固化用例。

describe("dashscope token plan 协议能力", () => {
    test("三条协议各自映射到图片/视频/音频能力", () => {
        expect(modelProtocolCapability("dashscope-token-plan-image")).toBe("image");
        expect(modelProtocolCapability("dashscope-token-plan-video")).toBe("video");
        expect(modelProtocolCapability("dashscope-token-plan-tts")).toBe("audio");
    });
});

describe("dashscope tts 音频参数", () => {
    const model = "aliyun::qwen-audio-3.0-tts-plus";

    test("模型命中 DashScope 音色体系，默认音色是 longanlingxin", () => {
        const profile = audioSpeechProfile(model);
        expect(profile.kind).toBe("dashscope-tts");
        expect(profile.defaultVoice).toBe("longanlingxin");
        expect(profile.defaultFormat).toBe("wav");
        expect(profile.voices.map((item) => item.value)).toContain("longanhuan_v3.6");
        expect(profile.showVoice).toBe(true);
        expect(profile.showPitch).toBe(false);
        expect(profile.showVolume).toBe(false);
    });

    test("OpenAI alloy 音色会被换回 DashScope 默认音色，合法系统音色原样保留", () => {
        expect(normalizeAudioVoiceValue("alloy", model)).toBe("longanlingxin");
        expect(normalizeAudioVoiceValue("longanlingxin", model)).toBe("longanlingxin");
        expect(normalizeAudioVoiceValue("longanhuan_v3.6", model)).toBe("longanhuan_v3.6");
    });

    test("格式只保留 wav / mp3，其它格式回落到 wav", () => {
        expect(normalizeAudioFormatValue("mp3", model)).toBe("mp3");
        expect(normalizeAudioFormatValue("wav", model)).toBe("wav");
        expect(normalizeAudioFormatValue("opus", model)).toBe("wav");
    });

    test("解析出来的语音参数可直接送上游（音色 + 格式 + 语速）", () => {
        const settings = resolveAudioSpeechSettings(model, {
            audioVoice: "longanhuan_v3.6",
            audioFormat: "wav",
            audioSpeed: "1.25",
        });
        expect(settings.audioVoice).toBe("longanhuan_v3.6");
        expect(settings.audioFormat).toBe("wav");
        expect(settings.audioSpeed).toBe("1.25");
    });
});

describe("token plan 渠道地址识别与协议修正", () => {
    const tokenPlanBase = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1";
    const protocols: ModelProtocolDefinition[] = [
        { value: "dashscope-token-plan-image", capability: "image", enabled: true } as ModelProtocolDefinition,
        { value: "dashscope-token-plan-video", capability: "video", enabled: true } as ModelProtocolDefinition,
        { value: "dashscope-token-plan-tts", capability: "audio", enabled: true } as ModelProtocolDefinition,
        { value: "openai-image", capability: "image", enabled: true } as ModelProtocolDefinition,
        { value: "openai-audio", capability: "audio", enabled: true } as ModelProtocolDefinition,
        { value: "chat-completion", capability: "text", enabled: true } as ModelProtocolDefinition,
    ];

    test("只识别 token-plan 与工作区 maas 网关地址", () => {
        expect(isDashscopeTokenPlanBaseUrl(tokenPlanBase)).toBe(true);
        expect(isDashscopeTokenPlanBaseUrl("https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")).toBe(true);
        expect(isDashscopeTokenPlanBaseUrl("https://example.com/v1")).toBe(false);
        expect(isDashscopeTokenPlanBaseUrl("")).toBe(false);
    });

    test("旧配置里存成 openai-image / newapi 的媒体模型会迁移到原生协议", () => {
        const channel = createModelChannel({
            id: "tp-migrate",
            baseUrl: tokenPlanBase,
            models: ["qwen-image-3.0-pro", "wan3.0-video", "deepseek-v4.1-flash-1214", "qwen-audio-3.0-asr-flash"],
            modelProfiles: [
                { model: "qwen-image-3.0-pro", capability: "image", protocol: "openai-image" },
                { model: "wan3.0-video", capability: "video", protocol: "newapi" },
                { model: "deepseek-v4.1-flash-1214", capability: "text", protocol: "chat-completion" },
                { model: "qwen-audio-3.0-asr-flash", capability: "audio", protocol: "openai-audio" },
            ],
        });
        const { config } = normalizeConfigSnapshot({ config: { ...defaultConfig, channels: [channel] } });
        const profiles = config.channels[0].modelProfiles || [];
        const protocolOf = (model: string) => profiles.find((item) => item.model === model)?.protocol;
        expect(protocolOf("qwen-image-3.0-pro")).toBe("dashscope-token-plan-image");
        expect(protocolOf("wan3.0-video")).toBe("dashscope-token-plan-video");
        expect(protocolOf("deepseek-v4.1-flash-1214")).toBe("chat-completion");
        expect(protocolOf("qwen-audio-3.0-asr-flash")).toBe("openai-audio");
    });

    test("第三方渠道的同名模型配置不会被改写", () => {
        const channel = createModelChannel({
            id: "other-relay",
            baseUrl: "https://relay.example.com/v1",
            models: ["qwen-image-3.0-pro"],
            modelProfiles: [{ model: "qwen-image-3.0-pro", capability: "image", protocol: "openai-image" }],
        });
        const { config } = normalizeConfigSnapshot({ config: { ...defaultConfig, channels: [channel] } });
        expect(config.channels[0].modelProfiles?.[0]?.protocol).toBe("openai-image");
    });

    test("token plan 渠道新增模型默认选中原生协议", () => {
        const channel = createModelChannel({ baseUrl: tokenPlanBase });
        expect(serviceModelProfile(channel, { id: "qwen-image-3.0-pro" }, protocols).protocol).toBe("dashscope-token-plan-image");
        expect(serviceModelProfile(channel, { id: "wan3.0-video" }, protocols).protocol).toBe("dashscope-token-plan-video");
        expect(serviceModelProfile(channel, { id: "qwen-audio-3.0-tts-plus" }, protocols).protocol).toBe("dashscope-token-plan-tts");
    });

    test("刷新模型列表时不会把 token plan 媒体模型改回通用协议", () => {
        const channel = createModelChannel({ id: "tp-catalog", baseUrl: tokenPlanBase, models: ["qwen-image-3.0-pro"] });
        const next = applyFetchedChannelModelCatalog(channel, {
            models: ["qwen-image-3.0-pro"],
            catalog: [{ id: "qwen-image-3.0-pro", modelType: "image", supportedEndpointTypes: ["images.generations"] }],
        });
        expect(next.modelProfiles?.find((item) => item.model === "qwen-image-3.0-pro")?.protocol).toBe("dashscope-token-plan-image");
    });
});
