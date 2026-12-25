import { App, Button, Checkbox, Input, InputNumber, Select, Switch } from "antd";
import { useRef, useState } from "react";

import { DesignRevisions } from "./design-revisions";
import { DesignTrial, orderDesignStages } from "./design-trial";
import { assistantModelOptions } from "@/lib/assistant-model";
import { modelDisplayName, useConfigStore } from "@/stores/use-config-store";
import { AppDrawer } from "@/components/ui/product/app-drawer";
import { type DesignProfile, type DesignStageEdits, createDesignProfile, saveDesignProfile } from "@/services/api/assistant-agents";

type Props = { profiles: DesignProfile[]; refresh: () => Promise<unknown> };

export function DesignTemplates({ profiles, refresh }: Props) {
    const { message } = App.useApp();
    const [creation, setCreation] = useState<"copy" | "team" | null>(null);
    const [name, setName] = useState("");
    const [lead, setLead] = useState<string>();
    const [members, setMembers] = useState<string[]>([]);
    const [saving, setSaving] = useState(false);
    const [open, setOpen] = useState(false);
    const trigger = useRef<HTMLButtonElement>(null);
    const [id, setId] = useState("od_general");
    const card = profiles.find((item) => item.id === id) ?? profiles[0];
    if (!card) return null;
    async function create() {
        if (!name.trim() || !creation) return;
        setSaving(true);
        try {
            const draft = creation === "copy" ? { copyFrom: card.id, revision: card.revision } : { lead: lead!, members };
            const { profileId } = await createDesignProfile({ ...draft, name: name.trim() });
            await refresh();
            setId(profileId);
            setCreation(null);
            void message.success("已创建独立模板");
        } catch (error) {
            void message.error(error instanceof Error ? error.message : "请核对成员和模板版本");
        } finally {
            setSaving(false);
        }
    }
    return (
        <>
            <Button ref={trigger} onClick={() => setOpen(true)}>设计模板</Button>
            <AppDrawer open={open} width="min(560px, 100vw)" title="设计模板"
                onClose={() => {
                    setOpen(false);
                    // 快速按 Esc 时打开动画尚未结束，抽屉可能跳过关闭动画回调。
                    requestAnimationFrame(() => {
                        if (document.activeElement === document.body) trigger.current?.focus({ preventScroll: true });
                    });
                }}>
                <ProfilePicker profiles={profiles} card={card} disabled={!!creation} select={setId} />
                {creation ? (
                    <div className="mt-4 grid gap-3">
                        <strong>{creation === "copy" ? "复制已保存的模板" : "从空白创建设计团队"}</strong>
                        <Input aria-label="新模板名称" placeholder="新模板名称" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
                        {creation === "team" && <Roster profiles={profiles} lead={lead} members={members} setLead={setLead} setMembers={setMembers} />}
                        <div className="flex gap-2">
                            <Button type="primary" loading={saving} onClick={() => void create()}
                                disabled={!name.trim() || (creation === "team" && (!lead || !members.length))}>确认创建</Button>
                            <Button disabled={saving} onClick={() => setCreation(null)}>取消</Button>
                        </div>
                    </div>
                ) : (
                    <>
                        <div className="mt-3 flex gap-2">
                            <Button disabled={!!card.unavailable.length} onClick={() => {
                                setCreation("copy");
                                setName(card.name.slice(0, 35) + " 副本");
                            }}>复制模板</Button>
                            <Button onClick={() => {
                                setCreation("team");
                                setName("");
                                setLead(undefined);
                                setMembers([]);
                            }}>新建设计团队</Button>
                        </div>
                        <ProfileEditor key={card.id + ":" + card.revision} card={card} profiles={profiles} refresh={refresh} />
                    </>
                )}
            </AppDrawer>
        </>
    );
}

