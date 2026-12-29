import { GenerationDialog } from "./generation-dialog";
import { ImageTargetPicker, defaultTarget, targetPrompt } from "./image-target";
import { ReferencePreview } from "./canvas/canvas-resource-mention-menu";
import { modelCompatibilityError } from "@/lib/model-selection";
import { canvasResourceMentionToken, type CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";
import { Button, Input } from "antd";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { CODEX_REFERENCE_LIMIT, codexImageInputError, creationModels, isCodexModel } from "@/lib/creation-models";
import { withAssistantUiSession } from "@/services/api/agent-assistant";
import { ApiError, getTransportFailureKind, http } from "@/services/api/request";
import { useCodexDefault, useInventory } from "@/services/creation-inventory";
import { useEffectiveConfig } from "@/stores/use-config-store";
import { CreationModelSelect } from "./creation-model-select";

import { encodeReferences, requestCodexImage } from "@/services/codex-image";
import { ReferenceErrorMessage } from "@/services/codex-reference";
import { versionOf } from "@/lib/canvas/creation-series";
import type { ReferenceImage } from "@/types/image";

type Draft = { submitted?: () => void; images?: ReferenceImage[]; previews?: CanvasResourceReference[]; prompt: string; model?: string; chat?: string };
type Props = {
    canvasId: string; disabled: boolean; children: ReactNode;
    capture?: (id: string, model: string, refs: string[]) => ((png: string, verified: boolean, signal: AbortSignal) => Promise<void>) | undefined;
    insert: (files: File[]) => Promise<boolean>;
    submit: (model: string, prompt: string, refs?: ReferenceImage[]) => Promise<void>;
    manage: () => void;
};
const ImageContext = createContext<((draft: Draft) => void) | undefined>(undefined);
export const useImageCreation = () => useContext(ImageContext);

const AssistantCard = createContext<ReactNode>(null);
export const AssistantImageCard = () => useContext(AssistantCard);
const NodeTask = createContext<ReturnType<typeof useImageTask> | null>(null);
export const useNodeImageTask = () => useContext(NodeTask);

/** 节点切换时保留本画布的预览，切换画布或进入只读时终止等待。 */
export function ImageCreationProvider(props: Props) {
    const [draft, edit] = useState<Draft>();
    const task = useImageTask(props);
    useEffect(() => { if (props.disabled) edit(undefined); }, [props.disabled]);
    const card = draft && !props.disabled && <ImageCard {...props} draft={draft} close={() => edit(undefined)} />;
    return <ImageContext.Provider value={props.disabled || draft ? undefined : edit}>
        <NodeTask.Provider value={props.disabled ? null : task}>
            <AssistantCard.Provider value={card}>{props.children}</AssistantCard.Provider>
        </NodeTask.Provider>
    </ImageContext.Provider>;
}

export function failureMessage(error: unknown) {
    if (error instanceof ApiError) {
        if (error.status === 409 || error.code === 409) return "Codex 正忙，请在当前任务结束后再试。";
        if (error.reason === "invalid_input") return "生图参数无效，请检查模型和提示词。";
        if (error.reason === "model_unavailable") return "模型不可用，请刷新 Codex 模型列表。";
        if (error.reason === "not_connected") return "请先在设置中连接 Codex。";
        if (error.reason === "usage_unavailable" || error.reason === "usage_unknown") return "无法确认可用套餐额度，请在设置中查看 Codex 用量。";
        if (error.reason === "no_image") return "Codex 完成了本轮，但没有返回图片。";
        if (error.reason === "unsafe_thread") return "未能确认 Codex 会话的模型或只读权限，已在生成前停止。请检查后端与 Codex 版本。";
        if (error.reason === "image_quota") return "Codex 图片额度已达上限，请等额度恢复后再试。";
        if (error.reason === "image_connection") return "Codex 与图片服务的连接中断，请检查网络后再试。";
        if (error.reason === "image_turn_failed") return "Codex 未完成本次生成，请检查服务状态或调整提示词。";
        if (error.reason === "invalid_image") return "Codex 返回的图片格式或来源不符合要求，已保留原图。";
        if (error.reason === "invalid_reference") return "Codex 无法读取参考图，请重新导入原图。";
        if (error.reason === "unexpected_item") return "Codex 返回了预期之外的操作或多张图片，已停止处理。";
        if (error.reason === "rpc_failed" || error.reason === "invalid_response") return "本机 Codex 进程未正确响应，请检查 Codex 版本。";
        if (error.reason === "codex_unavailable") return "本机 Codex 服务不可用或等待超时，请检查连接。";
        if (error.status === 413 || error.code === 413) return "参考图过大，请先缩小图片。";
        if (getTransportFailureKind(error)) return "等待后端响应超时或连接中断，请先检查任务状态，避免重复提交。";
    }
    return "未取得可核验的图片，未插入画布或切换渠道。";
}

function useImageTask({ canvasId, insert, submit, disabled, capture }: Props, dismiss?: () => void, submitted?: () => void) {
    const [nodeId, setNodeId] = useState("");
    const [busy, wait] = useState(false);
    const [saving, save] = useState(false);
    const [error, notify] = useState("");
    const [unverified, flag] = useState(false);
    const [reply, setReply] = useState("");
    const [dimensions, measure] = useState("");
    const [png, show] = useState("");
    const active = useRef<AbortController | null>(null);
    const destination = useRef<ReturnType<NonNullable<Props["capture"]>>>(undefined);
    const reset = useCallback(() => {
        destination.current = undefined;
        active.current?.abort();
        active.current = null;
        wait(false);
        save(false);
        notify("");
        show(""); measure("");
        setReply("");
        flag(false);
        setNodeId("");
    }, []);
    function close() {
        reset();
        dismiss?.();
    }
    useEffect(() => () => active.current?.abort(), []);
    useEffect(() => { if (disabled) reset(); }, [disabled, reset]);
    const { inventory } = useInventory(false);
    async function generate(model: string, prompt: string, id = "", reference?: ReferenceImage | ReferenceImage[], compose?: (original: string, result: string) => Promise<string>, vision = false) {
        if (disabled || !prompt.trim() || active.current || saving || png || reply) return;
        const codex = isCodexModel(model);
        setNodeId(id);
        if (codex && prompt.trim().length > 8000) {
            notify("请将提示词缩短至 8000 字以内。");
            return;
        }
        if (codex && (!inventory?.connected || !inventory.models?.some(m => "codex:" + m.model === model))) {
            notify("请刷新 Codex 模型列表，确认所选模型可用。");
            return;
        }
        if (codex && inventory?.windows?.some(w => w.usedPercent >= 100)) {
            notify("套餐额度已用完。");
            return;
        }
        const task = new AbortController();
        active.current = task;
        wait(true);
        notify("");
        try {
            if (!codex) {
                await submit(model, prompt.trim(), Array.isArray(reference) ? reference : undefined);
                if (!task.signal.aborted) submitted?.();
                if (!task.signal.aborted) close();
                return;
            }
            if (reference && !inventory?.models?.some(m => "codex:" + m.model === model && m.imageInput))
                throw new ReferenceErrorMessage("当前执行模型不支持图片输入。");
            const images = Array.isArray(reference) ? reference : reference ? [reference] : [];
            if ((vision || compose) && images.length !== 1) throw new ReferenceErrorMessage("该工具需要一张原图。");
            destination.current = id && !compose && !vision ? capture?.(id, model, images.map(i => i.id + "@" + versionOf(i))) : undefined;
            const sources = await encodeReferences(images, task.signal);
            const source = sources[0];
            if (task.signal.aborted) return;
            if (vision) {
                if (!source) throw new ReferenceErrorMessage("反推需要一张原图。");
                const result = await withAssistantUiSession(options => http.post<{ text: string }>(
                    "/assistant/codex/chat", { canvasId, agentId: "director", model: model.slice(6), effort: "",
                        message: prompt.trim(), selectedIds: [], source }, { ...options, signal: task.signal }), 500000);
                if (!result?.text?.trim()) throw new ReferenceErrorMessage("未收到反推结果。");
                if (!task.signal.aborted) setReply(result.text);
                return;
            }
            const data = await requestCodexImage(canvasId, model, prompt, sources, task.signal);
            if (compose && !data.verified) throw new ReferenceErrorMessage("未能核验选区原图，无法合成，已保留原图。");
            flag(data.verified !== true);
            const output = compose ? (await compose("data:image/png;base64," + source, "data:image/png;base64," + data.png)).split(",")[1] : data.png;
            if (!output) throw new Error();
            if (data.verified && destination.current) {
                try {
                    await destination.current(output, true, task.signal);
                    if (!task.signal.aborted) close();
                    return;
                } catch {
                    if (!task.signal.aborted) notify("未能回填目标，已保留预览。");
                }
            }
            if (!task.signal.aborted) { show(output); submitted?.(); }
        } catch (err) {
            if (!task.signal.aborted) notify(err instanceof ReferenceErrorMessage ? err.message : codex ? failureMessage(err) : "未确认提交结果，请先检查画布和任务中心。");
        } finally {
            if (active.current === task) { active.current = null; wait(false); }
        }
    }
    async function add(fill = false) {
        if (!png || saving || active.current) return;
        const controller = new AbortController();
        active.current = controller;
        save(true);
        try {
            const file = new File([Uint8Array.from(atob(png), c => c.charCodeAt(0))], "codex.png", { type: "image/png" });
            const decoded = await createImageBitmap(file);
            decoded.close();
            if (controller.signal.aborted) return;
            if (fill && destination.current) await destination.current(png, !unverified, controller.signal);
            else if (!await insert([file])) throw new Error();
            if (!controller.signal.aborted) close();
        } catch { if (!controller.signal.aborted) notify("插入未完成，请检查画布。预览已保留。"); }
        finally { if (active.current === controller) { active.current = null; save(false); } }
    }
    const result = <>
        {error && <p className="text-xs" role="alert">{error}</p>}
        {busy && <p className="text-xs" role="status">{nodeId ? "生成中，停止等待仍可能消耗套餐额度。" : "正在提交…"}</p>}
        {reply && <Input.TextArea readOnly value={reply} autoSize={{ maxRows: 6 }} />}
        {unverified && <p role="alert">未能核验参考图来源，请对照原图检查后再手动插入。</p>}
        {png && <img onLoad={e => measure(e.currentTarget.naturalWidth + " × " + e.currentTarget.naturalHeight)} alt="Codex 生成预览" className="max-h-40 w-full object-contain" src={"data:image/png;base64," + png} />}
        {png && dimensions && <p>实际尺寸 · {dimensions} px</p>}
    </>;
    const actions = <>
        <Button size="small" disabled={saving} onClick={close}>{busy ? "停止等待" : "关闭"}</Button>
        {png && destination.current && <Button size="small" type="primary" loading={saving} onClick={() => void add(true)}>确认回填原节点</Button>}
        {png && <Button size="small" type={destination.current ? "default" : "primary"} loading={saving} onClick={() => void add()}>作为新节点插入画布</Button>}
    </>;
    return { nodeId, busy, png, reply, close, result, actions, generate, clearError: () => notify("") };
}

function ImageCard({ draft, close, ...props }: Props & { draft: Draft; close: () => void }) {
    const config = useEffectiveConfig();
    const preferred = useCodexDefault("image");
    const { inventory } = useInventory();
    const [model, select] = useState(draft.model || preferred || config.imageModel ||
        (isCodexModel(draft.chat) ? draft.chat : "") || "");
    const [prompt, write] = useState(draft.prompt);
    const current = creationModels(config, inventory, "image", model).find(c => c.value === model && !c.disabled);
    const codex = isCodexModel(model);
    const { busy, png, result, actions, generate, clearError } = useImageTask(props, close, draft.submitted);
    const [target, change] = useState(defaultTarget);
    const instruction = codex ? targetPrompt(prompt, target) : prompt;
    const hasImages = !!draft.images?.length;
    const requirements = { capability: "image" as const, input: { imageCount: draft.images?.length || 0,
        textCount: 1, audioCount: 0, videoCount: 0, characterCount: 0 } };
    const unsupported = !hasImages ? "" : codex ? codexImageInputError(requirements.input, true,
        inventory?.models?.find(m => "codex:" + m.model === model)?.imageInput, CODEX_REFERENCE_LIMIT)
        : modelCompatibilityError(config, model, requirements);
    // API 渠道走画布已有引用解析和模型检查；提示词编辑不能隐式引入未确认的引用。
    const bound = !codex && hasImages ? draft.previews!.map(canvasResourceMentionToken).join(" ") + " " + instruction : instruction;
    if (busy) return <GenerationDialog open busy close={close}><section aria-label="生成图片">{result}{codex && actions}</section></GenerationDialog>;
    const tooLong = codex && instruction.trim().length > 8000;
    return <GenerationDialog open close={close}><section aria-label="生成图片" className="flex flex-col gap-3 text-sm"
        onKeyDown={e => {
            if (e.key === "Escape" && !busy && !e.defaultPrevented) { e.stopPropagation(); close(); }
        }}>
        <CreationModelSelect kind="image" requirements={hasImages ? requirements : undefined} compact className="w-full" value={model} onChange={key => { select(key); clearError(); }}
            disabled={busy || !!png} onManage={props.manage} />
        {!png && <Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} variant="borderless" aria-label="生图提示词" placeholder="描述要生成的图片" value={prompt}
            disabled={busy} onChange={e => { write(e.target.value); clearError(); }} />}
        {codex && !png && <ImageTargetPicker value={target} change={change} />}
        {draft.previews?.map((ref, i) => <span key={ref.id}><ReferencePreview reference={ref} /> 参考图{i + 1} · {ref.title}</span>)}
        {unsupported && <p role="alert">{unsupported}</p>}
        <p className="canvas-assistant-meta">{codex ? "使用 Codex 套餐额度，标准速度。预览后可插入新节点。"
            : "通过所选 API 生成一张图片，可能产生费用。结果显示在新节点中。"}{!hasImages && "仅发送文字，不含附件或画布参考图。"}</p>
        {tooLong && <p role="alert">请将提示词缩短至 8000 字以内。</p>}

        {result}
        <div className="canvas-assistant-card-actions justify-end">
            {(!busy || codex) && actions}
            {!png && <Button size="small" type="primary" loading={busy} disabled={!!unsupported || !current || !prompt.trim() || tooLong}
                onClick={() => void generate(model, bound, "", hasImages ? draft.images : undefined)}>确认生成</Button>}
        </div>
    </section></GenerationDialog>;
}
