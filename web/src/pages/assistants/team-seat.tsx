import { Button, Input, Select } from "antd";
import { ChevronDown } from "lucide-react";
import { useState, type ReactNode } from "react";

import { AgentAvatar } from "@/components/assistant/agent-identity";
import type { AssistantAgent, DesignProfile } from "@/services/api/assistant-agents";

// 将预置流程中的交接编号换为成员名称，用户自填的内容保持原样。
const roles = ["general", "creative", "strategy", "copy", "brand", "graphic", "visual", "ux",
    "ui", "illustration", "character", "product", "space", "film", "storyboard", "review"];
function handoff(output: string | undefined, profiles: DesignProfile[]) {
    return output?.replace(/\bA(\d{2})\b/g, (code, index) =>
        profiles.find(p => p.id === "od_" + roles[Number(index) - 1])?.name ?? code);
}

type SeatProps = {
    id: string;
    name: string;
    summary?: string;
    instruction?: string;
    duty: string;
    onDuty: (value: string) => void;
    permission: string;
    lead?: boolean;
    action?: ReactNode;
    children: ReactNode;
};

/** 团队内的补充职责不会改动助手本人或其他团队的配置。 */
export function TeamSeat({ id, name, summary, instruction, duty, onDuty, permission, lead, action, children }: SeatProps) {
    const [open, setOpen] = useState(false);
    return <div className="od-seat">
        <div className="flex items-center gap-1">
            <button type="button" className="od-seat-trigger" aria-expanded={open} onClick={() => setOpen(!open)}>
                <AgentAvatar agentId={id} name={name} size={28} />
                <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{name}{lead && <small>负责人</small>}</span>
                    {!open && <span className="block truncate text-xs text-foreground/60">{duty.trim() || summary || "按团队任务协作"}</span>}
                </span>
                <span className="od-seat-mode">{permission}</span>
                <ChevronDown size={14} className={open ? "rotate-180" : ""} />
            </button>
            {action}
        </div>
        {open && <div className="od-seat-content">
            {summary && <p>{summary}</p>}
            {instruction && <details><summary>查看角色指令</summary><p className="whitespace-pre-wrap">{instruction}</p></details>}
            <label className="grid gap-2">团队职责
                <Input.TextArea aria-label={`${name} 的团队职责`} maxLength={1000} autoSize={{ minRows: 2, maxRows: 6 }}
                    value={duty} placeholder="补充这位成员在本团队的任务和交付要求" onChange={e => onDuty(e.target.value)} />
            </label>
            <div className="flex flex-wrap items-center justify-between gap-2">
                {lead ? "交付权限" : "团队权限"}{children}
            </div>
        </div>}
    </div>;
}

const stageOptions = [
    { value: "brief", label: "仅任务与交接" },
    { value: "canvas", label: "读取画布" },
    { value: "reference", label: "画布与技能" },
    { value: "read", label: "画布、素材与技能" },
] as const;
const deliveryOptions = [
    { value: "read", label: "只读" },
    { value: "edit", label: "可编辑" },
    { value: "generate", label: "编辑与生成" },
] as const;

type Access = NonNullable<DesignProfile["memberAccess"]>;
type Delivery = NonNullable<DesignProfile["leadAccess"]>;

export function DesignSeats({ card, profiles, ids, access, duties, delivery, setDelivery, setAccess, setDuties, move }: {
    card: DesignProfile;
    profiles: DesignProfile[];
    ids: string[];
    access: Access;
    duties: Record<string, string>;
    delivery: Delivery;
    setDelivery: (mode: Delivery) => void;
    setAccess: (access: Access) => void;
    setDuties: (duties: Record<string, string>) => void;
    move?: (index: number) => void;
}) {
    return <section className="grid min-w-0 gap-2">
        <strong>团队成员 · {ids.length}</strong>
        <p className="assistant-editor-hint">点击成员设置职责和权限。成员按阶段交稿，负责人在交付后操作画布，生成需确认。</p>
        {ids.map((id, i) => {
            const slot = card.slots?.find(s => s.id === id);
            const person = profiles.find(p => p.id === id);
            const name = person?.name ?? id;
            const mode = access[id] ?? "read";
            const label = i ? stageOptions.find(o => o.value === mode)?.label : deliveryOptions.find(o => o.value === delivery)?.label;
            return <TeamSeat key={id} id={id} name={name} lead={!i} permission={person?.unavailable.length ? "不可用" : label ?? "只读"}
                summary={handoff(slot?.output ?? person?.deliverables, profiles)} instruction={[person?.prompt, person?.persona, slot?.boundary ?? person?.boundary].filter(Boolean).join("\n")}
                duty={duties[id] ?? ""} onDuty={value => setDuties({ ...duties, [id]: value })}>
                {move && i > 1 && i < ids.length - 1 && <Button size="small" type="text"
                    disabled={id === "od_visual" && ids[i - 1] === "od_brand"} onClick={() => move(i)}>上移</Button>}
                {i ? <Select aria-label={`${name} 的阶段权限`} className="w-44" value={mode} onChange={v => setAccess({ ...access, [id]: v })}
                    options={[...stageOptions]} /> : <Select aria-label={`${name} 的交付权限`} className="w-44" value={delivery}
                        onChange={setDelivery} options={[...deliveryOptions]} />}
            </TeamSeat>;
        })}
    </section>;
}

export function Memberships({ card, teams, profiles }: { card: DesignProfile; teams?: AssistantAgent[]; profiles: DesignProfile[] }) {
    const [all, setAll] = useState(false);
    const list = teams?.map(t => ({ id: t.agentId, name: t.name, duty: t.memberDuties?.[card.id] }))
        ?? profiles.filter(t => t.slots?.some(s => s.id === card.id)).map(t => ({ id: t.id, name: t.name, duty: undefined }));
    if (!list.length) return null;
    return <section className="grid min-w-0 gap-2">
        <strong>所属团队 · {list.length}</strong>
        <div className="od-memberships">
            {list.slice(0, all ? undefined : 3).map(item => {
                const t = profiles.find(p => p.id === item.id);
                const duty = item.duty || t?.memberDuties?.[card.id] || handoff(t?.slots?.find(s => s.id === card.id)?.output, profiles);
                return <details key={item.id}>
                    <summary><AgentAvatar agentId={item.id} name={item.name} size={24} />
                        <span className="min-w-0 flex-1 truncate">{item.name}</span>
                        <span className="text-xs text-foreground/60">{t?.lead === card.id ? "负责人" : card.name}</span>
                        <ChevronDown size={14} />
                    </summary>
                    <p>{duty || card.inputs}</p>
                </details>;
            })}
            {list.length > 3 && <Button block type="text" size="small" onClick={() => setAll(!all)}>{all ? "收起" : `展开其余 ${list.length - 3} 个团队`}</Button>}
        </div>
    </section>;
}
