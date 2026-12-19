import { imageToDataUrl } from "@/services/image-storage";

export type GeneratedImageLike = {
    dataUrl?: string;
    url?: string;
    storageKey?: string;
    name?: string;
    mimeType?: string;
    width?: number;
    height?: number;
};

/**
 * 取回后端生成结果里的图片 data URL。
 *
 * 后端把结果物化成资源后，result_json 里的图片只带 resourceId（前端合成 storageKey），
 * dataUrl 是空串。早期实现只认 dataUrl，于是资源化的成功任务一律抛「后端任务没有返回图片」，
 * 转角度 / 局部重绘 / 表情编辑都会在生成成功后回填失败。
 */
export async function generatedImageDataUrl(
    image: GeneratedImageLike | undefined,
    dependencies: { resolve?: (storageKey: string) => Promise<string> } = {},
) {
    const direct = image?.dataUrl?.trim();
    if (direct) return direct;
    const storageKey = image?.storageKey?.trim();
    const resolve = dependencies.resolve
        ?? ((key: string) => imageToDataUrl({ storageKey: key, name: image?.name, mimeType: image?.mimeType }));
    const resolved = storageKey ? (await resolve(storageKey))?.trim() : "";
    if (!resolved) throw new Error("后端任务没有返回图片");
    return resolved;
}
