import { createClientId } from "@/lib/client-id";
import { imageMetadata } from "@/lib/canvas/canvas-generation-task-sync";
import { fitNodeSize } from "@/lib/canvas/canvas-node-size";
import { createCanvasNode } from "@/lib/canvas/canvas-project-domain";
import { isDraft, revision } from "@/lib/canvas/creation-series";
import { uploadImage } from "@/services/image-storage";
import { CanvasNodeType, type CanvasNodeData, type CanvasNodeMetadata } from "@/types/canvas";

export type Destination = {
    nodesRef: { current: CanvasNodeData[] };
    setNodes: (nodes: CanvasNodeData[]) => void;
    locate: (ids: string[]) => void;
    view: () => string;
    writable: () => boolean;
};
export type Receipt = NonNullable<CanvasNodeMetadata["seriesResult"]>;

export async function deliver(dest: Destination, id: string, snapshot: string, dataUrl: string, receipt: Receipt, signal: AbortSignal, redo = false) {
    const check = () => {
        signal.throwIfAborted();
        const node = dest.nodesRef.current.find(n => n.id === id);
        if (!dest.writable() || !node || node.metadata?.locked || revision(node) !== snapshot || !(isDraft(node) || (redo && node.metadata?.seriesResult?.sample)))
            throw new Error("目标已变化，未覆盖画布。");
        return node;
    };
    check();
    const image = await uploadImage(dataUrl);
    const target = check();
    const next = dest.nodesRef.current.map(n => n.id === id ? {
        ...n, ...(!n.metadata?.manualSize && fitNodeSize(image.width, image.height, n.width, n.height)),
        metadata: { ...n.metadata, ...imageMetadata(image), seriesResult: receipt },
    } : n);
    if (redo && target.metadata?.seriesResult?.sample) {
        const archive = createCanvasNode(CanvasNodeType.Image, {
            x: target.position.x + target.width * 1.5 + 80, y: target.position.y + target.height / 2,
        }, { ...target.metadata, shotIndex: undefined, workflowKind: undefined });
        next.push({ ...archive, title: (target.title || "分镜") + " · 原样片", width: target.width, height: target.height });
    }
    dest.setNodes(next);
}

export function captureDraft(dest: Destination, id: string, model: string, references: string[]) {
    const target = dest.nodesRef.current.find(n => n.id === id);
    if (!target || !isDraft(target)) return;
    const snapshot = revision(target);
    const view = dest.view();
    return async (png: string, verified: boolean, signal: AbortSignal) => {
        await deliver(dest, id, snapshot, "data:image/png;base64," + png, {
            batch: createClientId(), actor: "画布", model, sample: false, references, verified,
        }, signal);
        if (dest.view() === view && dest.writable()) dest.locate([id]);
    };
}
