import { describe, expect, test } from "bun:test";

import { audioSpeechProfile, normalizeAudioFormatValue, normalizeAudioVoiceValue, resolveAudioSpeechSettings } from "@/lib/audio-generation";
import { modelProtocolCapability } from "@/lib/model-protocols";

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