function ProfilePicker({ profiles, card, disabled, select }: {
    profiles: DesignProfile[];
    card: DesignProfile;
    disabled: boolean;
    select: (key: string) => void;
}) {
    const [group, setGroup] = useState<string>();
    const [category, setCategory] = useState<string>();
    const [capability, setCapability] = useState<string>();
    const [available, setAvailable] = useState(false);
    const label = (p: DesignProfile) => (p.private ? "我的" : "内置") + (p.kind === "team" ? "团队" : "助手");
    const area = (p: DesignProfile) => p.category ?? profiles.find((role) => role.id === p.lead)?.category ?? "团队";
    const options = (values: string[]) => [...new Set(values)].map((value) => ({ value, label: value }));
    const visible = profiles.filter((p) => (!group || label(p) === group) && (!category || area(p) === category)
        && (!capability || p.effectiveOps?.includes(capability)) && (!available || !p.unavailable.length));
    return (
        <div className="grid gap-2">
            <div className="grid grid-cols-2 gap-2">
                <Select allowClear disabled={disabled} aria-label="模板类型" placeholder="全部类型" value={group}
                    options={options(profiles.map(label))} onChange={setGroup} />
                <Select allowClear disabled={disabled} aria-label="设计领域" placeholder="全部领域" value={category}
                    options={options(profiles.map(area))} onChange={setCategory} />
                <Select allowClear disabled={disabled} aria-label="工具能力" placeholder="全部工具" value={capability}
                    options={options(profiles.flatMap((p) => p.effectiveOps ?? []))} onChange={setCapability} />
                <Checkbox disabled={disabled} checked={available} onChange={(e) => setAvailable(e.target.checked)}>仅可用模板</Checkbox>
            </div>
            <Select className="w-full" aria-label="选择设计模板" disabled={disabled} onChange={select}
                value={visible.some((p) => p.id === card.id) ? card.id : undefined}
                placeholder={visible.length ? "选择匹配的模板" : "没有符合条件的模板"}
                showSearch={{ filterOption: (input, option) => {
                    const p = visible.find((item) => item.id === option?.value);
                    return [option?.label, p?.inputs, p?.prompt, p?.example, p?.effectiveOps?.join(" ")]
                        .join(" ").toLowerCase().includes(input.trim().toLowerCase());
                } }}
                options={visible.map((p) => ({ value: p.id,
                    label: [label(p), area(p), p.name, p.id, p.unavailable.length ? "不可用" : ""].filter(Boolean).join(" · "),
                }))} />
            <p className="text-xs">匹配 {visible.length} / {profiles.length} · 当前编辑 {card.name}</p>
        </div>
    );
}

function Roster({ profiles, lead, members, setLead, setMembers }: {
    profiles: DesignProfile[];
    lead?: string;
    members: string[];
    setLead: (key: string) => void;
    setMembers: (keys: string[]) => void;
}) {
    const options = profiles.filter((p) => p.kind === "agent" && !p.unavailable.length)
        .map((p) => ({ value: p.id, label: p.name + " · " + p.id }));
    return (
        <>
            <label>负责人<Select className="w-full" aria-label="负责人" value={lead}
                options={options.filter((o) => !members.includes(o.value))} onChange={setLead} /></label>
            <label>只读成员（1–8 位）<Select className="w-full" aria-label="只读成员" mode="multiple"
                maxCount={8} value={members} options={options.filter((o) => o.value !== lead)} onChange={setMembers} /></label>
            <p>按选择顺序交付。品牌规范先于视觉应用，评审师排在最后。未指定评审师时由负责人复核。</p>
        </>
    );
}

