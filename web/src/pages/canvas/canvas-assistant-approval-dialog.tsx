import { useSeries } from "@/components/series-entry";
import { useImageCreation } from "@/components/creation-image-dialog";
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

/** 从已冻结的目标统计输出数量，整片和多模型提案都保留各自的参数与参考素材。 */
function GenerationSummary({ proposals }: { proposals: AssistantGenerationProposal[] }) {
    const counts = { image: 0, video: 0, audio: 0 };
    const models = new Set<string>();
    const lines = proposals.flatMap(proposal => {
        const targets = proposal.production?.targets ?? (proposal.targets?.length ? proposal.targets : proposal.order?.targetViews);
        if (targets?.length) {
            for (const target of targets) {
                const count = Number(target.parameters?.count);
                counts[target.kind] += Number.isSafeInteger(count) && count > 0 ? count : 1;
                models.add(target.modelKey === proposal.modelKey && proposal.model ? proposal.model :
                    target.modelKey?.split("::").pop() || proposal.model);
            }
        } else {
            counts[proposal.kind] += proposal.nodeIds.length;
        }
        if (!proposal.production) models.add(proposal.model || proposal.modelKey?.split("::").pop() || proposal.order?.model || "已选模型");
        const parts = assistantProductionProposalParts(proposal, false);
        if (parts) return [parts.header, ...parts.targetLines];
        const details = assistantOrderTargetLines(proposal);
        return details.length ? details : [assistantProposalText(proposal, false)];
    });
    const outputs = [counts.image && counts.image + " 张图片", counts.video && counts.video + " 段视频",
        counts.audio && counts.audio + " 段音频"].filter(Boolean).join("、");
    return <>
        <div className="canvas-assistant-confirm-title">即将生成 {outputs}</div>
        <div className="canvas-assistant-generation-models">{[...models].join(" · ")}</div>
        {proposals.some(p => p.production) && <div>生成后自动完成声音、字幕和剪辑。</div>}
        <details className="canvas-assistant-proposal-details">
            <summary>查看提示词与参数</summary>
            {lines.map((line, index) => <div className="canvas-assistant-proposal-target" key={index}>{line}</div>)}
        </details>
    </>;
}

export function CanvasAssistantApprovalDialog({ approval, busy = false, disabledReason, onCancel, onAdjust, onConfirm }: Props) {
    const series = useSeries();
    const openImage = useImageCreation();
    const image = approval?.kind === "generation" ? approval.proposal as AssistantGenerationProposal : null;
    const targets = image?.targets?.length ? image.targets : image?.order?.targetViews;
    const target = !approval?.batch && image?.kind === "image" && !image.production && !image.parked && targets?.length === 1 ? targets[0] : null;
    const isScript = approval?.kind === "script";
    const proposal = approval?.proposal;
    if (!approval || !proposal) return null;
    const proposals = approval.batch ?? (image ? [image] : []);
    const ids = proposals.flatMap(p => p.production?.targets.map(t => t.nodeId) ?? p.nodeIds);
    const reason = disabledReason || (new Set(ids).size < ids.length ? "同一节点有多个方案，请取消后在对话中单独选择。" : "");
    const title = isScript ? "确认运行脚本？" : "确认生成";
    const canReview = series && !isScript && ids.length > 1 && proposals.every(p => p.kind === "image" &&
        !p.parked && !p.production && (p.targets || p.order?.targetViews || []).every(t => t.kind === "image")) && series.canStart(ids);
    const okText = isScript ? "运行脚本" : canReview ? "原方案全部生成" : "确认生成";
    return (
        <div className="canvas-assistant-card canvas-assistant-composer-prompt canvas-assistant-approval" role="dialog" aria-label={title}>
            {isScript && <p className="canvas-assistant-confirm-title">{title}</p>}
            <div className="canvas-assistant-approval-body">
                {isScript ? assistantScriptProposalLines(proposal as AssistantScriptProposal, true)
                    .map((line, index) => <div key={index}>{line}</div>) : <GenerationSummary proposals={proposals} />}
            </div>
            {canReview && <div className="flex flex-wrap items-center gap-2">
                <Button size="small" disabled={busy || !!reason} onClick={() => { onCancel(); series.open(ids); }}>
                    先生成样片或调整参考图
                </Button>
                <span className="canvas-assistant-meta">从画布草稿另行确认，原提案不提交。</span>
            </div>}
            {reason ? <p className="canvas-assistant-meta" role="status">{reason}</p> : null}
            <div className="canvas-assistant-card-actions">
                <Button size="small" onClick={onCancel} disabled={busy}>取消</Button>
                {openImage && target && !target.referenceNodeIds?.length && <Button size="small" disabled={busy || !!disabledReason}
                    onClick={() => { onCancel(); openImage({ prompt: target.prompt, model: target.modelKey }); }}>换模型另建图片</Button>}
                <Button size="small" onClick={onAdjust} disabled={busy}>调整要求</Button>
                <Button size="small" type="primary" onClick={onConfirm} loading={busy} disabled={busy || Boolean(reason)}>{okText}</Button>
            </div>
        </div>
    );
}