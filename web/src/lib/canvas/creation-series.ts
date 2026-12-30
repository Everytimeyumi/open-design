import { CanvasNodeType, type CanvasNodeData } from "@/types/canvas";
import type { ReferenceImage } from "@/types/image";

export const dimensions = ["角色", "商品", "场景", "风格", "设计规范", "其他", "样片"] as const;
export type Dimension = typeof dimensions[number];
export type AssetChoice = {
    id: string; name: string; version: string; role: Dimension; image: ReferenceImage;
    required: boolean; shared: boolean;
};
export type Policy = "智能判断" | "保持一致" | "自由探索";
export type Phase = "sample" | "all" | "keep" | "redo";
export type Shot = { id: string; name: string; prompt: string; links: string[]; snapshot: string };
export type Override = Record<string, boolean>;

export function isDraft(n: CanvasNodeData) {
    return n.type === CanvasNodeType.Image && n.metadata?.prompt?.trim() && !n.metadata.content && !n.metadata.storageKey &&
        !n.metadata.taskId && !n.metadata.locked && !n.metadata.fileUpload && n.metadata.status !== "loading";
}

export function revision(n: CanvasNodeData) {
    return JSON.stringify([n.type, n.metadata]);
}

export function versionOf(image: ReferenceImage) {
    const src = image.storageKey || image.dataUrl;
    let hash = 2166136261;
    for (let i = 0; i < src.length; i++) hash = Math.imul(hash ^ src.charCodeAt(i), 16777619);
    return "v" + (hash >>> 0).toString(36);
}

export function consistency(policy: Policy, shots: Shot[]) {
    if (policy !== "智能判断") return policy === "保持一致";
    const text = shots.map(s => s.name + " " + s.prompt).join(" ");
    return !/探索|不同角色|不同形象|多方案|各不相同|variations/i.test(text) &&
        /镜头|分镜|动画|同款|同一|系列|主角|品牌|组件|保持|storyboard|same |consistent/i.test(text);
}

export function selectReferences(shot: Shot, assets: AssetChoice[], limit: number, fixed: boolean, override: Override = {}) {
    const score = (asset: AssetChoice) => {
        if (asset.required) return 100;
        if (override[asset.id] !== undefined) return override[asset.id] ? 90 : 0;
        if (shot.links.includes(asset.id)) {
            const matches = asset.name && shot.prompt.toLowerCase().includes(asset.name.toLowerCase());
            return (matches ? 85 : 80) - shot.links.indexOf(asset.id) / (shot.links.length + 1);
        }
        if (!fixed || !asset.shared) return 0;
        if (asset.name && shot.prompt.toLowerCase().includes(asset.name.toLowerCase())) return 70;
        if (asset.role === "场景") return 20;
        return asset.role === "角色" || asset.role === "商品" ? 60 : 40;
    };
    const ranked = assets.filter(a => score(a)).sort((a, b) => score(b) - score(a));
    const selected = ranked.slice(0, limit);
    const blocked = ranked.filter(a => score(a) >= 90).length > limit;
    return { selected, omitted: assets.filter(a => !selected.includes(a)), blocked };
}

export function submissionIds(phase: Phase, ids: string[], samples: string[]) {
    const picked = new Set(samples);
    return [...new Set(ids)].filter(id => phase === "sample" ? picked.has(id) : phase === "keep" ? !picked.has(id) : true);
}

export function seriesPrompt(shot: Shot, selected: AssetChoice[], fixed: boolean, notes: string) {
    return [shot.prompt, fixed && selected.length ? "按以下参考保持指定特征一致，构图和动作以本镜描述为准。" : "",
        ...selected.map((a, i) => `参考图 ${i + 1} · ${a.role} · ${a.name}`), notes.trim()].filter(Boolean).join("\n");
}
