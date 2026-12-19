import { http } from "./request";
import type { GenerationTask } from "./task-center";

/** 处理类模型条目：渠道 + 模型。超分不再绑定官方算力，模型来自用户自己的渠道。 */
export type UpscaleModelEntry = {
    channelId: string;
    channelName: string;
    model: string;
    protocol: string;
    mediaType: "image" | "video";
    available: boolean;
};
export type UpscaleParams = {
    resourceId: string;
    channelId: string;
    model: string;
    scale: number;
    /** 上游只能读公开链接时使用；本地图片可省略（后端会内联素材）。 */
    sourceUrl?: string;
    outputFormat?: string;
};
export type UpscaleCapabilities = {
    models: UpscaleModelEntry[];
    cloudProcessing: boolean;
    maxVideoDurationMs: number;
};
/** 费用预估已下线：处理渠道由用户自己付费，这里只报尺寸。 */
export type UpscaleEstimate = {
    mediaType: "image" | "video";
    source: { width: number; height: number; durationMs?: number };
    output: { width: number; height: number; durationMs?: number };
    cloudProcessing: boolean;
};
export const UPSCALE_CAPABILITIES_TIMEOUT_MS = 8_000;
export const UPSCALE_ESTIMATE_TIMEOUT_MS = 120_000;
export const UPSCALE_CREATE_TIMEOUT_MS = 30_000;
export const UPSCALE_RECOVER_TIMEOUT_MS = 60_000;

export const getUpscaleCapabilities = (signal?: AbortSignal) => http.get<UpscaleCapabilities>("/media-upscale/capabilities", { timeout: UPSCALE_CAPABILITIES_TIMEOUT_MS, signal });
export const estimateUpscale = (params: UpscaleParams) => http.post<UpscaleEstimate>("/media-upscale/estimate", params, { timeout: UPSCALE_ESTIMATE_TIMEOUT_MS });
export function createUpscaleTask(params: UpscaleParams & { clientOperationId: string; projectId: string; nodeId: string }) {
    return http.post<GenerationTask>("/media-upscale/tasks", params, { timeout: UPSCALE_CREATE_TIMEOUT_MS }).then(task => {
        window.dispatchEvent(new CustomEvent("canvas:task-created", { detail: { task } }));
        return task;
    });
}
export function recoverUpscaleTask(taskId: string) {
    return http.post<GenerationTask>(`/media-upscale/tasks/${encodeURIComponent(taskId)}/recover`, {}, { timeout: UPSCALE_RECOVER_TIMEOUT_MS }).then(task => {
        if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent("canvas:task-updated", { detail: { task } }));
        return task;
    });
}
export function validUpscaleScale(scale: number, fixedScale?: number) {
    return Number.isInteger(scale) && scale >= 1 && scale <= 4 && (!fixedScale || scale === fixedScale);
}
export function upscaleModelsForMedia(capabilities: UpscaleCapabilities | undefined, mediaType: "image" | "video") {
    return (capabilities?.models || []).filter((item) => item.mediaType === mediaType);
}
/** 下拉项的稳定标识：同一渠道下可能有多个模型。 */
export function upscaleModelOptionValue(channelId: string, model: string) {
    return `${channelId}::${model}`;
}
export function resolveUpscaleModelEntry(capabilities: UpscaleCapabilities | undefined, mediaType: "image" | "video", selected: { channelId: string; model: string }) {
    const options = upscaleModelsForMedia(capabilities, mediaType);
    return options.find((item) => item.channelId === selected.channelId && item.model === selected.model) || options[0];
}
export function isUpscaleModelSelectionAvailable(capabilities: UpscaleCapabilities | undefined, mediaType: "image" | "video", selected: { channelId: string; model: string }) {
    return Boolean(resolveUpscaleModelEntry(capabilities, mediaType, selected));
}
