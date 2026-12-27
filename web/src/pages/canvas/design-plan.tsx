import { Button, Checkbox } from "antd";
import type { TeamPlan } from "@/services/api/assistant-agents";

export type PlanSelection = { scope: string; version: string; outputs: string[] };

/** 创建任务前只预览团队模板。初选范围在方向确认时仍可调整。 */
export function DesignPlan({ plan, scope, selected, onChange }: {
    plan: TeamPlan; scope: string; selected?: PlanSelection;
    onChange: (value?: PlanSelection) => void;
}) {
    const outputs = selected?.outputs;
    const included = new Set(outputs?.flatMap(key => plan.outputs[key] ?? []));
    return <details className="canvas-team-status design-plan">
        <summary>查看工作计划 · {outputs?.length ? included.size : plan.stages.length} 个阶段</summary>
        <p>发送简报后启动。方向确认时可以再次调整交付范围。</p>
        <Button size="small" disabled={!outputs} onClick={() => onChange()}>恢复全部交付</Button>
        {plan.stages.map(stage => {
            const elective = Object.hasOwn(plan.outputs, stage.key);
            const needed = !!outputs?.length && included.has(stage.key) && !outputs.includes(stage.key);
            return <div key={stage.key}>
                {elective ? <Checkbox checked={outputs?.includes(stage.key) ?? false}
                    onChange={event => onChange({ scope, version: plan.version, outputs: event.target.checked
                        ? [...(outputs ?? []), stage.key] : (outputs ?? []).filter(k => k !== stage.key) })}>
                    {stage.owner} · {stage.task}
                </Checkbox> : <span>{stage.owner} · {stage.task}</span>}
                {needed && elective && <small> · 所选成果的前置任务</small>}
                {outputs?.length && !included.has(stage.key) ? <small> · 不在本次范围</small> : null}
                {["direction", "page"].includes(stage.key) && (!outputs?.length || included.has(stage.key)) &&
                    <small> · 需你确认</small>}
            </div>;
        })}
        <p role="status">{!outputs ? "默认全部交付，勾选可指定范围。" : outputs.length ?
            "初选 " + outputs.length + " 项，包含前置任务与评审。" : "请选择至少一项成果或恢复全部交付。"}</p>
    </details>;
}
