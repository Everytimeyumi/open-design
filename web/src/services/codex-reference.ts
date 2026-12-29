import type { ReferenceImage } from "@/types/image";
import { resolveImageUrl } from "./image-storage";

export class ReferenceErrorMessage extends Error {}

/** 仅读取画布的本地原图，不将资源地址、缩略图或远端链接交给执行模型。 */
export async function encodeCodexReference(image: ReferenceImage) {
    if (image.source) throw new ReferenceErrorMessage("请先将绘图或调色结果保存为图片。");
    const url = await resolveImageUrl(image.storageKey, image.dataUrl, { renderable: true });
    if (!/^(blob:|data:image\/(png|jpeg|webp|avif);base64,)/i.test(url)) {
        throw new ReferenceErrorMessage("无法读取本地原图，请先将图片导入画布。");
    }
    const img = new Image();
    img.src = url;
    await img.decode();
    const canvas = document.createElement("canvas");
    if (!img.naturalWidth || !img.naturalHeight || img.naturalWidth * img.naturalHeight > 32000000)
        throw new ReferenceErrorMessage("参考图超过 3200 万像素，请先调整尺寸。");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new ReferenceErrorMessage("无法读取参考图。");
    ctx.drawImage(img, 0, 0);
    const source = canvas.toDataURL("image/png").split(",")[1];
    if (!source || source.length > 8 * 1024 * 1024) throw new ReferenceErrorMessage("参考图转为 PNG 后超过 6 MiB，请先调整尺寸。");
    return source;
}

/** 冻结提交时的选区。远端仅收到原图和区域说明，返回后在本机用画笔透明度限制写入。 */
export function maskEditPlan(selection: HTMLCanvasElement) {
    const { width, height } = selection;
    const pixels = selection.getContext("2d")!.getImageData(0, 0, width, height).data;
    let left = width, top = height, right = 0, bottom = 0;
    for (let i = 0; i < width * height; i++) {
        if (!pixels[i * 4 + 3]) continue;
        const x = i % width, y = Math.floor(i / width);
        left = Math.min(left, x); right = Math.max(right, x + 1);
        top = Math.min(top, y); bottom = Math.max(bottom, y + 1);
    }
    if (left >= right) throw new ReferenceErrorMessage("请先涂抹局部区域");
    const mask = selection.toDataURL();
    const percent = (n: number) => (n * 100).toFixed(1) + "%";
    return {
        instruction: `保持构图和比例，只编辑距左 ${percent(left/width)} 至 ${percent(right/width)}、距顶 ${percent(top/height)} 至 ${percent(bottom/height)} 范围内的目标。`,
        async compose(original: string, generated: string) {
            const [base, result, alpha] = await Promise.all([original, generated, mask].map(async url => {
                const image = new Image();
                image.src = url;
                await image.decode();
                return image;
            }));
            const canvas = document.createElement("canvas");
            canvas.width = base.naturalWidth;
            canvas.height = base.naturalHeight;
            const ctx = canvas.getContext("2d")!;
            ctx.drawImage(result, 0, 0, canvas.width, canvas.height);
            ctx.globalCompositeOperation = "destination-in";
            ctx.imageSmoothingEnabled = false;
            ctx.drawImage(alpha, 0, 0, canvas.width, canvas.height);
            ctx.globalCompositeOperation = "destination-over";
            ctx.drawImage(base, 0, 0);
            return canvas.toDataURL();
        },
    };
}
