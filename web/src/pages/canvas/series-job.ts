import { failureMessage } from "@/components/creation-image-dialog";
import { generatedImageDataUrl } from "@/lib/canvas/canvas-generated-image";
import { buildGenerationConfig, runBackendCanvasGenerationTask } from "@/lib/canvas/canvas-project-generation";
import { revision, type AssetChoice, type Shot } from "@/lib/canvas/creation-series";
import { isCodexModel } from "@/lib/creation-models";
import { getTransportFailureKind } from "@/services/api/request";
import { encodeReferences, requestCodexImage } from "@/services/codex-image";
import { ReferenceErrorMessage } from "@/services/codex-reference";
import type { AiConfig } from "@/stores/use-config-store";
import { deliver, type Destination, type Receipt } from "./series-output";

export type Job = {
    shot: Shot; prompt: string; refs: AssetChoice[]; receipt: Receipt; redo: boolean;
    state: "待提交" | "提交中" | "已受理" | "待核对" | "已回填" | "失败" | "回执未知";
    preview?: string; reason?: string;
};

export async function runSeriesJob(projectId: string, job: Job, config: AiConfig, dest: Destination,
    signal: AbortSignal, update: (patch: Partial<Job>) => void) {
    const { shot, refs, prompt, receipt } = job;
    const { model } = receipt;
    const codex = isCodexModel(model);
    const check = () => {
        signal.throwIfAborted();
        const target = dest.nodesRef.current.find(n => n.id === shot.id);
        if (!dest.writable() || !target || revision(target) !== shot.snapshot)
            throw new ReferenceErrorMessage("目标已变化，请重新核对。");
        return target;
    };
    let preview = "";
    let verified = false;
    let accepted = false;
    try {
        const target = check();
        const images = refs.map(a => a.image);
        update({ state: "提交中", reason: undefined });
        if (codex) {
            const sources = await encodeReferences(images, signal);
            check();
            const data = await requestCodexImage(projectId, model, prompt, sources, signal);
            preview = "data:image/png;base64," + data.png;
            verified = data.verified;
        } else {
            const options = buildGenerationConfig(config, { ...target, metadata: { ...target.metadata, model, count: 1 } }, "image",
                { capability: "image", input: { textCount: 1, imageCount: images.length, videoCount: 0, audioCount: 0, characterCount: 0 } });
            if (options.model !== model || Number(options.count) > 1)
                throw new ReferenceErrorMessage("该模型或输出数量与确认不符，请重新选择。");
            const output = await runBackendCanvasGenerationTask({
                projectId, nodeId: shot.id, mode: "image", prompt, config: { ...options, count: "1" }, referenceImages: images, signal,
                metadata: { seriesBatch: receipt.batch }, onTaskCreated: () => { accepted = true; update({ state: "已受理" }); },
            });
            if (output.images?.length !== 1) throw new ReferenceErrorMessage("结果数量异常，请到任务中心核对。");
            preview = await generatedImageDataUrl(output.images[0]);
            verified = true;
        }
        if (!verified) {
            update({ state: "待核对", preview, reason: "没有参考图来源回执，请对照原图后确认。" });
            return "preview";
        }
        await deliver(dest, shot.id, shot.snapshot, preview, { ...receipt, verified }, signal, job.redo);
        update({ state: "已回填", receipt: { ...receipt, verified } });
        return "done";
    } catch (error) {
        if (signal.aborted) return "stop";
        if (preview) {
            update({ state: "待核对", preview, receipt: { ...receipt, verified }, reason: "目标已变更或保存失败，未覆盖画布。" });
            return "preview";
        }
        const unknown = getTransportFailureKind(error) || accepted;
        update({ state: unknown ? "回执未知" : "失败", reason: unknown ? "请先核对任务中心，避免重复生成。" :
            error instanceof ReferenceErrorMessage ? error.message : codex ? failureMessage(error) : "提交失败，请检查模型设置和任务中心。" });
        return "stop";
    }
}
