import { Button, Popover } from "antd";
import { useRef, useState } from "react";
import { AgentAvatar, AgentStack } from "@/components/assistant/agent-identity";
import { teamRoster, type AssistantAgent, type DesignRun } from "@/services/api/assistant-agents";
import { stageActivity, stageHandoffs } from "./design-stage-view";

type Props = {
    agents: AssistantAgent[];
    team: AssistantAgent;
    run?: DesignRun | null;
    turns: ReadonlySet<string>;
    onTarget: (key: string) => void;
    onTurn: (id: string) => void;
    onManage: () => void;
};

/** 当前编制用于空闲成员，已有任务按当时的席位 ID 和名称展示。 */
export function DesignMembers({ agents, team, run, turns, onTarget, onTurn, onManage }: Props) {
    const [open, setOpen] = useState(false);
    const [selected, setSelected] = useState("");
    const trigger = useRef<HTMLButtonElement>(null);
    const panel = useRef<HTMLDivElement>(null);
    const stages = run?.stages.filter(s => !s.historyOnly) ?? [];
    const ids = new Set([...teamRoster(team), ...stages.flatMap(s => s.ownerId ? [s.ownerId] : [])]);
    const members = [...ids].map(agentId => {
        const profile = agents.find(a => a.agentId === agentId);
        const tasks = stages.filter(s => s.ownerId === agentId);
        const active = tasks.find(t => t.key === run?.pendingAttempt?.stage);
        const current = active ?? tasks.find(t => t.key === run?.invalidDraft?.key) ??
            tasks.find(t => t.ready) ?? tasks.find(t => !t.version) ?? tasks.at(-1);
        return { agentId, tasks, current, name: tasks[0]?.owner ?? profile?.name ?? agentId,
            rank: active ? 0 : current?.ready ? 1 : tasks.length ? 2 : 3 };
    }).sort((a, b) => a.rank - b.rank);
    const member = members.find(m => m.agentId === selected);
    function close() {
        setOpen(false);
        setSelected("");
        trigger.current?.focus();
    }
    function select(id: string) {
        setSelected(id);
        requestAnimationFrame(() => panel.current?.querySelector<HTMLButtonElement>("button")?.focus());
    }
    const body = (
        <div className="design-members" role="dialog" aria-label="团队成员" ref={panel}
            onKeyDown={event => {
                if (event.key !== "Escape") return;
                event.stopPropagation();
                if (member) select(""); else close();
            }}>
            {member ? <>
                <Button size="small" type="text" onClick={() => select("")}>← 返回成员</Button>
                <h4>{member.name} · {member.tasks.length} 个阶段</h4>
                {!member.tasks.length && <p>当前任务没有可关联的阶段。</p>}
                {run && member.tasks.map(task => {
                    const record = run.usage?.findLast(u => u.stage === task.key && u.version === task.version && (!u.status || u.status === "done"));
                    const recipients = stageHandoffs(run, task);
                    return <section key={task.key}>
                        <strong>{stageActivity(run, task)}</strong>
                        <p>{task.task}</p>
                        {Object.entries(record?.inputs?.stages ?? {}).map(([key, version]) =>
                            <p key={key}>收到 · {run.stages.find(s => s.key === key)?.owner ?? key} v{version}</p>)}
                        {!run.manualPause && !run.pendingAttempt && !run.invalidDraft && run.state !== "cancelled" &&
                            <Button size="small" onClick={() => { close(); onTarget(task.key); }}>指定成员</Button>}
                        {record && task.version && !turns.has(record.turnId) && <p>该版消息未载入，可在历史对话中查看。</p>}
                        {recipients.map(s => <p key={s.key}>已交给 · {s.owner} · {s.task}</p>)}
                        {record && task.version && turns.has(record.turnId) && <Button size="small" onClick={() => { close(); onTurn(record.turnId); }}>查看交付 v{task.version}</Button>}
                    </section>;
                })}
            </> : <>
                <strong>团队成员 · {members.length} 人</strong>
                {members.map(m => <button type="button" key={m.agentId} onClick={() => select(m.agentId)}>
                    <AgentAvatar agentId={m.agentId} name={m.name} size={28} />
                    <span>{m.name}{m.agentId === team.designInfo?.lead && " · 负责人"}
                        {members.some(other => other !== m && other.name === m.name) && " · " + m.agentId}
                        <small>{run && m.current ? stageActivity(run, m.current) + " · " + m.current.task : "暂无阶段记录"}</small>
                    </span>
                </button>)}
                <Button size="small" type="link" onClick={() => { close(); onManage(); }}>管理团队</Button>
            </>}
        </div>
    );
    return <Popover placement="bottomLeft" trigger="click" open={open} content={body}
        onOpenChange={value => { setOpen(value); if (!value) setSelected(""); else select(""); }}>
        <button type="button" ref={trigger} className="design-members-trigger" aria-label="查看团队成员"
            aria-expanded={open} aria-haspopup="dialog"><AgentStack size={28} members={members} /></button>
    </Popover>;
}
