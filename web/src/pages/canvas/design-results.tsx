import { Button } from "antd";
import { useState } from "react";
import type { DesignRun } from "@/services/api/assistant-agents";
import type { CanvasAssistantController } from "./use-canvas-assistant";
import { assistantChangedNodeIds, assistantVisibleReply } from "./canvas-assistant-copy";
import { stageHandoffs } from "./design-stage-view";

export type TeamView = "对话" | "成果" | "工作记录";
type Props = {
    run: DesignRun;
    assistant: CanvasAssistantController;
    view: TeamView;
    select: (view: TeamView) => void;
    onTurn: (id: string) => void;
    onLocate: (ids: string[]) => void;
};

const states = { done: "已交付", invalid: "格式错误", interrupted: "中断", budget: "已达限额",
    timeout: "超时", cancelled: "已停止", paused: "暂停", failed: "失败" };

/** 仅展示会话已有的交付摘要和操作回执，绝不从回复内容推断画布节点。 */
export function DesignResults({ run, assistant, view, select, onTurn, onLocate }: Props) {
    const [filter, setFilter] = useState("");
    const turns = new Map(assistant.turns.map(turn => [turn.turnId, turn]));
    const stages = run.stages.filter(s => !s.historyOnly && s.version &&
        s.key !== run.invalidDraft?.key && !(s.key === "review" && run.review?.error));
    const stageFilter = stages.some(s => s.key === filter) ? filter : "";
    const usage = run.usage ?? [];
    return <>
        <nav className="design-views" aria-label="团队视图">
            {(["对话", "成果", "工作记录"] as const).map(name => <button key={name} type="button"
                aria-pressed={view === name} onClick={() => select(name)}>
                {name}{name === "成果" ? " " + stages.length : ""}
            </button>)}
        </nav>
        {view === "成果" && <section className="design-results" aria-label="团队成果">
            {stages.length ? <select aria-label="按阶段筛选" value={stageFilter} onChange={event => setFilter(event.target.value)}>
                <option value="">全部阶段</option>
                {stages.map(stage => <option value={stage.key} key={stage.key}>{stage.owner} · {stage.task}</option>)}
            </select> : <p>尚无已交付的阶段。</p>}
            {stages.filter(s => !stageFilter || stageFilter === s.key).map(stage => {
                const versions = usage.filter(u => u.stage === stage.key && u.version && (!u.status || u.status === "done"));
                const entry = versions.findLast(u => u.version === stage.version);
                const turn = entry && turns.get(entry.turnId);
                const nodes = turn && !assistant.turnStatus[turn.turnId]?.undone ? assistantChangedNodeIds(turn.change) : [];
                const previous = versions.filter(u => u.version !== stage.version);
                return <article key={stage.key}>
                    <strong>{stage.owner} · v{stage.version}</strong>
                    <p>{stage.task}</p>
                    {entry?.baseVersion && <p>基于 v{entry.baseVersion} 修改</p>}
                    {stageHandoffs(run, stage).map(s => <p key={s.key}>已交给 {s.owner} · {s.task}</p>)}
                    <p className="design-result-text">{assistantVisibleReply(turn?.reply || "") || "暂无可读摘要"}</p>
                    {turn && <Button size="small" onClick={() => onTurn(turn.turnId)}>返回原消息</Button>}
                    {!!nodes.length && <Button size="small" onClick={() => onLocate(nodes)}>定位画布 · {nodes.length} 个节点</Button>}
                    {!!previous.length && <details>
                        <summary>对照历史摘要 · {previous.length} 版</summary>
                        {previous.map(u => <div className="design-compare" key={u.turnId}>
                            <section>
                            <strong>v{stage.version} · 当前版本</strong>
                            <p className="design-result-text">{assistantVisibleReply(turn?.reply || "") || "暂无可读摘要"}</p>
                            </section>
                            <section>
                            <strong>v{u.version} · 历史版本</strong>
                            <p className="design-result-text">{assistantVisibleReply(turns.get(u.turnId)?.reply || "") || "历史摘要未载入"}</p>
                            </section>
                        </div>)}
                        <p>展开顶部阶段详情，选择返工可指定历史版本。</p>
                    </details>}
                </article>;
            })}
        </section>}
        {view === "工作记录" && <section className="design-results" aria-label="团队工作记录">
            {!usage.length && <p>还没有已结算的记录。</p>}
            {usage.map(u => {
                const stage = run.stages.find(s => s.key === u.stage);
                return <article key={u.turnId}>
                    <strong>{stage?.owner ?? u.stage} · {u.intent === "consult" && u.status === "done" ? "已回复咨询" : states[u.status ?? "done"]}</strong>
                    <p>{stage?.task}{u.version ? " · v" + u.version : ""}</p>
                    <p>{u.requests} 次请求 · {u.toolSteps} 步工具{u.durationMs != null && " · " + (u.durationMs / 1000).toFixed(1) + " 秒"}</p>
                    {turns.has(u.turnId) && <Button size="small" onClick={() => onTurn(u.turnId)}>返回原消息</Button>}
                </article>;
            })}
        </section>}
    </>;
}
