import { getActiveUserScope, onStorageNamespaceChange } from "@/lib/user-scope";
import { createClientId } from "@/lib/client-id";
import { App, Button, Checkbox, Image, Input, Segmented } from "antd";
import { ImageTargetPicker, targetPrompt, defaultTarget } from "@/components/image-target";
import { GenerationDialog } from "@/components/generation-dialog";
import { Series } from "@/components/series-entry";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { CreationModelSelect } from "@/components/creation-model-select";
import { nodeReferenceImage } from "@/lib/canvas/canvas-project-generation";
import { consistency, isDraft, revision, selectReferences, seriesPrompt, submissionIds, versionOf,
    type AssetChoice, type Policy, type Phase, type Shot, type Override } from "@/lib/canvas/creation-series";
import { CODEX_REFERENCE_LIMIT, creationModels, isCodexModel } from "@/lib/creation-models";
import { modelCapabilityConfigFor } from "@/lib/model-capabilities";
import { modelCompatibilityError } from "@/lib/model-selection";
import { useInventory, useCodexDefault } from "@/services/creation-inventory";
import { useEffectiveConfig } from "@/stores/use-config-store";
import { CanvasNodeType, type CanvasConnection, type CanvasNodeData } from "@/types/canvas";
import { AssetList, ReferenceList, Thumbnail, type Setting } from "./series-references";
import { runSeriesJob, type Job } from "./series-job";
import { deliver, type Destination } from "./series-output";

type Props = {
    children: ReactNode; nodes: CanvasNodeData[]; connections: CanvasConnection[];
    actor: string; projectId: string; dest: Destination; disabled: boolean;
    request?: { ids: string[] }; selected: Set<string>;
};
const toggle = (ids: string[], id: string) => ids.includes(id) ? ids.filter(i => i !== id) : [...ids, id];
const phases = { sample: "先生成样片", all: "全部生成", keep: "保留样片并继续", redo: "作为参考全部重做" };
const drafts = (nodes: CanvasNodeData[], connections: CanvasConnection[]) => nodes.filter(isDraft).map((n, index) => ({
    id: n.id, name: n.metadata?.workflowTitle || n.title || "图片 " + (index + 1), prompt: n.metadata!.prompt!.trim(),
    links: connections.filter(c => c.toNodeId === n.id && c.relation !== "storyboard-output").map(c => c.fromNodeId), snapshot: revision(n),
}));

// 同一窗口切换画布时保留审核草稿。预览不落盘，不跨账号恢复，也不在返回时自动续费。
type RecordState = {
    target: typeof defaultTarget; owner: string; shots: Shot[]; ids: string[]; samples: string[]; phase?: Phase; policy: Policy; notes: string;
    settings: Record<string, Setting>; overrides: Record<string, Override>; jobs: Job[]; model: string;
    batch: string; review: boolean; attempted: boolean; frozen?: AssetChoice[];
};
const sessions = new Map<string, RecordState>();
onStorageNamespaceChange(() => sessions.clear());

