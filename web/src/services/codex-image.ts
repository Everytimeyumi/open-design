import { withAssistantUiSession } from "./api/agent-assistant";
import { http } from "./api/request";
import { encodeCodexReference, ReferenceErrorMessage } from "./codex-reference";
import type { ReferenceImage } from "@/types/image";
import { CODEX_REFERENCE_LIMIT } from "@/lib/creation-models";

export async function encodeReferences(images: ReferenceImage[], signal: AbortSignal) {
    if (images.length > CODEX_REFERENCE_LIMIT) throw new ReferenceErrorMessage("参考图过多，请在系列创作中调整。");
    const sources: string[] = [];
    let total = 0;
    for (const image of images) {
        signal.throwIfAborted();
        const png = await encodeCodexReference(image);
        total += png.length;
        if (total > 8 * 1024 * 1024) throw new ReferenceErrorMessage("参考图转为 PNG 后合计超过 6 MiB，请缩小图片或减少引用。");
        sources.push(png);
    }
    return sources;
}

export async function requestCodexImage(canvasId: string, model: string, prompt: string, sources: string[], signal: AbortSignal) {
    signal.throwIfAborted();
    const input = sources.length > 1 ? { sources } : sources.length ? { source: sources[0] } : {};
    const data = await withAssistantUiSession(options => http.post<{ png: string; verified: boolean }>(
        "/assistant/codex/image", { canvasId, agentId: "director", confirmed: true, model: model.slice(6), effort: "",
            message: prompt.trim(), selectedIds: [], ...input }, { ...options, signal }), 500000);
    signal.throwIfAborted();
    if (!data?.png || (data.verified !== true && !(sources.length && data.verified === false))) throw new Error();
    return data;
}
