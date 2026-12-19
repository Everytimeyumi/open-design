import { Button } from "antd";
import { ListTodo } from "lucide-react";

import type { AssistantPlan } from "@/services/api/agent-assistant";

type Props = {
    plan: AssistantPlan;
    busy?: boolean;
    onCancel: () => void;
    onAdjust: () => void;
    onStart: () => void;
};

/** `/plan` 回合结束后的执行确认：直接出现在输入区里，对齐外部 Agent 的计划批准交互。 */
export function CanvasAssistantPlanConfirm({ plan, busy, onCancel, onAdjust, onStart }: Props) {
    const pending = plan.items.filter((item) => item.status !== "done");
    const first = pending[0];
    const summary = plan.goal || (first ? `${pending.length} 个步骤：${first.title}${pending.length > 1 ? " 等" : ""}` : "");
    return (
        <div className="canvas-assistant-card canvas-assistant-composer-prompt canvas-assistant-plan-confirm" role="dialog" aria-label="确认执行计划">
            <div className="canvas-assistant-plan-confirm-head">
                <ListTodo className="size-3.5" aria-hidden="true" />
                <span className="canvas-assistant-confirm-title">计划已就绪，开始执行吗？</span>
                <span className="canvas-assistant-meta">{pending.length} 项待做</span>
            </div>
            {summary ? <p className="canvas-assistant-meta">{summary}</p> : null}
            <p className="canvas-assistant-meta">执行时遇到需要生成或确认的操作，仍会先向你确认。</p>
            <div className="canvas-assistant-card-actions">
                <Button size="small" type="text" disabled={busy} onClick={onCancel}>暂不执行</Button>
                <Button size="small" disabled={busy} onClick={onAdjust}>调整计划</Button>
                <Button size="small" type="primary" loading={busy} onClick={onStart}>开始执行</Button>
            </div>
        </div>
    );
}