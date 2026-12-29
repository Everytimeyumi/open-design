import { useState } from "react";
import { resolveAssistantModel } from "@/lib/assistant-model";
import { creationModels, isCodexModel } from "@/lib/creation-models";
import { useCodexDefault, useInventory } from "@/services/creation-inventory";
import { useEffectiveConfig } from "@/stores/use-config-store";
import type { CanvasAssistantController } from "./use-canvas-assistant";

/** 显式选择只作用于当前助手会话。发送后以服务端逐轮记录作为恢复依据。 */
export function useAssistantChoice(assistant: CanvasAssistantController, enabled: boolean) {
    const config = useEffectiveConfig();
    const { inventory } = useInventory(enabled);
    const preferred = useCodexDefault("assistant");
    const [overrides, setOverrides] = useState<Record<string, string>>({});
    const key = JSON.stringify([assistant.canvasId, assistant.sessionId, assistant.agentId]);
    const last = assistant.turns.findLast(t => t.agentId === assistant.agentId && !!t.selectedModel);
    const selected = enabled ? overrides[key] || last?.selectedModel || assistant.selectedAgent?.modelKey ||
        preferred || config.assistantModel || resolveAssistantModel(config) : "";
    const item = enabled && selected ? creationModels(config, inventory, "assistant").find(m => m.value === selected) : undefined;
    function check() {
        if (!enabled) return true;
        if (selected && (!item || item.disabled)) return false;
        const previous = assistant.turns.findLast(t => t.agentId === assistant.agentId && !t.error && t.reply);
        if (selected && previous && previous.selectedModel !== selected) {
            return window.confirm("切换到 " + item?.channel + " 后，将发送本次消息和此助手的历史上下文。是否继续？");
        }
        return true;
    }
    return { selected, codex: isCodexModel(selected), check,
        unavailable: Boolean(selected && (!item || item.disabled)),
        change: (value: string) => setOverrides(old => ({ ...old, [key]: value })) };
}
