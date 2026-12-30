import { canvasResourceMentionToken, type CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";
import type { ReferenceImage } from "@/types/image";

/** 仅接管明确的一次生图。无法无损带入的上下文留给原助手。 */
export function quickImage(text: string, refs: CanvasResourceReference[], selected: string[]) {
    const previews: CanvasResourceReference[] = [];
    const images = new Map<string, ReferenceImage>();
    function add(ref?: CanvasResourceReference) {
        if (!ref || ref.kind !== "image" || ref.drawingId || (!ref.storageKey && !ref.previewUrl)) return "";
        const key = canvasResourceMentionToken(ref);
        if (!images.has(key)) {
            previews.push(ref);
            images.set(key, { id: ref.id, name: ref.title, type: "image", storageKey: ref.storageKey,
                dataUrl: ref.storageKey ? "" : (ref.assetId ? ref.previewUrl : ref.text ?? ref.previewUrl) || "" });
        }
        return "参考图" + ([...images.keys()].indexOf(key) + 1);
    }
    let missing = false;
    const prompt = text.replace(/@\[[^\]\n]+\]/g, token => {
        const label = add(refs.find(r => canvasResourceMentionToken(r) === token));
        if (!label) missing = true;
        return label;
    }).trim();
    if (missing || selected.some(id => !add(refs.find(r => !r.assetId && r.nodeId === id)))) return;
    if (!/^(?:(?:请|帮我|给我|麻烦|想要|参考图\d+|[，、\s])*)(?:生成|绘制|画出?|制作|生图)/u.test(prompt) ||
        !/(?:图片|图像|插画|照片|一张图|幅画|生图|图$)/u.test(prompt) ||
        /分镜|系列|多张|多幅|批量|组图|一组|套图|海报|品牌|方案|分析|文案|提示词|步骤|教程|如何|不要|先|再|[?？]|(?:[二两三四五六七八九十2-9]|\d{2,})\s*[张幅组套]/u.test(prompt)) return;
    return { prompt, previews, images: [...images.values()] };
}