function ProfileEditor({ card, profiles, refresh }: Props & { card: DesignProfile }) {
    const { message, modal } = App.useApp();
    const [name, setName] = useState(card.name);
    const [enabled, setEnabled] = useState(card.enabled);
    const [persona, setPersona] = useState(card.persona ?? "");
    const config = useConfigStore((state) => state.config);
    const [modelKey, setModelKey] = useState(card.modelKey ?? "");
    const maximum: [number, number] = card.kind === "team" ? [32, 40] : [12, 20];
    const initial = card.limits ?? maximum;
    const [limits, setLimits] = useState(initial);
    const changedLimits = limits.some((n, i) => n !== initial[i]);
    const availableSkills = [...(card.skills ?? []), ...(card.optional ?? [])];
    const [skills, setSkills] = useState(card.allowedSkills ?? availableSkills);
    const [memory, setMemory] = useState(card.useProjectMemory ?? true);
    const skillsChanged = skills.join() !== (card.allowedSkills ?? availableSkills).join();
    const memoryChanged = memory !== (card.useProjectMemory ?? true);
    const [tools, setTools] = useState(card.allowedOps ?? card.candidateOps);
    const [lead, setLead] = useState(card.lead);
    const [members, setMembers] = useState(card.slots?.slice(1).map((s) => s.id) ?? []);
    const customTeam = card.kind === "team" && card.private;
    const rosterChanged = customTeam && (lead !== card.lead || members.join() !== card.slots?.slice(1).map((s) => s.id).join());
    const [stageEdits, setStageEdits] = useState<DesignStageEdits>(card.stageEdits ?? {});
    const blocked = rosterChanged ? [] : orderDesignStages(card, stageEdits).blocked;
    const stagesChanged = JSON.stringify(stageEdits) !== JSON.stringify(card.stageEdits ?? {});
    const [slots, setSlots] = useState(card.slots ?? []);
    const changedSlots = slots.some((s, i) => s.id !== card.slots?.[i].id);
    const changedTools = JSON.stringify(tools) !== JSON.stringify(card.allowedOps ?? card.candidateOps);
    const changedModel = modelKey !== (card.modelKey ?? "");
    const [busy, setBusy] = useState(false);
    const dirty = memoryChanged || skillsChanged || stagesChanged || changedLimits || rosterChanged || changedTools || changedSlots || changedModel || name !== card.name || enabled !== card.enabled || persona !== (card.persona ?? "");
    async function save(reset: boolean) {
        setBusy(true);
        try {
            await saveDesignProfile(card, reset ? null : {
                name: name.trim(), enabled, persona,
                ...(memoryChanged ? { useProjectMemory: memory } : {}),
                ...(skillsChanged ? { allowedSkills: skills } : {}),
                ...(stagesChanged && !rosterChanged ? { stageEdits } : {}),
                ...(changedLimits ? { limits } : {}),
                ...(changedModel ? { modelKey } : {}),
                ...(changedTools ? { allowedOps: tools } : {}),
                ...(rosterChanged ? { lead, members } : {}),
                ...(changedSlots ? { memberOrder: slots.slice(1).map((s) => s.id) } : {}),
            });
            await refresh();
            void message.success(reset ? "已恢复默认配置" : "已保存个人配置");
        } catch (error) {
            void message.error(error instanceof Error ? error.message : "保存失败，请刷新后重试");
        } finally {
            setBusy(false);
        }
    }
    return (
        <div className="mt-4 grid gap-4 text-sm">
            <p>模板 v{card.version} · 个人修订 {card.revision} · {card.kind === "team" ? "画布中逐阶段推进，成员只读" : "个人助手可从画布选择"}</p>
            {card.revision > 1 && <DesignRevisions card={card} />}
            {card.conflict && <p role="alert">模板版本已变化，请核对后恢复默认配置。</p>}
            {card.unavailable.length > 0 && <p>已停用或版本冲突：{card.unavailable.join("、")}</p>}
            <label>显示名称<Input value={name} maxLength={40} onChange={(e) => setName(e.target.value)} /></label>
            <div>启用模板　<Switch checked={enabled} onChange={setEnabled} /></div>
            <p>{card.inputs}</p>
            <section><strong>角色指令</strong><p>{card.prompt}</p><p>{card.boundary}</p></section>
            <label>补充要求<Input.TextArea rows={3} value={persona} maxLength={2000} onChange={(e) => setPersona(e.target.value)} /></label>
            <label>对话模型
                <Select className="w-full" value={modelKey} onChange={setModelKey}
                    options={[{ value: "", label: "跟随默认助手模型" },
                        ...assistantModelOptions(config).map((value) => ({ value, label: modelDisplayName(config, value) }))]} />
            </label>
            <section>
                <strong>{card.kind === "team" ? "团队全程限额（各阶段共用）" : "单轮限额"}</strong>
                <div className="flex flex-wrap gap-3">
                    {(["模型请求次数", "工具步数"] as const).map((label, i) => (
                        <label key={label}>{label}　
                            <InputNumber min={1} max={maximum[i]} precision={0} value={limits[i]}
                                onChange={(n) => setLimits(([a, b]) => i ? [a, n ?? b] : [n ?? a, b])} />
                        </label>
                    ))}
                </div>
                <p>全局限额更低时按全局设置执行。</p>
            </section>
            <section>
                <label>使用已确认的项目方向　<Switch checked={memory} onChange={setMemory} /></label>
                <p>仅在全局长期记忆开启时生效。关闭后保留已有版本，后续对话不再自动读取。团队同时受负责人和当前成员设置约束。</p>
            </section>
            {availableSkills.length > 0 && <details>
                <summary className="cursor-pointer">可选方法 · {skills.length} / {availableSkills.length}</summary>
                <p>仍需在本轮选择具体版本。全部取消后本助手及其团队席位都不能读取方法。</p>
                <Checkbox.Group className="flex flex-col gap-1" value={skills} options={availableSkills}
                    onChange={(ids) => setSkills(ids.map(String))} />
            </details>}
            <section><strong>工具范围</strong>
                <p>全部取消后仅提供咨询。实际权限还受本轮模式、阶段和选区限制。</p>
                <Checkbox.Group className="flex flex-col gap-1" value={tools} options={card.candidateOps}
                    onChange={(ids) => setTools(ids.map(String))} />
            </section>
            {customTeam && <Roster profiles={profiles} lead={lead} members={members} setLead={setLead} setMembers={setMembers} />}
            {rosterChanged && <p>保存后按新席位重建阶段，清除本团队附加依赖和检查要求。其他团队保持不变。</p>}
            {!rosterChanged && slots.map((slot, index) => (
                <section key={slot.id}>
                    <strong>{profiles.find((p) => p.id === slot.id)?.name} · {index ? "只读成员" : "负责人"}</strong>
                    {!customTeam && index > 1 && index < slots.length - 1 && (
                        <Button type="link" size="small" disabled={slot.id === "od_visual" && slots[index - 1].id === "od_brand"}
                            onClick={() => {
                                const updated = [...slots];
                                [updated[index - 1], updated[index]] = [updated[index], updated[index - 1]];
                                setSlots(updated);
                            }}>上移</Button>
                    )}
                    <p>{slot.output}</p><p>{slot.boundary}</p>
                </section>
            ))}
            {card.stagePreview && !rosterChanged && <StageEditor card={card} profiles={profiles} edits={stageEdits} update={setStageEdits} />}
            {!!blocked.length && <p role="alert">存在循环或缺失的前序阶段，请检查 {blocked.join("、")}。</p>}
            <DesignTrial card={card} profiles={profiles} edits={stageEdits} tools={tools} limit={limits[0]}
                enabled={enabled} rosterChanged={!!(rosterChanged || changedSlots)} />
            {card.workflow?.map((step, i) => <p key={step}>{i + 1}. {step}</p>)}
            <section><strong>交付示例</strong><p>{card.example}</p></section>
            <details><summary>已保存配置的工具与方法</summary>
                <p>角色上限 · {card.candidateOps.join("、") || "无可用工具"}</p>
                <p>画布模式 · {card.effectiveOps?.join("、") || "无可用工具"}</p>
                <p>{(card.skills ?? card.slots?.flatMap((s) => s.skills) ?? []).join("、")}</p>
            </details>
            {card.effectivePrompt && <details>
                <summary className="cursor-pointer">预览已保存的角色指令</summary>
                <p className="whitespace-pre-wrap">{card.effectivePrompt}</p>
                <p>实际运行还会加入本轮选区、阶段约束和剩余额度。预览不会调用模型。</p>
            </details>}
            {dirty && <p role="status">待保存：{[memoryChanged && "项目方向", skillsChanged && "可选方法", stagesChanged && "阶段规则", changedLimits && "请求和工具限额", rosterChanged && "团队席位", changedModel && "对话模型", changedTools && "工具范围", changedSlots && "成员顺序", name !== card.name && card.name + " → " + name,
                enabled !== card.enabled && (enabled ? "启用" : "停用"), persona !== (card.persona ?? "") && "补充要求变化"].filter(Boolean).join("、")}</p>}
            <div className="flex gap-2">
                <Button type="primary" loading={busy} disabled={!!blocked.length || !dirty || !name.trim() || card.conflict || !!(customTeam && !members.length)} onClick={() => void save(false)}>保存配置</Button>
                <Button disabled={busy || !card.revision} onClick={() => modal.confirm({
                    title: "恢复当前模板的默认配置？", content: <div className="max-h-72 overflow-auto break-words">
                        <p>个人修订历史将保留。以下配置将恢复。</p>
                        {Object.entries(card.changes ?? {}).map(([key, value]) => (
                            <p key={key}>{key} · {JSON.stringify(value)} → {JSON.stringify(card.defaults?.[key] ?? "继承默认")}</p>
                        ))}
                    </div>, onOk: () => save(true),
                })}>恢复默认</Button>
            </div>
        </div>
    );
}

