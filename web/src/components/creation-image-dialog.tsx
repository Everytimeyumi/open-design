import { Button, Input } from "antd";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { creationModels, isCodexModel } from "@/lib/creation-models";
import { withAssistantUiSession } from "@/services/api/agent-assistant";
import { ApiError, http } from "@/services/api/request";
import { useCodexDefault, useInventory } from "@/services/creation-inventory";
import { useEffectiveConfig } from "@/stores/use-config-store";
import { CreationModelSelect } from "./creation-model-select";

type Draft = { prompt: string; model?: string; chat?: string };
type Props = {
    canvasId: string; disabled: boolean; children: ReactNode;
    insert: (files: File[]) => Promise<boolean>;
    submit: (model: string, prompt: string) => Promise<void>;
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

function failureMessage(error: unknown) {
    if (error instanceof ApiError) {
        if (error.status === 409 || error.code === 409) return "Codex 正忙，请在当前任务结束后再试。";
        if (error.reason === "invalid_input") return "生图参数无效，请检查模型和提示词。";
        if (error.reason === "model_unavailable") return "模型不可用，请刷新 Codex 模型列表。";
        if (error.reason === "not_connected") return "请先在设置中连接 Codex。";
        if (error.reason === "usage_unavailable" || error.reason === "usage_unknown") return "无法确认可用套餐额度，请在设置中查看 Codex 用量。";
        if (error.reason === "no_image") return "Codex 未返回图片。";
    }
    return "未取得可核验的图片，未插入画布或切换渠道。";
}

function useImageTask({ canvasId, insert, submit, disabled }: Props, dismiss?: () => void) {
    const [nodeId, setNodeId] = useState("");
    const [busy, wait] = useState(false);
    const [saving, save] = useState(false);
    const [error, notify] = useState("");
    const [png, show] = useState("");
    const active = useRef<AbortController | null>(null);
    const reset = useCallback(() => {
        active.current?.abort();
        active.current = null;
        wait(false);
        save(false);
        notify("");
        show("");
        setNodeId("");
    }, []);
    function close() {
        reset();
        dismiss?.();
    }
    useEffect(() => () => active.current?.abort(), []);
    useEffect(() => { if (disabled) reset(); }, [disabled, reset]);
    const { inventory } = useInventory(false);
    async function generate(model: string, prompt: string, id = "") {
        if (disabled || !prompt.trim() || active.current || saving || png) return;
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
                await submit(model, prompt.trim());
                if (!task.signal.aborted) close();
                return;
            }
            const data = await withAssistantUiSession(options => http.post<{ png: string; verified: boolean }>(
                "/assistant/codex/image", { canvasId, agentId: "director", confirmed: true, model: model.slice(6), effort: "",
                    message: prompt.trim(), selectedIds: [] }, { ...options, signal: task.signal }), 500000);
            if (task.signal.aborted) return;
            if (!data?.png || data.verified !== true) throw new Error();
            show(data.png);
        } catch (err) {
            if (!task.signal.aborted) notify(codex ? failureMessage(err) : "未确认提交结果，请先检查画布和任务中心。");
        } finally {
            if (active.current === task) { active.current = null; wait(false); }
        }
    }
    async function add() {
        if (!png || saving || active.current) return;
        const controller = new AbortController();
        active.current = controller;
        save(true);
        try {
            const file = new File([Uint8Array.from(atob(png), c => c.charCodeAt(0))], "codex.png", { type: "image/png" });
            const decoded = await createImageBitmap(file);
            decoded.close();
            if (controller.signal.aborted) return;
            if (!await insert([file])) throw new Error();
            if (!controller.signal.aborted) close();
        } catch { if (!controller.signal.aborted) notify("插入未完成，请检查画布。预览已保留。"); }
        finally { if (active.current === controller) { active.current = null; save(false); } }
    }
    const result = <>
        {error && <p className="text-xs" role="alert">{error}</p>}
        {busy && <p className="text-xs" role="status">{nodeId ? "生成中，停止等待仍可能消耗套餐额度。" : "正在提交…"}</p>}
        {png && <img alt="Codex 生成预览" className="max-h-40 w-full object-contain" src={"data:image/png;base64," + png} />}
    </>;
    const actions = <>
        <Button size="small" disabled={saving} onClick={close}>{busy ? "停止等待" : "关闭"}</Button>
        {png && <Button size="small" type="primary" loading={saving} onClick={() => void add()}>作为新节点插入画布</Button>}
    </>;
    return { nodeId, busy, png, result, actions, generate, clearError: () => notify("") };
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
    const { busy, png, result, actions, generate, clearError } = useImageTask(props, close);
    const tooLong = codex && prompt.trim().length > 8000;
    return <section aria-label="生成图片" className="canvas-assistant-card canvas-assistant-composer-prompt max-h-[45vh] overflow-y-auto text-xs"
        onKeyDown={e => {
            if (e.key === "Escape" && !busy && !e.defaultPrevented) { e.stopPropagation(); close(); }
        }}>
        <CreationModelSelect kind="image" compact className="w-full" value={model} onChange={key => { select(key); clearError(); }}
            disabled={busy || !!png} onManage={props.manage} />
        {!png && <Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} variant="borderless" aria-label="生图提示词" placeholder="描述要生成的图片" value={prompt}
            disabled={busy} onChange={e => { write(e.target.value); clearError(); }} />}
        <p className="canvas-assistant-meta">{codex ? "使用 Codex 套餐额度，标准速度。预览后可插入新节点。"
            : "通过所选 API 生成一张图片，可能产生费用。结果显示在新节点中。"}仅发送文字，不含附件或画布参考图。</p>
        {tooLong && <p role="alert">请将提示词缩短至 8000 字以内。</p>}
        {busy && codex && <p className="canvas-assistant-meta">停止等待仍可能消耗套餐额度。</p>}
        {result}
        <div className="canvas-assistant-card-actions justify-end">
            {(!busy || codex) && actions}
            {!png && <Button size="small" type="primary" loading={busy} disabled={!current || !prompt.trim() || tooLong}
                onClick={() => void generate(model, prompt)}>确认生成</Button>}
        </div>
    </section>;
}
