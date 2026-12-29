import { EditModelSettings } from "@/components/edit-model-settings";
import { Button, Input } from "antd";
import { useEffect, useState } from "react";

import { refreshInventory, useInventory } from "@/services/creation-inventory";
type Preset = { name: string; model: string; effort: string; speed?: string };
const key = "opendesign.codex.presets.v1";

/** 本机只保存命名偏好，不缓存账号、额度或权限。应用前须按最新目录重新校验。 */
export function readPresets(): Preset[] {
    const raw: unknown = JSON.parse(localStorage.getItem(key) || "[]");
    if (!Array.isArray(raw)) throw new Error();
    return raw.filter(p => p && typeof p.name === "string" && typeof p.model === "string" && typeof p.effort === "string" &&
        (p.speed === undefined || typeof p.speed === "string"));
}

export function CodexInventory() {
    const { inventory, error, loading } = useInventory();
    const [query, search] = useState("");
    const [saved, showSaved] = useState(false);
    const [presets, setPresets] = useState<Preset[]>([]);
    const [draft, edit] = useState<Preset>({ name: "", model: "", effort: "" });
    const [note, notify] = useState("");
    useEffect(() => {
        try { setPresets(readPresets()); } catch { notify("无法读取本机预设"); }
    }, []);

    const models = inventory?.models ?? [];
    const model = models.find(item => item.model === draft.model) ?? (!draft.model ? models[0] : undefined);
    const valid = model && (!draft.effort || model.efforts.includes(draft.effort)) &&
        (!draft.speed || model.speeds?.includes(draft.speed));
    const entries: Preset[] = saved ? presets : models.map(item => ({ name: "", model: item.model, effort: "" }));
    const filtered = entries.filter(p => (p.name + " " + p.model).toLowerCase().includes(query.trim().toLowerCase()));
    const name = draft.name.trim() || [model?.model, draft.effort, draft.speed].filter(Boolean).join(" · ");
    function save() {
        if (!valid || !model) return;
        try {
            const current = readPresets();
            const next = [{ name, model: model.model, effort: draft.effort, speed: draft.speed }, ...current.filter(p => p.name !== name)];
            localStorage.setItem(key, JSON.stringify(next));
            setPresets(next);
            notify("已保存在本机");
        } catch { notify("本机预设保存失败"); }
    }

    return <div className="w-full min-w-0 border-t border-foreground/10 pt-3 text-sm">
        <div className="mb-3 flex flex-wrap items-center gap-3">
            <strong>Codex 模型与额度</strong>
            <Button size="small" loading={loading} onClick={() => void refreshInventory()}>刷新目录</Button>
            {error ? error : inventory && (!inventory.connected ? "账号连接已变化，请重新检查登录" :
                inventory.windows?.length ? inventory.windows.map((w, i) => <span key={i}>
                    {w.windowDurationMins ? w.windowDurationMins / 60 + " 小时" : "额度窗口"} · 剩余 {Number((100 - w.usedPercent).toFixed(2))}%
                    {w.resetsAt && " · " + new Date(w.resetsAt * 1000).toLocaleString() + " 重置"}
                </span>) : "额度未知")}
        </div>
        {inventory?.connected && <div className="grid gap-4 md:grid-cols-[1fr_2fr_2fr]">
            <div><p className="mb-2 text-foreground/60">供应商</p><strong>Codex</strong>
                <p className="mt-3">Codex Image</p><p className="text-foreground/60">生图使用套餐额度，改图需核验来源</p></div>
            <div className="min-w-0">
                <div className="mb-2 flex flex-wrap gap-2">{[false, true].map(flag => <Button size="small" key={String(flag)}
                    type={flag === saved ? "primary" : "default"} onClick={() => { showSaved(flag); search(""); }}>{flag ? "已存预设" : "可用模型"}</Button>)}</div>
                <Input placeholder="搜索模型或预设" value={query} onChange={e => search(e.target.value)} />
                <div className="mt-2 max-h-64 overflow-auto">
                    {!filtered.length && <p>{saved ? "暂无匹配预设" : "暂无匹配模型"}</p>}
                    {filtered.map(p => <button key={p.name || p.model} type="button"
                        aria-pressed={p.model === model?.model && (!saved || p.name === draft.name)}
                        className="block w-full rounded-md p-2 text-left break-all hover:bg-foreground/5 aria-pressed:bg-foreground/10"
                        onClick={() => { edit(p); notify(""); }}>{p.name || p.model}
                        {saved && <small className="block">{p.model} · {p.effort || "默认"}{p.speed && " · " + p.speed}</small>}</button>)}
                </div>
            </div>
            <div className="min-w-0 space-y-3">
                <p className="break-all">{model?.model || draft.model}</p>
                <p>推理强度</p>
                <div className="flex flex-wrap gap-2">{["", ...(model?.efforts ?? [])].map(value =>
                    <Button size="small" key={value} type={value === draft.effort ? "primary" : "default"}
                        onClick={() => { edit({ ...draft, effort: value }); notify(""); }}>{value || "默认"}</Button>)}</div>
                <p>响应速度</p>
                <div className="flex flex-wrap gap-2">{["", ...(model?.speeds ?? [])].map(value =>
                    <Button size="small" key={value} aria-pressed={value === (draft.speed || "")}
                        type={value === (draft.speed || "") ? "primary" : "default"}
                        onClick={() => { edit({ ...draft, speed: value }); notify(""); }}>{value || "跟随模型"}</Button>)}</div>
                {draft.speed && <p>加速可能消耗更多额度。</p>}
                {!valid && <p>模型、推理或速度档位不可用，请重新选择。</p>}
                <p>{model?.imageInput ? "支持图片输入" : "图片输入未确认"} · 上下文跟随模型默认值</p>
                <Input placeholder="预设名称（可选）" value={draft.name} maxLength={80}
                    onChange={e => { edit({ ...draft, name: e.target.value }); notify(""); }} />
                <Button disabled={!valid} onClick={save}>{presets.some(p => p.name === name) ? "更新同名预设" : "保存预设"}</Button>
                <p role="status">{note}</p>
                <p className="text-xs text-foreground/65">预设仅保存在此客户端。创作助手可直接选择目录中的模型，无需保存预设。</p>
            </div>
        </div>}
        <EditModelSettings />
    </div>;
}
