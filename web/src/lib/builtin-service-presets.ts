import type { ModelCapability } from "@/stores/use-config-store";
import type { ModelProtocolDefinition } from "@/lib/model-protocols";
import {
    DEFAULT_BASE_URL as LL2_DEFAULT_BASE_URL,
    LL2_CHANNEL_ID,
    LL2_PRESET_MODELS,
    buildLL2ModelChannel,
    upgradeLL2ModelProfile,
} from "../../../plugin-packages/opendesign-plugin-ll2/client/index.js";
import {
    DEFAULT_BASE_URL as MODELSCOPE_DEFAULT_BASE_URL,
    MODELSCOPE_CHANNEL_ID,
    MODELSCOPE_PRESET_MODELS,
    buildModelScopeModelChannel,
    upgradeModelScopeModelProfile,
} from "../../../plugin-packages/opendesign-plugin-modelscope/client/index.js";

type BuiltinPresetModel = (typeof LL2_PRESET_MODELS)[number] | (typeof MODELSCOPE_PRESET_MODELS)[number];

export type BuiltinModelProfile = {
    model: string;
    displayName?: string;
    capability?: string;
    protocol?: string;
    authType?: string;
    capabilityConfig?: unknown;
};

// 内置插件在设置页里的行为都从这里查表：归属判定、预置模型、协议可用性、
// 新建渠道和旧档案升级。加第三个内置插件时只加一条，不用再改每个调用点。
export type BuiltinPresetPlugin = {
    /** 这个插件的协议都以这些前缀开头。 */
    protocolPrefixes: string[];
    hosts: string[];
    hostSuffixes: string[];
    /** 没有显式声明接口时，按能力给的默认协议。 */
    candidates: Partial<Record<ModelCapability, string>>;
    models: readonly BuiltinPresetModel[];
    /** 用在「已预置 N 款…模型及协议」的说明里。 */
    presetDescription: string;
    /** 服务商或平台简介（可选），展示在连接表单标题下方。 */
    providerIntro?: string;
    /** 插件自己在 manifest 里声明了素材怎么传时，设置页不再显示手填字段。 */
    declaresReferenceMediaTransport: boolean;
    buildChannel: (args: { apiKey: string; baseUrl: string; selectedModels?: string[]; existingChannel?: unknown }) => { models: string[]; modelProfiles: BuiltinModelProfile[] };
    upgradeProfile: <T>(profile: T) => T;
};

/** 没有显式声明接口时按能力补的默认协议；ll2 和 compatible 共用同一组。 */
export const TEXT_AUDIO_CANDIDATES: Partial<Record<ModelCapability, string>> = { text: "chat-completion", audio: "openai-audio" };
export const COMPATIBLE_CANDIDATES: Partial<Record<ModelCapability, string>> = { ...TEXT_AUDIO_CANDIDATES, image: "openai-image" };

export const BUILTIN_PRESETS: Record<string, BuiltinPresetPlugin> = {
    [LL2_CHANNEL_ID]: {
        protocolPrefixes: ["ll2-"],
        hosts: [new URL(LL2_DEFAULT_BASE_URL).hostname],
        hostSuffixes: [".ll2.cn"],
        candidates: COMPATIBLE_CANDIDATES,
        models: LL2_PRESET_MODELS,
        presetDescription: "文本、视频与超分",
        declaresReferenceMediaTransport: false,
        buildChannel: (args) => buildLL2ModelChannel({ apiKey: args.apiKey, baseUrl: args.baseUrl, selectedModels: args.selectedModels }),
        upgradeProfile: (profile) => upgradeLL2ModelProfile(profile),
    },
    [MODELSCOPE_CHANNEL_ID]: {
        protocolPrefixes: ["modelscope-"],
        hosts: [new URL(MODELSCOPE_DEFAULT_BASE_URL).hostname],
        hostSuffixes: [".modelscope.cn"],
        candidates: { text: "chat-completion", image: "modelscope-image", video: "modelscope-video", audio: "modelscope-audio" },
        models: MODELSCOPE_PRESET_MODELS,
        presetDescription: "异步生图、生视频、生成音乐与文本/视觉",
        declaresReferenceMediaTransport: false,
        buildChannel: (args) => buildModelScopeModelChannel({ apiKey: args.apiKey, baseUrl: args.baseUrl, selectedModels: args.selectedModels }),
        upgradeProfile: (profile) => upgradeModelScopeModelProfile(profile),
    },
};

export function builtinPreset(id: string): BuiltinPresetPlugin | undefined {
    return BUILTIN_PRESETS[id];
}

/** 按协议反查它属于哪个内置插件。 */
export function builtinPresetForProtocol(protocol?: string): BuiltinPresetPlugin | undefined {
    if (!protocol) return undefined;
    return Object.values(BUILTIN_PRESETS).find((plugin) => plugin.protocolPrefixes.some((prefix) => protocol.startsWith(prefix)));
}

/** 把旧档案依次交给每个内置插件升级；不属于自己的档案原样返回。 */
export function upgradeBuiltinModelProfile<T>(profile: T): T {
    return Object.values(BUILTIN_PRESETS).reduce((next, plugin) => plugin.upgradeProfile(next), profile);
}

/** 插件声明的协议是否都已经加载；没加载时不让「一键保存并启用」。 */
export function builtinProtocolsAvailable(id: string, protocols: ModelProtocolDefinition[]): boolean {
    const models = builtinPreset(id)?.models;
    if (!models) return true;
    return models.every((item) =>
        protocols.some((protocol) => protocol.value === item.protocol && protocol.capability === item.capability && protocol.enabled !== false),
    );
}
