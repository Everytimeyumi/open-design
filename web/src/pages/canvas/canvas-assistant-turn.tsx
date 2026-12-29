import { AssistantReference } from "./assistant-reference";
import { App, Button } from "antd";
import copy from "copy-to-clipboard";
import { Crosshair, Undo2 } from "lucide-react";

import { ASSISTANT_PROPOSAL_INVALIDATED_TEXT, ASSISTANT_PROPOSAL_UNDONE_TEXT, agentAssistantFailureText, type AgentToolCall, type AssistantGenerationProposal, type AssistantScriptProposal, type AssistantTurn } from "@/services/api/agent-assistant";
import { ASSISTANT_UNDONE_INCOMPLETE_TEXT, assistantChangeSummary, assistantSkillLabel, assistantChangedNodeIds, assistantOrderTargetLines, assistantProductionProposalParts, assistantProposalText, assistantProposalProgress, assistantScriptProposalLines, assistantScriptResultStatusText, assistantTurnCanContinue, assistantUnresolvedFailures, assistantUndoFailureText, assistantVisibleReply } from "./canvas-assistant-copy";
import type { CanvasNodeData } from "@/types/canvas";
import { dismissedProposalKey, type AssistantTurnStatus } from "./use-canvas-assistant";
import { useEffectiveConfig } from "@/stores/use-config-store";
import { seedancePortraitModel } from "@/lib/seedance-portrait";
import { portraitGenerationError } from "@/lib/model-selection";
import { CanvasAssistantAttachments } from "./canvas-assistant-attachments";
import { CanvasAssistantDelegations } from "./canvas-assistant-delegations";
import { CanvasAssistantReply } from "./canvas-assistant-reply";
import { AgentIdentity } from "@/components/assistant/agent-identity";
import { CanvasAssistantOutputs } from "./canvas-assistant-outputs";
import { CanvasAssistantMediaFacts } from "./canvas-assistant-media-facts";
import { AssistantReasoning } from "@/components/ai/message-reasoning";
import { usePluginSlot } from "@/lib/plugins/slot-registry";
import { formatAssistantDiagnostics } from "@/services/diagnostics/assistant-diagnostics";
import { splitAssistantMentionText } from "./canvas-assistant-mentions";

type Props = {
    stageRecord?: boolean;
    stageTimeout?: boolean;
    canvasId?: string;
    sessionId?: string | null;
    turn: AssistantTurn;
    status?: AssistantTurnStatus;
    handledProposals: Set<string>;
    proposalFeedback?: Record<string, string>;
    /** Proposals whose 生成 click is still being checked or submitted. */
    runningProposalIds?: ReadonlySet<string>;
    generationDisabled?: boolean;
    reviewing?: string[];
    automaticStep?: boolean;
    onLocate: (nodeIds: string[]) => void;
    onUndo: (turnId: string) => void;
    onRunProposal: (proposal: AssistantGenerationProposal, turnId: string) => void;
    /** 打开统一审批弹窗：生成提案与脚本提案都从这里进。 */
    onReviewProposal: (kind: "generation" | "script", proposal: AssistantGenerationProposal | AssistantScriptProposal, turnId: string, alwaysAllowSession?: boolean) => void;
    onRunScriptProposal?: (proposal: AssistantScriptProposal, turnId: string, alwaysAllowSession: boolean) => void;
    runningScriptProposalIds?: ReadonlySet<string>;
    scriptProposalFeedback?: Record<string, string>;
    onDismissProposal: (proposalId: string) => void;
    onContinue?: () => void;
    nodes?: CanvasNodeData[];
    /** @ 引用记号的显示名（由画布节点、素材库与当前引用解析）；缺省时退回通用称呼。 */
    mentionLabels?: ReadonlyMap<string, string>;
    onCheckResults?: (nodeIds: string[]) => void;
    /** 思考区域是否展开；展开状态由调用方按回合持有，这里只负责显示。 */
    reasoningOpen?: boolean;
    onReasoningOpenChange?: (open: boolean) => void;
};

export function CanvasAssistantUserMessage({ text, selectedCount, continuationId, mentionLabels }: { text: string; selectedCount: number; continuationId?: string | null; mentionLabels?: ReadonlyMap<string, string> }) {
    if (!text && !selectedCount) return null;
    const automatic = Boolean(continuationId);
    return (
        <div className="canvas-assistant-user">
            {automatic ? <span className="canvas-assistant-chip">自动继续</span> : null}
            <span style={{ whiteSpace: "pre-wrap" }}>{automatic ? "生成已结束，继续检查结果和制作。" : splitAssistantMentionText(text, mentionLabels).map((part, index) => part.type === "mention"
                ? <AssistantReference key={index} token={part.token} label={part.text} />
                : <span key={index}>{part.text}</span>)}</span>
            {selectedCount > 0 ? <span className="canvas-assistant-meta">{automatic ? `关联了本次生成的 ${selectedCount} 个节点` : `带上了已选的 ${selectedCount} 个节点`}</span> : null}
        </div>
    );
}

