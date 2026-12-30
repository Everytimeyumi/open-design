export { isCodexModel } from "@/services/api/agent-chat-request";
import type { ModelInputSummary } from "./model-selection";
import { assistantModelOptions } from "./assistant-model";
import { channelHasGenerationCredential, modelDisplayName, modelOptionName, resolveModelChannel, selectableModelsByCapability, type AiConfig } from "@/stores/use-config-store";

export type Inventory = { connected: boolean; models?: { model: string; efforts: string[]; speeds?: string[]; imageInput: boolean }[];
    windows?: { usedPercent: number; windowDurationMins?: number; resetsAt?: number }[] };
export type CreationChoice = { value: string; label: string; channel: string; disabled?: boolean; title: string };
export type CreationKind = "assistant" | "image";

/** 图片入口代表引擎内置生图工具，底层模型可选，不以图片输入标识推断生成能力。 */
export function creationModels(config: AiConfig, inventory: Inventory | undefined, kind: CreationKind, selected = ""): CreationChoice[] {
    const options: CreationChoice[] = [];
    const exhausted = inventory?.windows?.some(w => w.usedPercent >= 100);
    const models = inventory?.connected ? inventory.models || [] : [];
    // Codex 生图是一个工具。相同能力只列一次，不把每个对话模型宣传成独立图片模型。
    const engine = models.find(m => "codex:" + m.model === selected) || models[0];
    const entries = kind === "image" && engine ? [engine] : models;
    for (const item of entries) {
        const value = "codex:" + item.model;
        if (options.some(x => x.value === value)) continue;
        const label = (kind === "image" ? "Codex Image · " : "") + item.model;
        options.push({ value, label, channel: "OpenAI Codex · 授权登录", disabled: exhausted,
            title: exhausted ? "套餐额度已用完" : label + " · 使用套餐额度，提交时检查权限" });
    }
    const api = kind === "assistant" ? assistantModelOptions(config) : selectableModelsByCapability(config, kind);
    for (const value of new Set(api)) {
        const channel = resolveModelChannel(config, value);
        if (channel.enabled === false) continue;
        const ready = channelHasGenerationCredential(channel, modelOptionName(value));
        const label = modelDisplayName(config, value);
        options.push({ value, label, channel: (channel.name || channel.id) + " · API", disabled: !ready,
            title: ready ? label + " · " + channel.name : "请先配置渠道密钥" });
    }
    return options;
}


/** 画布预检把用户输入的提示词也计作一份文本。只有额外的内容才是引用。 */
export const CODEX_REFERENCE_LIMIT = 8;
export function codexImageInputError(input?: ModelInputSummary, hasPrompt = true, imageInput = false, limit = 1) {
    if (!input) return "";
    if (input.imageCount > limit) return `最多发送 ${limit} 张，请在系列创作中筛选参考图。`;
    if (input.imageCount && !imageInput) return "当前执行模型未确认支持图片输入，请切换模型。";
    const refs = input.videoCount + input.audioCount + input.characterCount;
    return refs > 0 || input.textCount > Number(hasPrompt)
        ? "Codex 图片工具不支持额外文字、角色、音频或视频引用，请移除引用或选择其他模型。" : "";
}
