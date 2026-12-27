import { Button, Popover } from "antd";
import { useState } from "react";
import type { DesignRun } from "@/services/api/assistant-agents";

export type MemberTarget = {
    scope: string; revision: number; stage: string; ownerId: string; owner: string; kind: "consult" | "assign";
};

export function memberStages(run?: DesignRun | null) {
    if (!run || run.state === "cancelled" || run.manualPause || run.pendingAttempt || run.invalidDraft) return [];
    return run.stages.filter(s => !s.historyOnly && s.ownerId);
}

export function MemberPicker({ run, select }: { run: DesignRun; select: (key: string) => void }) {
    const [open, setOpen] = useState(false);
    const stages = memberStages(run);
    if (!stages.length) return null;
    return <Popover placement="topLeft" trigger="click" open={open} onOpenChange={setOpen} content={
        <div className="design-members" role="dialog" aria-label="选择成员与阶段"
            onKeyDown={e => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } }}>
            <strong>指定成员与阶段</strong>
            {stages.map(stage => <button type="button" key={stage.key}
                onClick={() => { select(stage.key); setOpen(false); }}>{stage.owner} · {stage.task}</button>)}
        </div>}>
        <Button type="text" size="small" aria-label="指定团队成员">@成员</Button>
    </Popover>;
}

/** 任务快照变化后禁止把过期指派降级成普通团队发言。 */
export function targetAvailable(target: MemberTarget, run: DesignRun | null | undefined, scope: string) {
    return !!run && target.scope === scope && target.revision === run.revision &&
        !run.pendingAttempt && !run.manualPause && !run.invalidDraft && run.state !== "cancelled" &&
        run.stages.some(s => !s.historyOnly && s.key === target.stage && s.ownerId === target.ownerId &&
            (target.kind === "consult" || (run.state === "ready" && s.ready)));
}

export function TargetChoice({ target, run, scope, change }: {
    target: MemberTarget; run?: DesignRun | null; scope: string; change: (target?: MemberTarget) => void;
}) {
    const stage = run?.stages.find(s => s.key === target.stage && !s.historyOnly);
    const inputs = new Set(["brief", "direction", ...(stage?.depends ?? [])]);
    if (target.kind === "consult") inputs.add(target.stage);
    const versions = run?.stages.filter(s => !s.historyOnly && s.version && inputs.has(s.key))
        .map(s => s.task + " v" + s.version);
    const valid = targetAvailable(target, run, scope);
    const assign = targetAvailable({ ...target, kind: "assign" }, run, scope);
    return <section className="design-target" aria-label="本条消息接收人">
        <Button type="text" size="small" onClick={() => change()}>@{target.owner} ×</Button>
        <Button size="small" aria-pressed={target.kind === "consult"} disabled={!valid}
            onClick={() => change({ ...target, kind: "consult" })}>询问建议</Button>
        <Button size="small" aria-pressed={target.kind === "assign"} disabled={!assign}
            onClick={() => change({ ...target, kind: "assign" })}>安排任务</Button>
        {valid && !!versions?.length && <p>参考版本 · {versions.join("、")}</p>}
        {valid ? <p>{stage?.task} · {target.kind === "consult"
            ? "仅回答，不使用工具或推进阶段" : "发送后执行此阶段"}</p>
            : <p role="alert">任务或会话已变化，请移除或重选成员。草稿已保留。</p>}
    </section>;
}