export function CanvasAssistantTurnView({ reviewing, automaticStep, stageRecord, stageTimeout, turn, canvasId, sessionId, status, handledProposals, proposalFeedback, runningProposalIds, generationDisabled, onLocate, onUndo, onRunProposal, onReviewProposal, onRunScriptProposal, runningScriptProposalIds, scriptProposalFeedback, onDismissProposal, onContinue, nodes, mentionLabels, onCheckResults, reasoningOpen, onReasoningOpenChange }: Props) {
    const { message } = App.useApp();
    const config = useEffectiveConfig();
    const toolCardEntries = usePluginSlot("assistant.toolCard");
    const summary = assistantChangeSummary(turn.change);
    const changedNodeIds = assistantChangedNodeIds(turn.change);
    const changedCanvasCount = new Set(turn.change?.canvasChanges?.map(item => item.canvasId) || []).size;
    const failedActions = assistantUnresolvedFailures(turn.toolCalls);
    const undone = Boolean(status?.undone);
    const canContinue = Boolean(turn.error && assistantTurnCanContinue(turn.errorReason));
    // 停下前已经改了画布：保留改动，可在输入框确认后接着做；不自动重发。
    const stoppedWithChanges = Boolean(turn.cancelled && !turn.error && summary && !undone);
    const copyDiagnostics = async () => {
        try {
            const text = formatAssistantDiagnostics(turn, { canvasId, assistantSessionId: sessionId || undefined });
            if (await copy(text)) message.success("排查信息已复制"); else message.error("复制失败，请导出诊断包");
        } catch { message.error("复制失败，请导出诊断包"); }
    };
    // 确认入口统一到审批弹窗：这里不再直接执行，只展示生成参数。
    const stageText = stageRecord && turn.reply && !turn.error ? assistantVisibleReply(turn.reply) : "";
    const reviewProposal = (proposal: AssistantGenerationProposal) => onReviewProposal("generation", proposal, turn.turnId);
    const reviewScriptProposal = (proposal: AssistantScriptProposal, alwaysAllowSession: boolean) => onReviewProposal("script", proposal, turn.turnId, alwaysAllowSession);

    return (
        <div className="canvas-assistant-turn" data-turn-id={turn.turnId} tabIndex={-1}>
            {!automaticStep && <CanvasAssistantUserMessage text={turn.userText} selectedCount={turn.selectedNodeIds?.length ?? 0} continuationId={turn.continuationId} mentionLabels={mentionLabels} />}
            <CanvasAssistantAttachments attachments={turn.attachments || []} />
            {(turn.skills || []).map(skill => <span className="canvas-assistant-chip" key={skill.skillId}>{assistantSkillLabel(skill)}</span>)}
            <AgentIdentity agentId={turn.agentId} name={turn.agentName || "导演"} kind={turn.agentKind || "director"} />
            {/* 思考过程默认折叠，与下面的正文分开；工具活动和改动卡片仍在正文之后。 */}
            <AssistantReasoning segments={turn.reasoning || []} open={Boolean(reasoningOpen)} onOpenChange={(open) => onReasoningOpenChange?.(open)} />
            {turn.selectedModel && <p className="canvas-assistant-meta">{turn.selectedModel.replace(/^codex:([^:])/, "Codex · $1").replace("::", " · ")}</p>}
            {turn.reply && stageText.length > 800 ? (
                <div>
                    <p className="design-stage-excerpt">{stageText.slice(0, 140)}…</p>
                    <details className="design-stage-reply">
                        <summary>查看完整交付 · {stageText.length} 字</summary>
                        <CanvasAssistantReply text={turn.reply} />
                    </details>
                </div>
            ) : turn.reply ? <CanvasAssistantReply text={turn.reply} /> : null}
            <CanvasAssistantDelegations delegations={turn.delegations} leaderName={turn.agentName} />
            {turn.supplementInputs?.length ? turn.supplementInputs.map((input, index) => <div key={`supplement:${index}`} className="canvas-assistant-supplement">
                <CanvasAssistantUserMessage text={input.message} selectedCount={0} mentionLabels={mentionLabels} /><CanvasAssistantAttachments attachments={input.attachments || []} />
                {(input.skills || []).map(skill => <span className="canvas-assistant-chip" key={skill.skillId}>{assistantSkillLabel(skill)}</span>)}
            </div>) : (turn.supplements || []).map((text, index) => <div key={`supplement:${index}`} className="canvas-assistant-supplement"><CanvasAssistantUserMessage text={text} selectedCount={0} mentionLabels={mentionLabels} /></div>)}
            <CanvasAssistantMediaFacts calls={turn.toolCalls || []} nodes={nodes} />
            {(turn.toolCalls || []).map((call: AgentToolCall, idx: number) => {
                const match = toolCardEntries.find((entry) => entry.payload.toolName === call.tool);
                if (!match) return null;
                const CardComp = match.payload.component as React.ComponentType<Record<string, unknown>>;
                return (
                    <div key={`${call.toolCallId || call.tool}:${idx}`} className="canvas-assistant-card">
                        <CardComp
                            toolName={call.tool}
                            status={call.isError ? "failed" : "completed"}
                            input={call.args}
                            args={call.args}
                            output={call.mediaFacts}
                            result={call.mediaFacts ?? call.error}
                            error={call.error}
                        />
                    </div>
                );
            })}
            {turn.outputs?.length ? <CanvasAssistantOutputs outputs={turn.outputs} /> : null}
            {turn.cancelled && stoppedWithChanges ? (
                <div className="canvas-assistant-incomplete" role="status">
                    <strong>这一条已经停下了</strong>
                    <span>停下前的改动保留在画布上。</span>
                    {onContinue ? <>
                        <Button size="small" onClick={onContinue}>继续处理</Button>
                        <span className="canvas-assistant-meta">在输入框里确认或补充要求后发送。</span>
                    </> : null}
                </div>
            ) : turn.cancelled ? <p className="canvas-assistant-meta">这一条已经停下了。</p> : null}
            {turn.error && !(turn.errorReason === "design_stage_blocked" && turn.reply) ? (
                <div className={canContinue ? "canvas-assistant-incomplete" : "canvas-assistant-feedback"} role="status">
                    <strong>{stageTimeout && !undone ? "当前阶段超时" : canContinue ? "尚未完成" : "这一步没有完成"}</strong>
                    <span className={canContinue ? undefined : "canvas-assistant-failed"}>{undone ? ASSISTANT_UNDONE_INCOMPLETE_TEXT : stageTimeout ? "本次草稿未完成，之前的交付已保留。可在下方补充要求，再点「重试当前阶段」。" : agentAssistantFailureText(turn.errorReason ?? undefined, "这一轮没有全部完成，请核对已经落地的改动。")}</span>
                    {!stageTimeout && canContinue && onContinue && !undone ? <>
                        <Button size="small" onClick={onContinue}>继续处理</Button>
                        <span className="canvas-assistant-meta">在输入框里确认或补充要求后发送。</span>
                    </> : null}
                </div>
            ) : null}
            {turn.error || turn.cancelled ? <details><summary>查看详情</summary><Button size="small" onClick={() => void copyDiagnostics()}>复制排查信息</Button></details> : null}

            {failedActions.length > 0 ? (
                <div className="canvas-assistant-feedback" role="status">
                    {failedActions.map((text) => (
                        <span key={text} className="canvas-assistant-failed">
                            {text}
                        </span>
                    ))}
                </div>
            ) : null}

            {summary ? (
                <div className="canvas-assistant-change">
                    <strong>{summary}</strong>
                    {undone ? (
                        <span className="canvas-assistant-meta">{changedCanvasCount > 1 ? "已撤销这一轮全部画布改动" : "已撤销"}</span>
                    ) : (
                        <>
                            {changedCanvasCount > 1 ? <span className="canvas-assistant-meta">撤销会恢复这 {changedCanvasCount} 个画布本轮的全部改动。</span> : null}
                            <div className="canvas-assistant-card-actions">
                                {changedNodeIds.length > 0 ? (
                                    <Button type="text" size="small" icon={<Crosshair className="size-3.5" />} onClick={() => onLocate(changedNodeIds)}>
                                        在画布上查看
                                    </Button>
                                ) : null}
                                <Button type="text" size="small" icon={<Undo2 className="size-3.5" />} loading={status?.undoing} onClick={() => onUndo(turn.turnId)}>
                                    撤销这一轮
                                </Button>
                            </div>
                            {status?.undoFailure ? <span className="canvas-assistant-meta">{changedCanvasCount > 1 && status.undoFailure === "canvas_changed" ? "其中一个画布后来又改过，这一轮未撤销。" : assistantUndoFailureText(status.undoFailure)}</span> : null}
                        </>
                    )}
                </div>
            ) : null}

            {(turn.proposals || []).map((proposal) => {
                if (reviewing?.includes(proposal.proposalId)) return null;
                const prefix = `proposal:${proposal.proposalId}:`;
                const admittedOnCanvas = Boolean(nodes?.some((node) => (node.metadata?.taskClientOperationId || "").startsWith(prefix)));
                const started = handledProposals.has(proposal.proposalId) || admittedOnCanvas;
                const skipped = handledProposals.has(dismissedProposalKey(proposal.proposalId));
                const selectedModel = proposal.modelKey || proposal.model;
                const videoModels = proposal.production
                    ? proposal.production.targets.filter((target) => target.kind === "video").map((target) => target.modelKey)
                    : [selectedModel];
                const priceError = videoModels.filter((model) => seedancePortraitModel(model)).map((model) => portraitGenerationError(config, model)).find(Boolean) || "";
                const running = Boolean(runningProposalIds?.has(proposal.proposalId));
                const progress = started && nodes ? assistantProposalProgress(proposal, nodes) : null;
                const awaitingConfirmation = !started && !skipped && !undone && !turn.proposalsInvalidated;
                const productionParts = assistantProductionProposalParts(proposal, awaitingConfirmation);
                const orderTargetLines = assistantOrderTargetLines(proposal);
                const legacyProposalNote = !assistantVisibleReply(turn.reply || "") && proposal.note?.trim() ? proposal.note.trim() : "";
                return (
                    <div key={proposal.proposalId} className="canvas-assistant-card">
                        {legacyProposalNote ? (
                            <div className="canvas-assistant-proposal-note">
                                {legacyProposalNote.split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                            </div>
                        ) : null}
                        {productionParts ? (
                            <>
                                <div className="canvas-assistant-proposal-lines">
                                    {productionParts.header.split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                                </div>
                                {productionParts.targetLines.length > 0 ? (
                                    <details className="canvas-assistant-proposal-details">
                                        <summary>查看 {productionParts.targetLines.length} 项镜头与提示词明细</summary>
                                        <div className="canvas-assistant-proposal-targets">
                                            {productionParts.targetLines.map((line, index) => (
                                                <div key={proposal.production?.targets[index]?.nodeId || index} className="canvas-assistant-proposal-target">
                                                    {line.split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                                                </div>
                                            ))}
                                        </div>
                                    </details>
                                ) : null}
                                {productionParts.footer ? (
                                    <div className="canvas-assistant-meta canvas-assistant-proposal-lines">
                                        {productionParts.footer.split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                                    </div>
                                ) : null}
                            </>
                        ) : (
                            <>
                                <div className="canvas-assistant-proposal-lines">
                                    {assistantProposalText(proposal, awaitingConfirmation).split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                                </div>
                                {orderTargetLines.length > 0 ? (
                                    <details className="canvas-assistant-proposal-details">
                                        <summary>查看 {orderTargetLines.length} 项生成单明细</summary>
                                        <div className="canvas-assistant-proposal-targets">
                                            {orderTargetLines.map((line, index) => (
                                                <div key={proposal.targets?.[index]?.nodeId || index} className="canvas-assistant-proposal-target">
                                                    {line.split("\n").map((part, partIndex) => <div key={partIndex} className={part.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{part}</div>)}
                                                </div>
                                            ))}
                                        </div>
                                    </details>
                                ) : null}
                            </>
                        )}
                        {priceError && awaitingConfirmation ? <span className="canvas-assistant-meta" role="status">{priceError}</span> : null}
                        {!skipped && !running && ((!undone && !turn.proposalsInvalidated) || started) && proposalFeedback?.[proposal.proposalId] ? <span className="canvas-assistant-meta" role="status" style={{ overflowWrap: "anywhere" }}>{proposalFeedback[proposal.proposalId]}</span> : null}
                        {started ? (
                            <>
                                <span className="canvas-assistant-meta" role="status">{progress?.text || "已开始生成"}</span>
                                {progress && onCheckResults && !undone && !proposal.production ? <div className="canvas-assistant-card-actions">
                                    <Button size="small" disabled={running || !progress.ready} onClick={() => onCheckResults(progress.nodeIds)}>检查结果</Button>
                                    <span className="canvas-assistant-meta">填入检查要求后，由你发送。</span>
                                </div> : null}
                            </>
                        ) : undone ? (
                            <span className="canvas-assistant-meta">{ASSISTANT_PROPOSAL_UNDONE_TEXT}</span>
                        ) : skipped ? (
                            <span className="canvas-assistant-meta">这次没有生成</span>
                        ) : turn.proposalsInvalidated ? (
                            <span className="canvas-assistant-meta" role="status">{ASSISTANT_PROPOSAL_INVALIDATED_TEXT}</span>
                        ) : (
                            <div className="canvas-assistant-card-actions">
                                <Button size="small" type="primary" autoInsertSpace={false} loading={running} disabled={generationDisabled || Boolean(priceError)} onClick={() => reviewProposal(proposal)}>
                                    {proposal.production ? "确认并制作整片" : "生成"}
                                </Button>
                                <Button size="small" disabled={running} onClick={() => onDismissProposal(proposal.proposalId)}>
                                    先不用
                                </Button>
                            </div>
                        )}
                    </div>
                );
            })}

            {(turn.scriptProposals || []).map((proposal) => {
                const running = Boolean(runningScriptProposalIds?.has(proposal.proposalId)) || proposal.status === "running";
                const finished = proposal.status === "completed" || proposal.status === "failed" || proposal.status === "cancelled" || Boolean(proposal.result);
                const skipped = handledProposals.has(dismissedProposalKey(proposal.proposalId)) || proposal.status === "skipped";
                const awaitingConfirmation = !finished && !running && !skipped && !undone && !turn.proposalsInvalidated;
                const lines = assistantScriptProposalLines(proposal, awaitingConfirmation);
                const feedback = scriptProposalFeedback?.[proposal.proposalId] || proposalFeedback?.[proposal.proposalId];
                const hasOutput = Boolean(proposal.result && (proposal.result.stdout || proposal.result.stderr));
                return (
                    <div key={proposal.proposalId} className="canvas-assistant-card">
                        <div className="canvas-assistant-proposal-lines">
                            {lines.map((line, index) => (
                                <div key={index} className={line.length > 80 ? "canvas-assistant-pretty-line" : undefined}>{line}</div>
                            ))}
                        </div>
                        {feedback ? <span className="canvas-assistant-meta" role="status" style={{ overflowWrap: "anywhere" }}>{feedback}</span> : null}
                        {finished ? (
                            <>
                                <span className="canvas-assistant-meta" role="status">{assistantScriptResultStatusText(proposal)}</span>
                                {hasOutput ? (
                                    <details className="canvas-assistant-proposal-details">
                                        <summary>查看脚本输出</summary>
                                        <div className="canvas-assistant-proposal-targets">
                                            {proposal.result?.stdout ? (
                                                <div className="canvas-assistant-proposal-target">
                                                    <div className="canvas-assistant-meta">标准输出：</div>
                                                    <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: 0 }}>{proposal.result.stdout}</pre>
                                                </div>
                                            ) : null}
                                            {proposal.result?.stderr ? (
                                                <div className="canvas-assistant-proposal-target">
                                                    <div className="canvas-assistant-meta">错误输出：</div>
                                                    <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: 0 }}>{proposal.result.stderr}</pre>
                                                </div>
                                            ) : null}
                                        </div>
                                    </details>
                                ) : null}
                            </>
                        ) : running ? (
                            <span className="canvas-assistant-meta" role="status">正在运行脚本…</span>
                        ) : undone ? (
                            <span className="canvas-assistant-meta">这一轮已撤销，不会运行脚本。</span>
                        ) : skipped ? (
                            <span className="canvas-assistant-meta">这次没有运行脚本</span>
                        ) : turn.proposalsInvalidated ? (
                            <span className="canvas-assistant-meta" role="status">已失效，请让助手重新提出脚本运行请求。</span>
                        ) : (
                            <div className="canvas-assistant-card-actions">
                                <Button size="small" type="primary" autoInsertSpace={false} loading={running} disabled={generationDisabled} onClick={() => reviewScriptProposal(proposal, false)}>
                                    运行脚本
                                </Button>
                                <Button size="small" disabled={generationDisabled || running} onClick={() => reviewScriptProposal(proposal, true)}>
                                    本对话始终允许
                                </Button>
                                <Button size="small" disabled={running} onClick={() => onDismissProposal(proposal.proposalId)}>
                                    先不用
                                </Button>
                            </div>
                        )}
                    </div>
                );
            })}
        </div>
    );
}
