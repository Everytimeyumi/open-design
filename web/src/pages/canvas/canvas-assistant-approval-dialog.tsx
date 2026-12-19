// 助手生成审批：模型、参数与参考素材一次性确认，直接内嵌在输入区里（不使用 Modal）。
// 输入区确认不会盖住画布，用户可以对照助手要改的内容做判断。
import { Button } from "antd";

import type { AssistantGenerationProposal, AssistantScriptProposal } from "@/services/api/agent-assistant";

import { assistantOrderTargetLines, assistantProductionProposalParts, assistantProposalText, assistantScriptProposalLines } from "./canvas-assistant-copy";
import type { AssistantApproval } from "./use-canvas-assistant";

type Props = {
    approval: AssistantApproval | null;
    /** 正在提交：按钮禁用并显示 loading。 */
    busy?: boolean;
    /** 只读或已失效：给出不能确认的原因。 */
    disabledReason?: string;
    onCancel: () => void;
    onAdjust: () => void;
    onConfirm: () => void;
};

/** 生成提案的展示内容：整片方案优先，否则用生成单明细。 */
function generationLines(proposal: AssistantGenerationProposal): string[] {
    const parts = assistantProductionProposalParts(proposal, true);
    if (parts) return [parts.header, ...parts.targetLines, ...(parts.footer ? [parts.footer] : [])].filter(Boolean);
    const lines = assistantOrderTargetLines(proposal);
    return lines.length ? lines : [assistantProposalText(proposal, true)];
}

export function CanvasAssistantApprovalDialog({ approval, busy = false, disabledReason, onCancel, onAdjust, onConfirm }: Props) {
    const isScript = approval?.kind === "script";
    const proposal = approval?.proposal;
    if (!approval || !proposal) return null;
    const lines = isScript
        ? assistantScriptProposalLines(proposal as AssistantScriptProposal, true)
        : generationLines(proposal as AssistantGenerationProposal);
    const title = isScript ? "确认运行脚本？" : "确认生成";
    const okText = isScript ? "运行脚本" : "确认生成";
    return (
        <div className="canvas-assistant-card canvas-assistant-composer-prompt canvas-assistant-approval" role="dialog" aria-label={title}>
            <p className="canvas-assistant-confirm-title">{title}</p>
            <div className="canvas-assistant-approval-body">
                {lines.map((line, index) => <div key={index}>{line}</div>)}
            </div>
            {disabledReason ? <p className="canvas-assistant-meta" role="status">{disabledReason}</p> : null}
            <div className="canvas-assistant-card-actions">
                <Button size="small" onClick={onCancel} disabled={busy}>取消</Button>
                <Button size="small" onClick={onAdjust} disabled={busy}>调整要求</Button>
                <Button size="small" type="primary" onClick={onConfirm} loading={busy} disabled={Boolean(disabledReason)}>{okText}</Button>
            </div>
        </div>
    );
}