function StageEditor({ card, profiles, edits, update }: {
    card: DesignProfile;
    profiles: DesignProfile[];
    edits: DesignStageEdits;
    update: (next: DesignStageEdits) => void;
}) {
    const graph = card.stagePreview ?? {};
    const keys = Object.keys(graph);
    const label = (key: string) => {
        const owner = profiles.find((item) => item.id === graph[key]?.owner);
        return (keys.indexOf(key) + 1) + ". " + (owner?.name ?? key) + " · " + graph[key]?.task.slice(0, 18);
    };
    function patch(key: string, next: DesignStageEdits[string]) {
        const changed = { ...edits, [key]: { ...edits[key], ...next } };
        if (!changed[key].after?.length && !changed[key].check) delete changed[key];
        update(changed);
    }
    return (
        <details>
            <summary className="cursor-pointer">阶段顺序、依赖与检查 · {keys.length} 项</summary>
            <p>显示已保存的执行顺序。可以增加前置阶段，必需依赖和确认点始终保留。无相互依赖的任务目前依次运行。</p>
            {keys.map((key) => {
                const stage = graph[key];
                const edit = edits[key];
                const options = keys.filter((other) => other !== key && !stage.required.includes(other))
                    .map((other) => ({ value: other, label: label(other) }));
                return (
                    <section className="my-3 grid gap-2" key={key}>
                        <strong>{label(key)}</strong>
                        <p>{stage.baseTask ?? stage.task}</p>
                        {(key === "direction" || key === "page") && <p>此处等待用户确认</p>}
                        <p>必需前序 · {stage.required.map((dep) => keys.indexOf(dep) + 1).join("、") || "无"}</p>
                        {!!options.length && <Select mode="multiple" aria-label={label(key) + " 附加前序"}
                            placeholder="增加前置阶段" options={options} value={edit?.after ?? []}
                            onChange={(after) => patch(key, { after })} />}
                        <Input.TextArea rows={2} maxLength={500} aria-label={label(key) + " 交付检查"}
                            placeholder="补充交付检查要求" value={edit?.check ?? ""}
                            onChange={(event) => patch(key, { check: event.target.value })} />
                    </section>
                );
            })}
            <Button size="small" disabled={!Object.keys(edits).length} onClick={() => update({})}>清除附加阶段规则</Button>
        </details>
    );
}
