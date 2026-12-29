import { createContext, useContext } from "react";
import { ReferencePreview } from "@/components/canvas/canvas-resource-mention-menu";
import type { CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";

export const AssistantReferences = createContext<{ items: Map<string, CanvasResourceReference>; locate: (ids: string[]) => void } | null>(null);

export function AssistantReference({ token, label }: { token: string; label: string }) {
    const context = useContext(AssistantReferences);
    const ref = context?.items.get(token);
    if (!ref) return <span className="canvas-assistant-mention">@{label}{context && /^@\[(node|asset):/.test(token) && "（不可用）"}</span>;
    const content = <><ReferencePreview reference={ref} />@{label}</>;
    return ref.nodeId ? <button type="button" className="canvas-assistant-mention" title={"定位到 " + label}
        onClick={() => context?.locate([ref.nodeId])}>{content}</button> : <span className="canvas-assistant-mention">{content}</span>;
}