export function SeriesProvider({ children, nodes, connections, projectId, actor, dest, disabled, selected, request }: Props) {
    const { message, modal } = App.useApp();
    const scope = getActiveUserScope();
    const sessionKey = JSON.stringify([scope, projectId]);
    const [saved] = useState(() => sessions.get(sessionKey));
    const [tab, show] = useState("");
    const [owner, setOwner] = useState(saved?.owner ?? actor);
    const [shots, setShots] = useState<Shot[]>(saved?.shots ?? []);
    const [ids, pick] = useState<string[]>(saved?.ids ?? []);
    const [samples, choose] = useState<string[]>(saved?.samples ?? []);
    const [phase, decide] = useState<Phase | undefined>(saved?.phase);
    const [policy, setPolicy] = useState<Policy>(saved?.policy ?? "智能判断");
    const [target, setTarget] = useState(saved?.target ?? defaultTarget);
    const [notes, write] = useState(saved?.notes ?? "");
    const [settings, setSettings] = useState<Record<string, Setting>>(saved?.settings ?? {});
    const [overrides, adjust] = useState<Record<string, Override>>(saved?.overrides ?? {});
    const [jobs, setJobs] = useState<Job[]>(() => saved?.jobs.map((j): Job =>
        j.state === "提交中" || j.state === "已受理" ? { ...j, state: "回执未知", reason: "已离开画布，请先核对任务中心。" } : j) ?? []);
    const [busy, wait] = useState(false);
    const active = useRef<AbortController | null>(null);
    const config = useEffectiveConfig();
    const preferred = useCodexDefault("image");
    const [model, change] = useState(saved?.model ?? "");
    const { inventory } = useInventory(!!tab);
    const [batch, setBatch] = useState(saved?.batch ?? "");
    const [review, setReview] = useState(saved?.review ?? false);
    const [attempted, setAttempted] = useState(saved?.attempted ?? false);
    const [frozen, freeze] = useState<AssetChoice[] | undefined>(saved?.frozen);
    useEffect(() => {
        if (getActiveUserScope() !== scope) return;
        if (!jobs.length) { sessions.delete(sessionKey); return; }
        sessions.set(sessionKey, { target, owner, shots, ids, samples, phase, policy, notes, settings, overrides, jobs, model, batch, review, attempted, frozen });
    }, [target, owner, shots, ids, samples, phase, policy, notes, settings, overrides, jobs, model, batch, review, attempted, frozen, sessionKey, scope]);
    const codex = isCodexModel(model);
    const limit = codex ? (inventory?.models?.find(m => "codex:" + m.model === model)?.imageInput ? CODEX_REFERENCE_LIMIT : 0)
        : model ? modelCapabilityConfigFor(config, model).image?.references.maxImages ?? 0 : 0;
    const available = creationModels(config, inventory, "image", model).some(c => c.value === model && !c.disabled);
    const handoff = owner !== actor;
    const targets = shots.filter(s => ids.includes(s.id));
    const fixed = consistency(policy, targets);
    const completed = jobs.filter(j => j.state === "已回填");
    const pending = jobs.filter(j => j.state === "待核对");
    const ready = jobs.length > 0 && completed.length === jobs.length;
    const label = busy ? `生成中 · ${completed.length + pending.length}/${jobs.length}` : pending.length ? `${pending.length} 张待核对` :
        ready && phase === "sample" ? "审核样片" : ready ? "查看结果" : jobs.length ? "查看进度" : "系列创作";

    const reset = (requested?: string[]) => {
        const list = drafts(nodes, connections);
        const initial = list.filter(s => requested ? requested.includes(s.id) : selected.has(s.id));
        const chosen = initial.length || requested ? initial : list;
        setShots(list); pick(chosen.map(s => s.id)); choose(chosen.slice(0, 1).map(s => s.id));
        const models = new Set(chosen.map(s => nodes.find(n => n.id === s.id)?.metadata?.model).filter(Boolean));
        const commonModel = models.size === 1 ? [...models][0] : "";
        change(commonModel || preferred || config.imageModel || ""); setOwner(actor); decide(undefined);
        setSettings({}); adjust({}); setJobs([]); setReview(false); freeze(undefined); setAttempted(false);
        write(""); setTarget(defaultTarget); setPolicy("智能判断"); setBatch(createClientId()); show("生成确认");
    };
    const open = (requested?: string[]) => {
        if (disabled) return;
        if (busy || pending.length || (jobs.length && !ready) || (phase === "sample" && ready) || (review && requested)) {
            if (requested) void message.info("已有任务，请先核对结果或开始新任务。");
            show(busy ? "进度" : review ? "生成确认" : "结果");
        } else if (requested || !batch) reset(requested);
        else show(ready && !review ? "结果" : "生成确认");
    };
    useEffect(() => {
        if (request) open(request.ids);
        // 仅响应本次分镜指令，画布变化不重置用户选择。
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [request]);
    useEffect(() => () => active.current?.abort(), []);
    useEffect(() => {
        if (disabled) {
            active.current?.abort(); show("");
            setJobs(old => old.map(j => j.state === "已受理" || j.state === "提交中" ?
                { ...j, state: "回执未知", reason: "请先核对任务中心。" } : j));
        }
    }, [disabled]);
    function assetList() {
        return nodes.flatMap((n): AssetChoice[] => {
            if (n.type !== CanvasNodeType.Image) return [];
            const image = nodeReferenceImage(n);
            if (!image) return [];
            const role = n.metadata?.seriesResult?.sample ? "样片" : n.metadata?.workflowKind === "character" || /角色|主角/.test(n.title) ? "角色" :
                /场景|环境|背景/.test(n.title) ? "场景" : /商品|产品/.test(n.title) ? "商品" : /风格/.test(n.title) ? "风格" : "其他";
            return [{ id: n.id, name: n.title || "图片", version: versionOf(image), image, role, shared: false, required: false }];
        });
    }
    const liveAssets = tab ? assetList() : [];
    const assets = tab ? (frozen ? [...frozen, ...liveAssets.filter(a =>
        !frozen.some(f => f.id === a.id) && !samples.includes(a.id))] : liveAssets).map(a => ({ ...a, ...settings[a.id] })) : [];
    const currentPhase = ids.length === 1 && !review ? "all" : phase;
    const chosen = currentPhase ? submissionIds(currentPhase, ids, samples) : ids;
    const plan = tab === "生成确认" ? targets.filter(s => chosen.includes(s.id)).map(shot => {
        const candidate = selectReferences(shot, assets, limit, fixed, overrides[shot.id]);
        const original = seriesPrompt(shot, candidate.selected, fixed, notes);
        const prompt = codex ? targetPrompt(original, target) : original;
        const input = { imageCount: candidate.selected.length, textCount: 1, videoCount: 0, audioCount: 0, characterCount: 0 };
        const missing = shot.links.filter(id => !assets.some(a => a.id === id) && overrides[shot.id]?.[id] !== false);
        const problem = missing.length ? "连线包含非图片或空节点，请移除或使用原生成入口。" :
            !limit && shot.links.some(id => overrides[shot.id]?.[id] !== false) ? "所选模型无法发送连线图片，请更换执行模型。" :
            candidate.blocked ? "必选或手选图超过容量，请减少选择。" :
            fixed && !candidate.selected.length ? "请先选定角色、场景等参考图，或切换到自由探索。" :
            codex ? prompt.length > 8000 ? "提示词超过 8000 字。" : "" :
                model ? modelCompatibilityError(config, model, { capability: "image", input }) : "";
        return { shot, prompt, ...candidate, problem };
    }) : [];
    function patch(id: string, patch: Partial<Job>) {
        setJobs(old => old.map(j => j.shot.id === id ? { ...j, ...patch } : j));
    }
    async function execute(queue: Job[]) {
        if (!queue.length || !available || active.current || !dest.writable() || disabled || handoff) return;
        const controller = new AbortController();
        active.current = controller;
        const view = dest.view();
        wait(true); show("");
        const inserted: string[] = [];
        try {
            for (const job of queue) {
                if (controller.signal.aborted) break;
                const outcome = await runSeriesJob(projectId, job, config, dest, controller.signal, p => patch(job.shot.id, p));
                if (outcome === "stop") break;
                if (outcome === "done") inserted.push(job.shot.id);
            }
            if (controller.signal.aborted) return;
            if (inserted.length === queue.length && dest.view() === view && dest.writable()) dest.locate(inserted);
            if (inserted.length !== queue.length) void message.info("请在系列创作中核对结果与进度。");
            else void message.success(`已回填 ${inserted.length} 张图片`);
        } finally {
            active.current = null;
            wait(false);
        }
    }
    function submit() {
        if (blocked || !currentPhase || active.current || !plan.length || !available || plan.some(p => p.problem)) return;
        const latest = drafts(dest.nodesRef.current, connections);
        if (targets.some(s => {
            const n = dest.nodesRef.current.find(n => n.id === s.id);
            const links = latest.find(v => v.id === s.id)?.links;
            return !n || revision(n) !== s.snapshot || (links && JSON.stringify(s.links) !== JSON.stringify(links));
        })) return void message.warning("镜头或连线已变化，请重新开始任务并核对。");
        const queue = plan.map(({ shot, prompt, selected }): Job => ({
            shot, prompt, refs: selected, redo: currentPhase === "redo", state: "待提交",
            receipt: { batch, model, actor, verified: false, sample: currentPhase === "sample",
                references: selected.map(a => a.id + "@" + a.version) },
        }));
        setJobs(queue); decide(currentPhase); freeze(assets.filter(a => a.shared || a.required ||
            targets.some(t => t.links.includes(a.id) || overrides[t.id]?.[a.id]))); setAttempted(true); setReview(false);
        void execute(queue);
    }
    async function approve(job: Job) {
        if (!job.preview || active.current || !dest.writable() || disabled || handoff) return;
        const controller = new AbortController();
        active.current = controller; wait(true);
        try {
            await deliver(dest, job.shot.id, job.shot.snapshot, job.preview, job.receipt, controller.signal, job.redo);
            patch(job.shot.id, { state: "已回填", preview: undefined, reason: undefined });
            if (phase !== "sample" && jobs.every(j => j.shot.id === job.shot.id || j.state === "已回填")) {
                show("");
                dest.locate(jobs.map(j => j.shot.id));
            }
        } catch { void message.error("无法回填，请先保存预览并检查目标。"); }
        finally { active.current = null; wait(false); }
    }
    function audit(next: "keep" | "redo") {
        const images = assetList().filter(a => samples.includes(a.id));
        if (images.length !== samples.length || images.some(a => {
            const r = nodes.find(n => n.id === a.id)?.metadata?.seriesResult;
            return !r?.sample || r.batch !== batch;
        })) return void message.error("样片已变化，请重新核对。");
        setShots(old => old.map(s => samples.includes(s.id) ? { ...s, snapshot: revision(nodes.find(n => n.id === s.id)!) } : s));
        freeze([...(frozen || []).filter(a => !samples.includes(a.id)), ...images.map(a => ({
            ...a, role: "样片" as const, required: next === "redo", shared: true,
        }))]);
        setReview(true); decide(next); show("生成确认");
    }
    const history = tab ? nodes.filter(n => n.metadata?.seriesResult && n.metadata.storageKey) : [];
    const unstarted = jobs.filter(j => j.state === "待提交");
    const locked = busy || (attempted && !review);
    const switched = handoff && !busy;
    const locate = (ids: string[]) => { show(""); dest.locate(ids); };
    const sampleCount = samples.filter(id => ids.includes(id)).length;
    const blocked = !currentPhase || !plan.length || plan.some(p => p.problem) || !available || locked || handoff ||
        (currentPhase === "sample" && (!sampleCount || sampleCount === ids.length));
    const canStart = (requested: string[]) => !busy && (!jobs.length || (ready && phase !== "sample" && !review)) &&
        requested.every(id => nodes.some(n => n.id === id && isDraft(n)));
    return <Series.Provider value={disabled ? null : { open, label, busy, canStart }}>
        {children}
        {!tab && jobs.length > 0 && !disabled && <Button size="small" className="!fixed bottom-5 left-6 z-40 shadow" onClick={() => open()}>{label}</Button>}
        <GenerationDialog series open={!!tab && !disabled} close={() => show("")}>
            <div className="flex flex-col gap-3 text-sm" onKeyDown={e => { if (e.key !== "Escape") e.stopPropagation(); }}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <Segmented value={tab} options={["生成确认", "进度", "素材", "结果"]} onChange={v => show(v)} />
                    {!busy && <Button size="small" onClick={() => {
                        if (!pending.length) return reset();
                        modal.confirm({ title: "放弃尚未回填的预览？", content: "请先保存需要保留的图片。已回填的节点不受影响。",
                            okText: "放弃预览并新建", cancelText: "返回核对", onOk: () => reset() });
                    }}>新任务</Button>}
                </div>
                {switched && <section className="rounded border border-current/20 p-3">
                    <strong>接收来自 {owner} 的任务 · {ids.length} 项</strong>
                    <p>当前为 {actor}，请核对带入的素材与版本。接收后仍需确认生成。</p>
                    {assets.filter(a => a.shared || targets.some(s => s.links.includes(a.id) || overrides[s.id]?.[a.id])).map(a =>
                        <div key={a.id}><Thumbnail asset={a} /> · {a.role}</div>)}
                    <Button onClick={() => setOwner(actor)}>接收任务与素材</Button>
                </section>}
                {tab === "素材" && <fieldset disabled={locked || handoff}>
                    {locked && <p>本批已确认，修改请开始新任务。</p>}
                    <AssetList assets={assets} change={(id, next) => {
                        if (!locked && !handoff) setSettings(old => ({ ...old, [id]: next }));
                    }} />
                    <Button className="mt-3" onClick={() => show("生成确认")}>返回生成确认</Button>
                </fieldset>}
                {tab === "生成确认" && (locked ? <Button onClick={() => show("进度")}>{label}</Button> : <>
                    <CreationModelSelect kind="image" compact className="w-full" value={model} onChange={change} />
                    {codex && <ImageTargetPicker value={target} change={setTarget} />}
                    <p>{codex ? "使用 Codex 套餐，每项 PNG 合计约 6 MiB 以内。缺少来源回执时需手动回填。" : "使用所选 API，可能产生费用。"} 每项最多 {limit} 张参考图。</p>
                    <div className="flex flex-wrap items-center justify-between gap-1">
                        <Segmented value={policy} options={["智能判断", "保持一致", "自由探索"]} onChange={v => setPolicy(v as Policy)} />
                        <Button size="small" onClick={() => show("素材")}>选择角色与场景 · {assets.filter(a => a.shared).length}</Button>
                    </div>
                    <p>{policy === "智能判断" && "智能判断 · 本次采用"}{fixed ? "保持一致 · 每项至少选一张定稿图。要固定主角，请在素材中标为必选。" : "自由探索 · 仅使用连线、手选和必选图。"}</p>
                    <Input.TextArea autoSize={{ maxRows: 3 }} value={notes} placeholder="共同要求，例如保持小猫花纹，允许地点和动作变化" onChange={e => write(e.target.value)} />
                    {!shots.length && <p>请先在画布创建带提示词的空图片节点，或从分镜表选择「生成分镜图」。</p>}
                    {!!shots.length && !review && <div className="flex flex-wrap gap-2">
                        {shots.map(s => <Checkbox key={s.id} checked={ids.includes(s.id)} onChange={() => {
                            pick(toggle(ids, s.id)); choose(samples.filter(i => i !== s.id)); decide(undefined);
                        }}>{s.name}</Checkbox>)}
                    </div>}
                    {ids.length > 1 && !review && <div className="flex flex-wrap gap-2">
                        {(["sample", "all"] as const).map(p => <Button key={p} type={phase === p ? "primary" : "default"} onClick={() => decide(p)}>{phases[p]}</Button>)}
                    </div>}
                    {currentPhase === "sample" && <div>选择样片（至少保留一项待生成）<br />
                        {targets.map(s => <Checkbox key={s.id} checked={samples.includes(s.id)} onChange={() => choose(toggle(samples, s.id))}>{s.name}</Checkbox>)}
                    </div>}
                    {plan.map(p => <details key={p.shot.id} className="border-b border-current/10 pb-2">
                        <summary className="cursor-pointer">{p.shot.name} · 发送 {p.selected.length} 张 · 未选 {p.omitted.length} 张
                            {p.problem && <span className="text-orange-500"> {p.problem}</span>}</summary>
                        <p className="whitespace-pre-wrap break-words py-2 opacity-80">{p.prompt}</p>
                        <ReferenceList {...p} override={overrides[p.shot.id] || {}} change={o => adjust(old => ({ ...old, [p.shot.id]: o }))} />
                    </details>)}
                    <Button type="primary" disabled={blocked} onClick={submit}>{!currentPhase ? "请选择生成方式" :
                        `确认${ids.length === 1 ? "生成" : phases[currentPhase]} · 本次 ${plan.length} 张`}</Button>
                </>)}
                {(tab === "结果" || tab === "进度") && <>
                    <p role="status">已回填 {completed.length} / {jobs.length} · 待核对 {pending.length} · 未提交 {unstarted.length}</p>
                    {jobs.map(j => <section key={j.shot.id} className="rounded border border-current/15 p-3">
                        <div className="flex items-center justify-between gap-2"><strong>{j.shot.name} · {j.state}</strong>
                            <Button size="small" onClick={() => locate([j.shot.id])}>定位画布</Button></div>
                        <p>{j.receipt.model} {j.reason}</p>
                        {j.refs.map(a => <Thumbnail key={a.id} asset={a} />)}
                        {j.preview && <div className="flex flex-wrap items-center gap-3">
                            <Image width={160} src={j.preview} alt="待核对结果" />
                            <Button disabled={busy || switched} onClick={() => void approve(j)}>确认回填</Button>
                            <a download="result.png" href={j.preview}>保存预览</a>
                        </div>}
                        {j.state === "已回填" && liveAssets.filter(a => a.id === j.shot.id).map(a =>
                            <div key={a.id} className="mt-2"><Thumbnail asset={a} large /></div>)}
                        {j.state === "失败" && <Button disabled={busy || switched || !available} onClick={() => void execute([j])}>仅重试此项</Button>}
                    </section>)}
                    {!busy && !!unstarted.length && <Button disabled={switched || !available} onClick={() => void execute(unstarted)}>继续未提交的 {unstarted.length} 项</Button>}
                    {ready && phase === "sample" && <div className="flex flex-wrap gap-2">
                        <Button disabled={switched} onClick={() => audit("keep")}>保留样片并继续 · 新增 {ids.length - samples.length} 张</Button>
                        <Button disabled={switched} onClick={() => audit("redo")}>作为参考全部重做 · 新增 {ids.length} 张</Button>
                    </div>}
                    {completed.length > 0 && <Button onClick={() => locate(completed.map(j => j.shot.id))}>定位本批结果</Button>}
                    {!!history.length && <details><summary className="cursor-pointer">画布结果 · {history.length}</summary>
                        {history.map(n => <div className="flex items-center justify-between py-1" key={n.id}>
                            {n.title} · {n.metadata!.seriesResult!.model}<Button size="small" onClick={() => locate([n.id])}>定位</Button>
                        </div>)}</details>}
                </>}
            </div>
        </GenerationDialog>
    </Series.Provider>;
}
