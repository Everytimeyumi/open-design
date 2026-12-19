import { canvasResourceDisplayName, canvasResourceMentionToken, type CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";
import type { Asset } from "@/stores/use-asset-store";
import type { CanvasNodeData } from "@/types/canvas";

/**
 * 用户消息里的 @ 引用记号（@[node:…] 等）只是给后端与模型的机器写法，直接显示就是一段乱码。
 * 这里把记号换成可读名字：先按画布节点、素材库与当前 @ 菜单的引用取真实名字，
 * 取不到时退回到按种类给出的通用称呼，绝不把原始记号露给用户。
 */
export type AssistantMentionPart = { type: "text"; text: string } | { type: "mention"; text: string; token: string };

const MENTION_TOKEN_SOURCE = String.raw`@\[([a-zA-Z-]+):([^\]\n]+)\]`;

const FALLBACK_LABELS: Record<string, string> = {
    node: "节点",
    asset: "素材",
    skill: "技能",
    task: "任务",
    file: "文件",
    memory: "记忆",
    attachment: "附件",
    "legacy-slot": "素材",
};

const EMPTY_LABELS: ReadonlyMap<string, string> = new Map();

export function buildAssistantMentionLabels(
    references: CanvasResourceReference[],
    nodes: CanvasNodeData[] = [],
    assets: Asset[] = [],
): ReadonlyMap<string, string> {
    const labels = new Map<string, string>();
    for (const node of nodes) {
        const title = node.title?.trim();
        if (!title) continue;
        labels.set(`node:${node.id}`, title);
        labels.set(`legacy-slot:${node.id}`, title);
    }
    for (const asset of assets) {
        const title = asset.title?.trim();
        if (title) labels.set(`asset:${asset.id}`, title);
    }
    for (const reference of references) {
        const name = canvasResourceDisplayName(reference);
        if (!name) continue;
        const match = new RegExp(MENTION_TOKEN_SOURCE).exec(canvasResourceMentionToken(reference));
        if (match) labels.set(`${match[1].toLowerCase()}:${match[2]}`, name);
    }
    return labels.size ? labels : EMPTY_LABELS;
}

export function splitAssistantMentionText(text: string, labels: ReadonlyMap<string, string> = EMPTY_LABELS): AssistantMentionPart[] {
    if (!text) return [];
    if (!text.includes("@[")) return [{ type: "text", text }];
    const parts: AssistantMentionPart[] = [];
    let cursor = 0;
    for (const match of text.matchAll(new RegExp(MENTION_TOKEN_SOURCE, "g"))) {
        const start = match.index ?? 0;
        if (start > cursor) parts.push({ type: "text", text: text.slice(cursor, start) });
        const kind = match[1].toLowerCase();
        parts.push({ type: "mention", text: labels.get(`${kind}:${match[2]}`) || FALLBACK_LABELS[kind] || kind, token: match[0] });
        cursor = start + match[0].length;
    }
    if (cursor < text.length) parts.push({ type: "text", text: text.slice(cursor) });
    return parts;
}
