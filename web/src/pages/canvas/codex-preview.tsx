import { Button, Input, Modal, Select } from "antd";
import { useEffect, useRef, useState } from "react";

import { withAssistantUiSession } from "@/services/api/agent-assistant";
import { http } from "@/services/api/request";

import { readPresets } from "../settings/codex-inventory";

type Props = {
    label?: string; canvasId: string; agentId: string; name: string; selectedIds: string[];
    insert: (files: File[]) => Promise<boolean>; disabled: boolean;
};
type Result = { text?: string; png?: string; verified?: boolean };

export function CodexPreview({ label, canvasId, agentId, name, selectedIds, insert, disabled }: Props) {
    const [open, show] = useState(false);
    const [list, load] = useState<ReturnType<typeof readPresets>>([]);
    const [preset, choose] = useState<string>();
    const [message, write] = useState("");
    const [file, attach] = useState<File>();
    const [busy, wait] = useState(false);
    const [saving, save] = useState(false);
    const [result, display] = useState<Result>();
    const [notice, notify] = useState("");
    const active = useRef<AbortController | null>(null);
    useEffect(() => () => active.current?.abort(), []);
    const model = list.find(p => p.name === preset);
    const blocked = disabled || busy || saving || !model || !!model.speed || !message.trim();
    async function run(action: "chat" | "image") {
        if (blocked || active.current || !model) return;
        const task = new AbortController();
        active.current = task;
        wait(true);
        notify("");
        try {
            const image = action === "image";
            const source = file ? await new Promise<string>((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(String(reader.result).split(",")[1]);
                reader.onerror = reject;
                reader.readAsDataURL(file);
            }) : undefined;
            if (file && !source) throw new Error();
            const body = { canvasId, agentId, model: model.model, effort: model.effort, message,
                selectedIds: image ? [] : selectedIds, confirmed: image, source };
            const data = await withAssistantUiSession(config => http.post<Result>("/assistant/codex/" + action, body,
                { ...config, signal: task.signal }), 500000);
            if (task.signal.aborted) return;
            if (image ? !data.png : !data.text) throw new Error();
            display(data);
        } catch {
            notify(task.signal.aborted ? "已停止等待，已发生的用量可能仍会计入套餐。" : "Codex 未完成。请检查后端版本、账号、额度和预设。未切换渠道，已有结果保留。");
        } finally {
            active.current = null;
            wait(false);
        }
    }
    async function add() {
        if (!result?.verified || !result.png || saving || disabled) return;
        save(true);
        try {
            const bytes = Uint8Array.from(atob(result.png), c => c.charCodeAt(0));
            const png = new File([bytes], "codex.png", { type: "image/png" });
            const decoded = await createImageBitmap(png);
            decoded.close();
            if (!await insert([png])) throw new Error();
            display(undefined);
            show(false);
        } catch { notify("未能插入图片，预览已保留。"); }
        finally { save(false); }
    }
    return <>
        <Button size="small" type="text" disabled={disabled} onClick={() => {
            try {
                const presets = readPresets();
                load(presets);
                choose(presets.find(p => p.name === preset)?.name ?? presets.find(p => !p.speed)?.name);
            } catch { load([]); }
            show(true);
        }}>{label || "Codex · 使用套餐额度"}</Button>
        <Modal title={name + " · Codex 单次创作"} open={open} footer={null} closable={!saving}
            onCancel={() => { if (!saving) { active.current?.abort(); show(false); } }}>
            <div className="flex flex-col gap-3">
                <p>仅用 Plus 标准速度。单次咨询会发送本次要求和助手人设，可读取选中节点类型（{selectedIds.length} 个）。不读取聊天记录。</p>
                <Select value={preset} onChange={choose} disabled={busy} placeholder="请先在设置中保存 Codex 预设"
                    options={list.map(p => ({ value: p.name, label: p.name + " · " + p.model, disabled: !!p.speed }))} />
                {!list.some(p => !p.speed) && <p>请在设置的 OpenAI Codex 中保存默认速度的模型预设。</p>}
                <Input.TextArea rows={4} maxLength={8000} disabled={busy} value={message} onChange={e => write(e.target.value)} placeholder="输入问题或图片创作要求" />
                <>
                    <label>可选参考图 · 咨询或改图时发送 PNG（最多 6 MB）
                        <input disabled={busy} type="file" accept="image/png" onChange={e => {
                            const f = e.target.files?.[0];
                            if (f && (f.type !== "image/png" || f.size > 6 * 1024 * 1024 || !f.size)) {
                                e.target.value = "";
                                attach(undefined);
                                notify("请选择 6 MB 以内的 PNG 文件。");
                            } else { attach(f); notify(""); }
                        }} />
                    </label>
                    {agentId === "director" && <p>确认后将用套餐额度发送本次要求和参考图。结果需手动插入。</p>}
                </>
                <div className="flex flex-wrap gap-2">
                    <Button disabled={blocked} onClick={() => void run("chat")}>{file ? "发送图片并咨询" : "咨询助手"}</Button>
                    {agentId === "director" && <Button type="primary" disabled={blocked} onClick={() => void run("image")}>{file ? "确认改图" : "确认生图"}</Button>}
                    {busy && <Button onClick={() => active.current?.abort()}>取消等待</Button>}
                </div>
                {notice && <p role="status">{notice}</p>}
                {result?.text && <><p className="whitespace-pre-wrap break-words">{result.text}</p>
                    {agentId === "director" && <Button disabled={busy} onClick={() => write(result.text!.slice(0, 8000))}>用回复作为图片要求</Button>}</>}
                {result?.png && <><img alt="Codex 结果预览" src={"data:image/png;base64," + result.png} />
                    {result.verified ? <Button loading={saving} disabled={busy || disabled} onClick={() => void add()}>作为新节点插入画布</Button>
                        : <p>未收到参考图摘要，无法核验来源，仅供预览。</p>}</>}
            </div>
        </Modal>
    </>;
}
