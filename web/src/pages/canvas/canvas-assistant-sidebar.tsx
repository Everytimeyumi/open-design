import { designStageView } from "./design-stage-view";
import { useAssistantResume } from "./use-assistant-resume";
import { AssistantActivity } from "./canvas-assistant-activity";
import { useSeries } from "@/components/series-entry";
import { createClientId } from "@/lib/client-id";
import { App, Button, Dropdown, Tooltip } from "antd";
import { History, MessageSquarePlus, Trash2, X, ArrowUpRight } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { AppDrawer } from "@/components/ui/product/app-drawer";
import { assetLibraryQueryKey, assetPickerQueryKey } from "@/components/assets/asset-view-session";
import { usePersonalAssetLibrary } from "@/hooks/use-personal-asset-library";
import { appQueryClient } from "@/lib/query-client";
import { buildAssetMentionReferences, canvasResourceMentionToken, referencedAssetIdsInPrompt, type CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";
import type { AssistantAttachment, AssistantGenerationProposal, AssistantScriptProposal, AssistantSkillSelection, AssistantPlan } from "@/services/api/agent-assistant";
import type { CanvasNodeData } from "@/types/canvas";
import { listAddedSkills, type Skill } from "@/services/api/skills";
import { SkillInstallModal } from "@/pages/skills/skill-install-modal";
import { AssistantPublicationEntry } from "@/pages/skills/assistant-publication-entry";
import { Link, useNavigate } from "react-router";
import { attachmentFromCanvasReference, attachmentRangeError, readAssistantInputDraft, saveAssistantInputDraft, uploadAssistantAttachment, type AssistantInputDraft } from "@/services/assistant-attachments";
import { useDesignSequence } from "./use-design-sequence";
import { DesignPlan, type PlanSelection } from "./design-plan";
import { DesignResults, type TeamView } from "./design-results";
import { quickImage } from "./quick-image";
import { AssistantReferences } from "./assistant-reference";
import { MemberPicker, TargetChoice, targetAvailable, type MemberTarget } from "./design-target";
import { DesignMembers } from "./design-members";
import { DesignStages, useDesignRun } from "./design-stages";
import { CanvasAssistantAttachments } from "./canvas-assistant-attachments";
import { ASSISTANT_CONTINUE_PROMPT, ASSISTANT_CHECK_RESULTS_PROMPT, ASSISTANT_STARTER_PROMPTS, appendAssistantDraft, assistantSkillLabel, assistantStatusNotice, assistantVisibleReply } from "./canvas-assistant-copy";
import { CanvasAssistantApprovalDialog } from "./canvas-assistant-approval-dialog";
import { CanvasAssistantPlanConfirm } from "./canvas-assistant-plan-confirm";
import { CanvasAssistantComposer } from "./canvas-assistant-composer";
import { CodexPreview } from "./codex-preview";
import { useAssistantChoice } from "./use-assistant-choice";
import { AssistantImageCard, useImageCreation } from "@/components/creation-image-dialog";
import { CanvasAssistantTurnView, CanvasAssistantUserMessage } from "./canvas-assistant-turn";
import { CanvasAssistantReply } from "./canvas-assistant-reply";
import { CanvasAssistantDelegations } from "./canvas-assistant-delegations";
import { CanvasAssistantContextUsage } from "./canvas-assistant-context-usage";
import { parsePlanCommand } from "./canvas-assistant-plan-command";
import { CanvasAssistantConfirmDialog } from "./canvas-assistant-confirm";
import { CanvasAssistantQuestionCard } from "./canvas-assistant-question";
import { buildAssistantMentionLabels } from "./canvas-assistant-mentions";
import { CanvasAssistantAgentPicker } from "./canvas-assistant-agent-picker";
import { AgentIdentity } from "@/components/assistant/agent-identity";
import { AssistantReasoning } from "@/components/ai/message-reasoning";
import { usePluginSlot } from "@/lib/plugins/slot-registry";
import { ASSISTANT_LIVE_TURN_KEY, ASSISTANT_MAX_WIDTH, ASSISTANT_MIN_WIDTH, type AssistantApproval, type CanvasAssistantController } from "./use-canvas-assistant";
import { isAssistantProviderUnreadyReason } from "./canvas-assistant-recovery";
import { agentPermissionCeiling } from "@/services/api/assistant-agents";
import "./canvas-assistant-sidebar.css";

type Props = {
    assistant: CanvasAssistantController;
    onCodexInsert?: (files: File[]) => Promise<boolean>;
    canvasTitle: string;
    dockable: boolean;
    readOnly: boolean;
    selectedNodeIds: string[];
    references: CanvasResourceReference[];
    onLocateNodes: (nodeIds: string[]) => void;
    onRunProposal: (proposal: AssistantGenerationProposal, turnId: string) => void;
    onOpenModelSettings: () => void;
    proposalFeedback?: Record<string, string>;
    runningProposalIds?: ReadonlySet<string>;
    nodes?: CanvasNodeData[];
    continuation?: { pending: boolean; notice: string; stop: () => Promise<void>; refresh: () => void };
};

const PLAN_STATUS_TEXT: Record<AssistantPlan["items"][number]["status"], string> = { todo: "待做", doing: "进行中", done: "已完成", needs_user: "等待确认", blocked: "需要处理" };

/** 审批弹窗里「调整要求」写进草稿的前缀。 */
const ASSISTANT_ADJUST_PROMPT = "请调整以下生成方案：";

export function CanvasAssistantPlan({ plan }: { plan: AssistantPlan | null | undefined }) {
    if (!plan?.items.length) return null;
    return <details className="canvas-assistant-card canvas-assistant-plan" open aria-label="当前制作计划">
        <summary>步骤进度 · {plan.items.filter(item => item.status === "done").length}/{plan.items.length}</summary>
        {plan.goal ? <p>{plan.goal}</p> : null}
        <ol>{plan.items.map(item => <li key={item.id}>
            <span>{item.title}</span><span className="canvas-assistant-meta">{PLAN_STATUS_TEXT[item.status]}</span>
            {item.note ? <span className="canvas-assistant-meta canvas-assistant-plan-note">{item.note}</span> : null}
        </li>)}</ol>
    </details>;
}

export function CanvasAssistantSidebar(props: Props) {
    const series = useSeries();
    const { assistant, dockable, readOnly, selectedNodeIds, references, onLocateNodes, onRunProposal, onOpenModelSettings } = props;
    const { message } = App.useApp();
    const [draft, setDraft] = useState("");
    const [attachments, setAttachments] = useState<AssistantAttachment[]>([]);
    const [selectedSkills, setSelectedSkills] = useState<AssistantSkillSelection[]>([]);
    const [uploads, setUploads] = useState<{ id: string; file: File; busy: boolean; error?: string }[]>([]);
    const attachmentCount = useRef(0);
    attachmentCount.current = attachments.length + uploads.length;
    const [inputError, setInputError] = useState("");
    const [draftLoaded, setDraftLoaded] = useState(false);
    const [draftReadAttempt, setDraftReadAttempt] = useState(0);
    const [loadedDraftIdentity, setLoadedDraftIdentity] = useState<string | null>(null);
    const draftWriteVersion = useRef(0);
    const [skillsOpen, setSkillsOpen] = useState(false);
    const [skillInstallOpen, setSkillInstallOpen] = useState(false);
    const [skillInstallGeneration, setSkillInstallGeneration] = useState(0);
    const [referencePickerOpen, setReferencePickerOpen] = useState(false);
    const [availableSkills, setAvailableSkills] = useState<Skill[]>([]);
    const [skillsLoading, setSkillsLoading] = useState(false);
    const [skillsError, setSkillsError] = useState("");
    const agentSkillIds = assistant.selectedAgent?.skillIds;
    const skillInScope = useCallback((skillId: string) => !agentSkillIds || agentSkillIds === "*" || agentSkillIds.includes(skillId), [agentSkillIds]);
    const inputGeneration = useRef(0);
    const draftIdentity = assistant.canvasId;
    const [selectionAttached, setSelectionAttached] = useState(true);
    const [resultSelection, setResultSelection] = useState<AssistantInputDraft["resultSelection"]>(null);
    const resultNodeIds = assistant.sessionId && resultSelection?.sessionId === assistant.sessionId ? resultSelection.nodeIds : [];
    const teamQuery = useDesignRun(assistant);
    const sequence = useDesignSequence(assistant);
    const [teamTab, setTeamTab] = useState<{ scope: string; view: TeamView }>();
    const teamScope = JSON.stringify([assistant.canvasId, assistant.sessionId, assistant.agentId, teamQuery.data?.run?.runId]);
    const view = teamTab?.scope === teamScope && teamQuery.data?.run && !assistant.streaming ? teamTab.view : "对话";
    const teamTurns = useMemo(() => new Set(assistant.turns.map(turn => turn.turnId)), [assistant.turns]);
    const stageRecords = useMemo(() => new Set(teamQuery.data?.run?.usage?.filter(u => u.status === "done" && u.version)
        .map(u => u.turnId)), [teamQuery.data]);
    const designTeam = assistant.agentId.startsWith("od_team_") && assistant.selectedAgent?.kind === "team" ? assistant.selectedAgent : null;
    const [target, setTarget] = useState<MemberTarget>();
    const designRun = teamQuery.data?.run;
    const stageView = designRun && designStageView(designRun);
    const timeoutTurn = stageView?.last?.status === "timeout" && stageView.next?.key === stageView.last.stage ? stageView.last.turnId : undefined;
    const [planSelection, setPlanSelection] = useState<PlanSelection>();
    const preview = designTeam && !designRun && !assistant.streaming && !teamQuery.isError && !teamQuery.isFetching
        ? designTeam.designInfo?.plan : undefined;
    const selectedPlan = preview && planSelection?.scope === teamScope ? planSelection : undefined;
    const invalidPlan = (!!designTeam && teamQuery.isError) ||
        (!!selectedPlan && (!selectedPlan.outputs.length || selectedPlan.version !== preview?.version));
    const targetBlocked = !!target && (!targetAvailable(target, designRun, teamScope) ||
        teamQuery.isFetching || teamQuery.isError || assistant.streaming || parsePlanCommand(draft).planMode);
    function selectMember(key: string) {
        const stage = designRun?.stages.find(s => s.key === key && !s.historyOnly);
        if (!stage?.ownerId || !designRun) return;
        setTarget({ scope: teamScope, stage: key, ownerId: stage.ownerId, owner: stage.owner,
            revision: designRun.revision, kind: "consult" });
        setTeamTab(undefined);
        setFocusSignal(n => n + 1);
    }
    const [teamActions, setTeamActions] = useState<HTMLDivElement | null>(null);
    const logRef = useRef<HTMLDivElement | null>(null);
    function locateTurn(turnId: string) {
        setTeamTab(undefined);
        requestAnimationFrame(() => {
            const turn = logRef.current?.querySelector<HTMLElement>(`[data-turn-id="${CSS.escape(turnId)}"]`);
            if (!turn) return;
            followLatestRef.current = false;
            const reply = turn.querySelector<HTMLDetailsElement>(".design-stage-reply");
            if (reply) reply.open = true;
            turn.focus({ preventScroll: true });
            turn.scrollIntoView({ block: "start" });
        });
    }
    const sidebarRef = useRef<HTMLDivElement | null>(null);
    const followLatestRef = useRef(true);
    const mediaReferences = references.filter(item => ["image", "video", "audio"].includes(item.kind));
    // 用户消息里的 @ 引用记号要显示成节点/素材的名字：节点与当前引用从 props 取，素材库与输入框共用同一份查询缓存。
    const assets = usePersonalAssetLibrary();
    const resources = useMemo(() => [...references, ...buildAssetMentionReferences(assets)], [references, assets]);
    const referenceContext = useMemo(() => ({ items: new Map(resources.map(r => [canvasResourceMentionToken(r), r])), locate: onLocateNodes }), [resources, onLocateNodes]);
    const seriesTask = !!series && (series.label !== "系列创作" || /系列|分镜|多张|组图/.test(assistant.pendingUserText || assistant.turns.at(-1)?.userText || ""));
    const mentionLabels = useMemo(() => buildAssistantMentionLabels(references, props.nodes ?? [], assets), [references, props.nodes, assets]);
    const resume = useAssistantResume(assistant, !!series);
    const questionPending = resume.blocked || Boolean(assistant.pendingQuestion?.questions.length);
    const confirmPending = Boolean(assistant.pendingConfirm?.toolCalls.length);
    // 计划模式回合结束后在输入区弹确认：用户同意才进入执行，也可以让助手调整或暂不执行。
    const [dismissedPlanTurn, setDismissedPlanTurn] = useState<string | null>(null);
    const latestTurn = assistant.turns.at(-1);
    const latestTurnId = latestTurn?.turnId ?? "";
    const planPromptVisible = Boolean(
        latestTurn?.planMode
        && !latestTurn.error
        && !latestTurn.cancelled
        && !assistant.streaming
        && !assistant.sessionBusy
        && !assistant.awaitingReceipt
        && !readOnly
        && dismissedPlanTurn !== latestTurnId
        && assistant.plan?.items.some(item => item.status !== "done"),
    );

    useEffect(() => {
        const generation = ++inputGeneration.current;
        setTarget(undefined);
        setDraftLoaded(false); setLoadedDraftIdentity(null); setDraft(""); setAttachments([]); setSelectedSkills([]); setResultSelection(null); setUploads([]); setInputError(""); setAvailableSkills([]); setSkillsOpen(false); setSkillInstallOpen(false); setReferencePickerOpen(false);
        void readAssistantInputDraft(assistant.canvasId).then(saved => {
            if (generation !== inputGeneration.current) return;
            if (saved) { setDraft(saved.text || ""); setAttachments(saved.attachments || []); setSelectedSkills(saved.skills || []); setResultSelection(saved.resultSelection ?? null); }
            setDraftLoaded(true);
            setLoadedDraftIdentity(draftIdentity);
        }).catch(() => { if (generation === inputGeneration.current) { setInputError("暂时无法读取未发送的素材，请重新添加。"); setDraftLoaded(true); } });
    }, [assistant.canvasId, draftIdentity, draftReadAttempt]);

    useEffect(() => {
        if (!draftLoaded || loadedDraftIdentity !== draftIdentity) return;
        const generation = inputGeneration.current;
        const version = ++draftWriteVersion.current;
        void saveAssistantInputDraft(assistant.canvasId, { text: draft, attachments, skills: selectedSkills, resultSelection })
            .catch(() => { if (generation === inputGeneration.current && version === draftWriteVersion.current) setInputError("未发送内容暂时无法保存，请保持窗口打开。"); });
    }, [assistant.canvasId, attachments, draft, draftIdentity, draftLoaded, loadedDraftIdentity, selectedSkills, resultSelection]);

    const upload = useCallback(async (id: string, file: File) => {
        const generation = inputGeneration.current;
        setUploads(items => items.map(item => item.id === id ? { ...item, busy: true, error: undefined } : item));
        try {
            const attachment = await uploadAssistantAttachment(file, id);
            if (generation !== inputGeneration.current) return;
            void appQueryClient.invalidateQueries({ queryKey: assetLibraryQueryKey() });
            void appQueryClient.invalidateQueries({ queryKey: assetPickerQueryKey() });
            setAttachments(items => [...items, attachment]); setUploads(items => items.filter(item => item.id !== id));
        } catch (error) {
            if (generation !== inputGeneration.current) return;
            setUploads(items => items.map(item => item.id === id ? { ...item, busy: false, error: error instanceof Error ? error.message : "上传没有完成" } : item));
        }
    }, []);

    const addFiles = useCallback((files: File[]) => {
        if (readOnly || !draftLoaded || loadedDraftIdentity !== draftIdentity) return;
        if (attachmentCount.current + files.length > 8) { setInputError("一次最多添加 8 份参考素材"); return; }
        setInputError("");
        attachmentCount.current += files.length;
        const entries = files.map(file => ({ id: createClientId(), file, busy: true }));
        setUploads(items => [...items, ...entries]);
        entries.forEach(item => void upload(item.id, item.file));
    }, [attachments.length, draftIdentity, draftLoaded, loadedDraftIdentity, readOnly, upload, uploads.length]);

    const loadSkills = useCallback(async () => {
        setSkillsLoading(true); setSkillsError("");
        try {
            const data = await listAddedSkills();
            setAvailableSkills(data.skills.filter(skill => skill.status === 1 && skill.isAdded && skillInScope(skill.skillId)));
        }
        catch { setSkillsError("没有读到已安装技能，请重试。"); }
        finally { setSkillsLoading(false); }
    }, [skillInScope]);

    // 换到只允许部分技能的助手后，已选技能里超出范围的立刻摘掉，避免发送时才被拒。
    useEffect(() => {
        setSelectedSkills(items => {
            const next = items.filter(skill => skillInScope(skill.skillId));
            return next.length === items.length ? items : next;
        });
    }, [skillInScope]);

    const selectedSkillsRef = useRef(selectedSkills);
    selectedSkillsRef.current = selectedSkills;
    const previousAgentId = useRef(assistant.agentId);
    useEffect(() => {
        const changed = previousAgentId.current !== assistant.agentId;
        previousAgentId.current = assistant.agentId;
        if (!changed) return;
        const dropped = selectedSkillsRef.current.filter(skill => !skillInScope(skill.skillId));
        if (dropped.length) message.info(`已移除这位助手不支持的技能：${dropped.map(skill => skill.skillName || skill.skillId).join("、")}`);
    }, [assistant.agentId, skillInScope, message]);

    // 新的一条选择又可以被带上：用户移除只对当前这条消息生效。
    useEffect(() => {
        setSelectionAttached(true);
    }, [selectedNodeIds.join(",")]);

    const [slowStreamingHint, setSlowStreamingHint] = useState(false);
    useEffect(() => {
        if (!assistant.streaming || assistant.streamed || assistant.lifecycleNotice || assistant.reasoning.length) {
            setSlowStreamingHint(false);
            return;
        }
        setSlowStreamingHint(false);
        const timer = setTimeout(() => setSlowStreamingHint(true), 12_000);
        return () => clearTimeout(timer);
    }, [assistant.streaming, assistant.streamed, assistant.lifecycleNotice, assistant.reasoning.length]);

    const turnCount = assistant.turns.length;
    useLayoutEffect(() => {
        const node = logRef.current;
        if (!node || !followLatestRef.current) return;
        const frame = requestAnimationFrame(() => {
            if (followLatestRef.current && node.scrollHeight - node.scrollTop > node.clientHeight + 1)
                node.scrollTop = node.scrollHeight;
        });
        return () => cancelAnimationFrame(frame);
    }, [turnCount, assistant.streamed, assistant.reasoning, assistant.pendingUserText, assistant.lifecycleNotice, props.proposalFeedback]);

    const single = !!props.onCodexInsert && assistant.selectedAgent?.kind !== "team" && !(assistant.selectedAgent?.designInfo && assistant.selectedAgent.modelKey);
    const choice = useAssistantChoice(assistant, single);
    const openImage = useImageCreation();
    const notice = !choice.selected && assistant.status && !assistant.status.available && assistant.status.reason !== "host_starting" ? assistantStatusNotice(assistant.status.reason) : null;
    const inputReady = draftLoaded && loadedDraftIdentity === draftIdentity;
    const composerDisabled = readOnly || !inputReady;
    const composerReason = readOnly ? "这个画布是只读的，不能让助手改动。" : !draftLoaded ? "正在读取未发送内容…" : loadedDraftIdentity !== draftIdentity ? "未能读取草稿，请重新读取后继续。" : undefined;
    const attachedIds = [...new Set([...(selectionAttached ? selectedNodeIds : []), ...resultNodeIds])];
    const prepareResultCheck = useCallback((nodeIds: string[]) => {
        if (!inputReady || readOnly || assistant.streaming || assistant.sessionBusy || !assistant.sessionId) return;
        setDraft(current => appendAssistantDraft(current, ASSISTANT_CHECK_RESULTS_PROMPT));
        setResultSelection(current => ({ sessionId: assistant.sessionId!, nodeIds: [...new Set([...(current?.sessionId === assistant.sessionId ? current.nodeIds : []), ...nodeIds])] }));
    }, [assistant.sessionId, assistant.sessionBusy, assistant.streaming, inputReady, readOnly]);

    // ---- 生成审批弹窗 ----
    // 实时回合的提案会自动入队；历史回合只保留卡片上的手动审阅入口。
    const [focusSignal, setFocusSignal] = useState(0);
    const [approvalSubmitting, setApprovalSubmitting] = useState(false);
    const activeApproval = assistant.activeApproval;
    // 只展示当前画布的待确认项，避免把别的画布的提案弹过来。
    const visibleApproval = activeApproval && activeApproval.canvasId === assistant.canvasId && activeApproval.sessionId === assistant.sessionId ? activeApproval : null;
    const expiredApproval = visibleApproval && (assistant.turnStatus[visibleApproval.turnId]?.undone ||
        assistant.turns.find(t => t.turnId === visibleApproval.turnId)?.proposalsInvalidated);
    const approvalItems = visibleApproval?.batch ?? (visibleApproval ? [visibleApproval.proposal] : []);
    const scriptApproval = visibleApproval?.kind === "script";
    const running = scriptApproval ? assistant.runningScriptProposalIds : props.runningProposalIds;
    const feedback = scriptApproval ? assistant.scriptProposalFeedback : props.proposalFeedback;
    const approvalRunning = approvalItems.some(p => running?.has(p.proposalId));
    const approvalSettled = approvalItems.every(p => assistant.handledProposals.has(p.proposalId) || feedback?.[p.proposalId]);
    const approvalBusy = approvalSubmitting || approvalRunning;

    const reviewProposal = useCallback((kind: "generation" | "script", proposal: AssistantGenerationProposal | AssistantScriptProposal, turnId: string, alwaysAllowSession?: boolean) => {
        assistant.openApproval({
            key: `${assistant.canvasId}:${assistant.sessionId || ""}:${turnId}:${kind}:${proposal.proposalId}`,
            kind,
            turnId,
            canvasId: assistant.canvasId,
            sessionId: assistant.sessionId || "",
            proposal,
            alwaysAllowSession,
        });
    }, [assistant]);

    const cancelApproval = useCallback(() => {
        if (!visibleApproval) return;
        // 只记 dismissed：不写 :skipped，卡片仍可再次打开审阅。
        for (const item of visibleApproval.batch ?? [visibleApproval.proposal]) assistant.markApprovalDismissed(item.proposalId);
        assistant.closeApproval();
        setApprovalSubmitting(false);
    }, [assistant, visibleApproval]);

    const adjustApproval = useCallback(() => {
        if (!visibleApproval) return;
        setDraft(current => appendAssistantDraft(current, ASSISTANT_ADJUST_PROMPT));
        setFocusSignal(value => value + 1);
        assistant.closeApproval();
        setApprovalSubmitting(false);
    }, [assistant, visibleApproval]);

    const confirmApproval = useCallback(() => {
        const current = visibleApproval;
        if (!current || approvalBusy || expiredApproval) return;
        setApprovalSubmitting(true);
        if (current.kind === "script") {
            void assistant.runScriptProposal(current.proposal as AssistantScriptProposal, current.turnId, Boolean(current.alwaysAllowSession));
            return;
        }
        for (const proposal of current.batch ?? [current.proposal as AssistantGenerationProposal]) {
            if (!assistant.handledProposals.has(proposal.proposalId)) onRunProposal(proposal, current.turnId);
        }
    }, [assistant, approvalBusy, expiredApproval, onRunProposal, visibleApproval]);

    const startPlan = useCallback(() => {
        followLatestRef.current = true;
        if (choice.check()) void assistant.send("开始执行计划", [], [], { planMode: false, selectedModel: choice.selected || undefined });
    }, [assistant, choice]);

    const adjustPlan = useCallback(() => {
        setDraft(current => appendAssistantDraft(current, "/plan 请调整计划："));
        setFocusSignal(value => value + 1);
    }, []);

    // 生成提交是异步的：任务开始后卡片会自己显示进度，这里等它落地再收起弹窗。
    useEffect(() => {
        if (!visibleApproval) { setApprovalSubmitting(false); return; }
        if (expiredApproval && !approvalRunning) {
            setApprovalSubmitting(false);
            assistant.closeApproval();
            return;
        }
        if (!approvalSubmitting) return;
        if (approvalRunning) return;
        if (approvalSettled) {
            setApprovalSubmitting(false);
            assistant.closeApproval();
        }
    }, [expiredApproval, approvalSettled, approvalRunning, approvalSubmitting, assistant, visibleApproval]);

    const send = useCallback(() => {
        if ((sequence.running && !assistant.streaming) || targetBlocked || invalidPlan || (designTeam && !designRun && teamQuery.isFetching)) return;
        const text = draft;
        const { planMode, message } = parsePlanCommand(text);
        if ((!message && !attachments.length) || readOnly || !draftLoaded || loadedDraftIdentity !== draftIdentity || uploads.length || attachments.some(item => attachmentRangeError(item)) || assistant.awaitingReceipt || assistant.sessionBusy || assistant.supplementBusy || questionPending || confirmPending || (assistant.streaming && !assistant.canSupplement)) return;
        // 只处理新任务。明确指定阶段、交付范围或手动推进时沿用原团队流程。
        if (preview && sequence.automatic && !target && !selectedPlan && !planMode && !attachments.length && !selectedSkills.length &&
            assistant.permissionMode !== "read-only" && designTeam?.toolMode === "edit" && designTeam.toolIds.includes("canvas.generation.propose") && openImage && !visibleApproval) {
            const request = quickImage(message, resources, attachedIds);
            if (request) {
                setInputError("");
                openImage({ ...request, submitted: () => setDraft(current => current === text ? "" : current) });
                return;
            }
        }
        if (choice.codex && (attachments.length || selectedSkills.length || referencedAssetIdsInPrompt(text).length || text.length > 8000 || attachedIds.length > 100)) {
            setInputError("Codex 对话支持 8000 字以内的文字和最多 100 个选区类型。请移除附件、素材引用和技能，或选择其他渠道的模型。");
            return;
        }
        if (choice.unavailable) { setInputError("所选模型不可用，请刷新目录或重新选择。"); return; }
        if (!assistant.streaming && !choice.check()) return;
        setInputError("");
        followLatestRef.current = true;
        setDraft("");
        setResultSelection(null);
        setAttachments([]); setSelectedSkills([]);
        // @ 引用到的素材库素材由界面按用户原文推导后交给后端校验归属：
        // 模型不能自己声明要读哪些素材。
        const assetReferences = [...new Set([...referencedAssetIdsInPrompt(text), ...attachments.flatMap(item => item.assetId ? [item.assetId] : [])])]
            .map((id) => ({ kind: "asset" as const, id }));
        // 计划模式只对这一条消息生效：命令前缀已剥掉，下一条消息回到普通模式。
        const designAction = target && designRun ? { kind: target.kind, ownerId: target.ownerId,
            value: target.stage, runId: designRun.runId, revision: target.revision } : preview && !planMode && !assistant.streaming ?
            { kind: "start" as const, runId: "", revision: 0, value: preview.version, outputs: selectedPlan?.outputs, mode: sequence.automatic ? "creative" as const : undefined } : undefined;
        setTarget(undefined);
        setTeamTab(undefined);
        const dispatch = designAction?.kind === "start" && sequence.automatic ? sequence.startBrief : assistant.send;
        void dispatch(target ? "@" + target.owner + " " + message : message, assistant.streaming ? [] : attachedIds,
            assetReferences, { attachments, skills: selectedSkills, planMode, designAction, ...(choice.selected ? { selectedModel: choice.selected } : {}) });
    }, [assistant, choice, sequence, openImage, visibleApproval, resources, target, targetBlocked, designRun, invalidPlan, preview, selectedPlan, designTeam, teamQuery.isFetching, attachedIds, attachments, confirmPending, draft, draftIdentity, draftLoaded, loadedDraftIdentity, questionPending, readOnly, selectedSkills, uploads.length]);

    const startResize = useCallback((event: React.PointerEvent<HTMLButtonElement>) => {
        event.preventDefault();
        const startX = event.clientX;
        const startWidth = sidebarRef.current?.getBoundingClientRect().width ?? assistant.width;
        const move = (moveEvent: PointerEvent) => assistant.setWidth(startWidth + (startX - moveEvent.clientX));
        const done = () => {
            window.removeEventListener("pointermove", move);
            window.removeEventListener("pointerup", done);
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", done);
    }, [assistant]);

    const sessionItems = assistant.sessions.length
        ? assistant.sessions.map((item) => {
              const displayTitle = item.title || "还没有内容的对话";
              const deleteTitle = item.title || "新对话";
              return {
                  key: item.sessionId,
                  label: (
                      <div className="flex items-center justify-between gap-2">
                          <span className="min-w-0 flex-1 truncate">{displayTitle}</span>
                          <button
                              type="button"
                              className="inline-flex size-6 shrink-0 items-center justify-center rounded text-[var(--muted-foreground)] transition hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                              aria-label={`删除会话 ${deleteTitle}`}
                              title="删除对话"
                              onClick={(event) => {
                                  event.preventDefault();
                                  event.stopPropagation();
                                  void assistant.deleteSession(item.sessionId);
                              }}
                          >
                              <Trash2 className="size-3.5" aria-hidden="true" />
                          </button>
                      </div>
                  ),
                  onClick: () => void assistant.activateSession(item.sessionId),
              };
          })
        : [{ key: "empty", label: "还没有别的对话", disabled: true }];

    const sidePanelEntries = usePluginSlot("canvas.sidePanel");
    const [activeSidePanelId, setActiveSidePanelId] = useState<string>("assistant");
    const activePluginPanel = sidePanelEntries.find((entry) => entry.payload.id === activeSidePanelId);
    const ActivePluginPanelComp = activePluginPanel?.payload.component;
    const navigate = useNavigate();

    const liveAgent = assistant.agents.find((agent) => agent.agentId === assistant.pendingAgentId) ?? null;
    const liveAgentName = liveAgent?.name || "导演";
    const liveAgentKind = liveAgent?.kind || "director";

    const content = (
        <AssistantReferences.Provider value={referenceContext}><div className="canvas-assistant-panel" data-canvas-no-zoom>
            <header className="canvas-assistant-header">
                <div className="canvas-assistant-heading">
                    {designTeam && <DesignMembers key={JSON.stringify([assistant.canvasId, assistant.sessionId, designTeam.agentId])}
                        team={designTeam} onTarget={selectMember} turns={teamTurns} agents={assistant.agents} run={teamQuery.data?.run}
                        onTurn={locateTurn} onManage={() => navigate("/assistants")} />}
                    <CanvasAssistantAgentPicker
                        separateAvatar={!!designTeam}
                        agents={assistant.agents}
                        selected={assistant.selectedAgent}
                        selectedId={assistant.agentId}
                        loading={assistant.agentsLoading}
                        error={assistant.agentsError}
                        disabled={assistant.streaming || assistant.awaitingReceipt || assistant.supplementBusy || assistant.sessionBusy}
                        streaming={assistant.streaming}
                        runningDelegations={assistant.delegations.filter((item) => item.status === "running").length}
                        onSelect={assistant.setAgentId}
                        onCreate={() => navigate("/assistants?new=1")}
                        onManage={() => navigate("/assistants")}
                        onReload={() => void assistant.reloadAgents()}
                    />
                </div>
                {designRun && !assistant.streaming && <MemberPicker run={designRun} select={selectMember} />}
                {series && !readOnly && !seriesTask && <Button type="text" size="small" title="系列创作" aria-label="系列创作" onClick={() => series.open()}>⋯</Button>}
                <Link to="/skills" className="canvas-assistant-meta" aria-label="打开技能市场和我的投稿">技能</Link>
                <Tooltip title="新对话">
                    <Button type="text" size="small" aria-label="新对话" disabled={assistant.streaming || assistant.sessionBusy} icon={<MessageSquarePlus className="size-4" />} onClick={() => void assistant.startNewSession()} />
                </Tooltip>
                <Dropdown trigger={["click"]} placement="bottomRight" menu={{ items: sessionItems, selectedKeys: assistant.sessionId ? [assistant.sessionId] : [] }}>
                    <Button type="text" size="small" aria-label="历史对话" disabled={assistant.streaming || assistant.sessionBusy} icon={<History className="size-4" />} />
                </Dropdown>
                <Tooltip title="关闭助手">
                    <Button type="text" size="small" aria-label="关闭助手" icon={<X className="size-4" />} onClick={() => assistant.setOpen(false)} />
                </Tooltip>
            </header>
            {preview && <DesignPlan automatic={sequence.automatic} onAutomatic={sequence.setAutomatic} plan={preview} scope={teamScope} selected={selectedPlan} onChange={setPlanSelection} />}
            {!preview && assistant.agentId.startsWith("od_team_") && (
                <DesignStages sequence={sequence} query={teamQuery} onTurn={locateTurn} actionHost={teamActions} selection={{ nodes: attachedIds, attachments, skills: selectedSkills }}
                    onLocate={onLocateNodes} key={JSON.stringify([assistant.canvasId, assistant.agentId, assistant.sessionId])} assistant={assistant}
                    disabled={composerDisabled || assistant.awaitingReceipt || questionPending || confirmPending || !!uploads.length || attachments.some((a) => !!attachmentRangeError(a))} />
            )}

            {sidePanelEntries.length > 0 ? (
                <div className="flex items-center gap-1 border-b border-[var(--border)] px-3 py-1.5 text-xs">
                    <button
                        type="button"
                        className={`rounded-md px-2 py-1 font-medium ${!activePluginPanel ? "bg-[var(--muted)] text-[var(--foreground)]" : "text-[var(--muted-foreground)]"}`}
                        onClick={() => setActiveSidePanelId("assistant")}
                    >
                        创作助手
                    </button>
                    {sidePanelEntries.map((entry) => (
                        <button
                            key={entry.entryId}
                            type="button"
                            className={`inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium ${activePluginPanel?.entryId === entry.entryId ? "bg-[var(--muted)] text-[var(--foreground)]" : "text-[var(--muted-foreground)]"}`}
                            onClick={() => setActiveSidePanelId(entry.payload.id)}
                        >
                            {entry.payload.icon}
                            <span>{entry.payload.title}</span>
                        </button>
                    ))}
                </div>
            ) : null}

            {ActivePluginPanelComp ? (
                <div className="min-h-0 flex-1 overflow-y-auto p-3">
                    <ActivePluginPanelComp canvasId={assistant.canvasId ?? undefined} selectedNodeIds={selectedNodeIds} />
                </div>
            ) : (
                <>
            {notice ? (
                <div className="canvas-assistant-notice" role="status">
                    <span>{notice.text}</span>
                    {notice.action === "model-settings" ? (
                        <Button size="small" onClick={onOpenModelSettings}>{notice.actionLabel}</Button>
                    ) : notice.action === "retry" ? (
                        <Button size="small" loading={assistant.statusBusy} onClick={() => void assistant.restartHost()}>{notice.actionLabel}</Button>
                    ) : null}
                </div>
            ) : null}

            {teamQuery.data?.run && !assistant.streaming && <DesignResults key={teamScope} run={teamQuery.data.run}
                assistant={assistant} view={view} select={next => setTeamTab({ scope: teamScope, view: next })}
                onTurn={locateTurn} onLocate={onLocateNodes} />}
            <div ref={logRef} style={view === "对话" ? undefined : { display: "none" }} className="canvas-assistant-log" onScroll={() => { const node = logRef.current; if (node) followLatestRef.current = node.scrollHeight - node.scrollTop - node.clientHeight < 48; }}>
                {assistant.historyError ? <div className="canvas-assistant-notice" role="status"><span>{assistant.historyError}</span><Button size="small" onClick={() => void assistant.reloadHistory()}>重新读取</Button></div> : !assistant.historyLoaded && !isAssistantProviderUnreadyReason(assistant.status?.reason) ? <p className="canvas-assistant-meta" role="status">正在读取对话…</p> : null}
                {assistant.historyLoaded && turnCount === 0 && !assistant.pendingUserText && !assistant.pendingAttachments.length ? (
                    <div className="canvas-assistant-empty">
                        <h3>想在这张画布上做什么？</h3>
                        {assistant.selectedAgent?.designInfo && !choice.codex && assistant.permissionMode === "canvas" &&
                            assistant.selectedAgent.toolMode === "edit" && (!designTeam || sequence.automatic) &&
                            <p className="canvas-assistant-meta">自动整理草稿，生成前一次确认。</p>}
                        {ASSISTANT_STARTER_PROMPTS.slice(0, 3).map(prompt => (
                            <button key={prompt} type="button" className="canvas-assistant-starter" onClick={() => { setDraft(prompt); setFocusSignal(value => value + 1); }}>
                                <span>{prompt}</span><ArrowUpRight size={14} aria-hidden="true" />
                            </button>
                        ))}
                    </div>
                ) : null}

                {assistant.turns.map((turn) => (
                    <CanvasAssistantTurnView
                        key={turn.turnId}
                        stageTimeout={!!timeoutTurn && turn.turnId === timeoutTurn && turn.errorReason === "turn_timeout"}
                        stageRecord={stageRecords.has(turn.turnId)}
                        automaticStep={turn.turnId !== designRun?.runId && designRun?.usage?.some(u => u.turnId === turn.turnId && u.sequence === "creative")}
                        turn={turn}
                        reviewing={visibleApproval?.kind === "generation" && visibleApproval.turnId === turn.turnId
                            ? approvalItems.map(p => p.proposalId) : undefined}
                        canvasId={assistant.canvasId}
                        sessionId={assistant.sessionId}
                        status={assistant.turnStatus[turn.turnId]}
                        handledProposals={assistant.handledProposals}
                        proposalFeedback={props.proposalFeedback}
                        runningProposalIds={props.runningProposalIds}
                        generationDisabled={assistant.streaming || assistant.sessionBusy || assistant.awaitingReceipt || !assistant.historyLoaded || Boolean(assistant.historyError)}
                        onLocate={onLocateNodes}
                        onUndo={(turnId) => void assistant.undoTurn(turnId)}
                        onRunProposal={onRunProposal}
                        onReviewProposal={reviewProposal}
                        onRunScriptProposal={(proposal, turnId, alwaysAllow) => void assistant.runScriptProposal(proposal, turnId, alwaysAllow)}
                        runningScriptProposalIds={assistant.runningScriptProposalIds}
                        scriptProposalFeedback={assistant.scriptProposalFeedback}
                        onDismissProposal={assistant.markProposalDismissed}
                        nodes={props.nodes}
                        mentionLabels={mentionLabels}
                        onCheckResults={!readOnly && inputReady && !assistant.streaming && !assistant.sessionBusy ? prepareResultCheck : undefined}
                        onContinue={!readOnly && inputReady && !assistant.streaming && !assistant.sessionBusy && turn.turnId === assistant.turns.at(-1)?.turnId ? () => setDraft(current => appendAssistantDraft(current, ASSISTANT_CONTINUE_PROMPT)) : undefined}
                        reasoningOpen={assistant.reasoningOpen[turn.turnId]}
                        onReasoningOpenChange={(open) => assistant.setReasoningOpen(turn.turnId, open)}
                    />
                ))}

                <CanvasAssistantPlan plan={assistant.plan} />
                <AssistantPublicationEntry canvasId={assistant.canvasId} turnCount={assistant.turns.length} running={assistant.streaming} />
                {props.continuation?.notice ? <div className="canvas-assistant-card" aria-label="自动继续状态">
                    <span role="status">{props.continuation.notice}</span>
                    <div className="canvas-assistant-card-actions">
                        {props.continuation.pending ? <Button size="small" onClick={() => void props.continuation?.stop()}>停止自动继续</Button> : null}
                        <Button size="small" onClick={props.continuation.refresh}>重新读取</Button>
                    </div>
                </div> : assistant.plan?.items.some(item => item.status !== "done") ? <p className="canvas-assistant-meta">确认过的素材会自动制作并继续原计划；需要新增素材时，会先向你确认。</p> : null}

                {assistant.pendingUserText || assistant.pendingAttachments.length ? (
                    <div className="canvas-assistant-turn">
                        {!sequence.advancing && <CanvasAssistantUserMessage text={assistant.pendingUserText || ""} selectedCount={assistant.pendingSelectedNodeIds.length} continuationId={assistant.pendingContinuationId} mentionLabels={mentionLabels} />}
                        <CanvasAssistantAttachments attachments={assistant.pendingAttachments} />
                        {assistant.awaitingReceipt ? <p className="canvas-assistant-meta" role="status">正在读取这次处理的最终结果，已有内容仍然保留。</p> : null}
                        {assistant.pendingSkills.map(skill => <span className="canvas-assistant-chip" key={skill.skillId}>{assistantSkillLabel(skill)}</span>)}
                        <AgentIdentity agentId={assistant.pendingAgentId || undefined} name={liveAgentName} kind={liveAgentKind} />
                        {/* 正在生成的思考与下面的正文分开显示，默认折叠。 */}
                        <AssistantReasoning segments={assistant.reasoning} open={assistant.reasoningOpen[ASSISTANT_LIVE_TURN_KEY] === true} onOpenChange={(open) => assistant.setReasoningOpen(ASSISTANT_LIVE_TURN_KEY, open)} />
                        {assistantVisibleReply(assistant.streamed || "") ? <CanvasAssistantReply text={assistant.streamed} /> : null}
                        <CanvasAssistantDelegations delegations={assistant.delegations} leaderName={liveAgentName} live />
                        {assistant.supplements.map((item, index) => <div key={index} className="canvas-assistant-supplement">
                            <CanvasAssistantUserMessage text={item.text} selectedCount={0} mentionLabels={mentionLabels} />
                            <CanvasAssistantAttachments attachments={item.attachments || []} />
                            <p className="canvas-assistant-meta" role="status">{item.status === "accepted" ? "助手已收到补充要求。" : item.status === "sending" ? "正在发送补充要求…" : "未能确认收到补充要求。请查看最新回复后再决定是否发送。"}</p>
                        </div>)}
                        {assistant.streaming ? (
                            <>
                                <AssistantActivity series={seriesTask} label={assistant.lifecycleNotice ||
                                    (assistant.streamed ? "正在撰写回复…" : assistant.reasoning.at(-1)?.status === "streaming" ? "正在思考…" : "助手正在处理…")} />
                                {slowStreamingHint ? <p className="canvas-assistant-meta" role="status">思考耗时较长，若开启了系统代理或 VPN 请检查网络连通性，也可点击下方停止后重试。</p> : null}
                            </>
                        ) : null}
                    </div>
                ) : null}

                {!assistant.pendingUserText && !assistant.pendingAttachments.length ? assistant.supplements.filter(item => item.status !== "accepted").map((item, index) => <div key={`unconfirmed:${index}`} className="canvas-assistant-supplement">
                    <CanvasAssistantUserMessage text={item.text} selectedCount={0} mentionLabels={mentionLabels} />
                    <p className="canvas-assistant-meta" role="status">{item.status === "sending" ? "正在确认补充要求是否收到…" : "未能确认收到补充要求。请查看最新回复后再决定是否发送。"}</p>
                </div>) : null}

                {assistant.error ? (
                    <div className="canvas-assistant-card">
                        <span>{assistant.error}</span>
                        <div className="canvas-assistant-card-actions">
                            {assistant.canRetry ? <Button size="small" onClick={assistant.retryLast}>重试</Button> : null}
                            {!assistant.canRetry && !assistant.historyError ? <Button size="small" onClick={() => void assistant.reloadHistory()}>重新读取</Button> : null}
                            <Button size="small" type="text" onClick={assistant.dismissError}>知道了</Button>
                        </div>
                    </div>
                ) : null}
            </div>

            {series && seriesTask && !readOnly && <div className="flex items-center justify-between gap-2 px-4 py-2 text-xs">
                <span className="canvas-assistant-meta">角色 · 场景 · 样片</span>
                <Button size="small" onClick={() => series.open()}>{series.label}</Button>
            </div>}
            {assistant.agentId.startsWith("od_team_") && <div className="canvas-team-host" ref={setTeamActions} />}

            {resume.panel}
            {/* AskUser 问询卡片：模型停泊等回答时就在这里，回答或取消后才会续跑。 */}
            <CanvasAssistantQuestionCard
                canvasId={assistant.canvasId}
                sessionId={assistant.sessionId}
                agentId={assistant.agentId}
                resume={resume.submit} submitting={resume.blocked}
                pending={assistant.pendingQuestion}
            />

            <CanvasAssistantComposer
                sessionPicker={single ? { value: choice.selected, change: value => { choice.change(value); setInputError(""); }, manage: onOpenModelSettings } : undefined}
                imageAction={single && openImage && !readOnly &&
                    <Button size="small" type="text" disabled={assistant.streaming || assistant.sessionBusy || !inputReady || questionPending || confirmPending}
                        onClick={() => openImage({ prompt: draft.trim() || assistant.turns.findLast(t => t.reply && !t.error)?.reply || "",
                            chat: choice.selected })}>生图</Button>}
                value={inputReady ? draft : ""}
                onChange={setDraft}
                onSend={send}
                onStop={() => void assistant.stop()}
                streaming={assistant.streaming}
                permissionMode={assistant.permissionMode}
                permissionCeiling={agentPermissionCeiling(assistant.selectedAgent?.toolMode)}
                teamAgent={assistant.selectedAgent?.kind === "team"}
                team={assistant.selectedAgent?.kind === "team"}
                fixedModel={assistant.selectedAgent?.designInfo ? assistant.selectedAgent.modelKey : undefined}
                permissionLocked={assistant.permissionLocked}
                onPermissionChange={choice.codex ? undefined : assistant.setPermissionMode}
                focusSignal={focusSignal}
                disabled={composerDisabled}
                disabledReason={composerReason}
                references={references}
                selectedCount={attachedIds.length}
                selectionAttached={attachedIds.length > 0}
                onDetachSelection={() => { setSelectionAttached(false); setResultSelection(null); }}
                modelBusy={assistant.modelBusy}
                canSupplement={!choice.codex && assistant.canSupplement}
                supplementBusy={assistant.supplementBusy}
                hasAttachments={inputReady && attachments.length > 0}
                inputBusy={(sequence.running && !assistant.streaming) || targetBlocked || invalidPlan || (!!designTeam && !designRun && teamQuery.isFetching) || !draftLoaded || loadedDraftIdentity !== draftIdentity || assistant.awaitingReceipt || questionPending || confirmPending || uploads.length > 0 || attachments.some(item => Boolean(attachmentRangeError(item)))}
                onFiles={addFiles}
                onOpenReferences={() => { setReferencePickerOpen(value => !value); setSkillsOpen(false); }}
                onOpenSkills={() => { setSkillsOpen(value => !value); setReferencePickerOpen(false); void loadSkills(); }}
                contextUsage={<CanvasAssistantContextUsage
                    canvasId={assistant.canvasId}
                    sessionId={assistant.sessionId}
                    agentId={assistant.agentId}
                    refreshKey={`${assistant.turns.length}:${assistant.streaming}`}
                    disabled={assistant.streaming || assistant.sessionBusy}
                />}
                inputContent={<>
                    <AssistantImageCard />
                    {choice.codex && <div className="canvas-assistant-meta">
                        Codex · 套餐对话仅读取文字与选区类型
                        {props.onCodexInsert && !readOnly && <CodexPreview key={JSON.stringify([assistant.canvasId, assistant.sessionId, assistant.agentId])}
                            canvasId={assistant.canvasId} agentId={assistant.agentId} name={liveAgentName} selectedIds={attachedIds}
                            label="单次参考图与预设" insert={props.onCodexInsert} disabled={assistant.streaming || assistant.sessionBusy} />}
                    </div>}
                    {target && <TargetChoice target={target} run={designRun} scope={teamScope} change={setTarget} />}
                    {target && parsePlanCommand(draft).planMode && <p role="alert">计划模式请先移除指定成员。</p>}
                    {visibleApproval && approvalSubmitting ? <p role="status" className="canvas-assistant-meta">{approvalRunning ? "已受理，正在执行…" : "正在提交…"}</p> : visibleApproval ? (
                        <CanvasAssistantApprovalDialog
                            key={visibleApproval.key}
                            approval={visibleApproval}
                            busy={approvalBusy}
                            disabledReason={readOnly ? "这个画布是只读的，不能确认生成。" :
                                assistant.streaming || assistant.sessionBusy || assistant.awaitingReceipt || !assistant.historyLoaded || assistant.historyError
                                    ? "正在核对当前对话，稍后再试。" : undefined}
                            onCancel={cancelApproval}
                            onAdjust={adjustApproval}
                            onConfirm={confirmApproval}
                        />
                    ) : null}
                    <CanvasAssistantConfirmDialog
                        canvasId={assistant.canvasId}
                        sessionId={assistant.sessionId}
                        agentId={assistant.agentId}
                        pending={assistant.pendingConfirm}
                        resume={resume.submit} submitting={resume.blocked}
                    />
                    {planPromptVisible && assistant.plan ? (
                        <CanvasAssistantPlanConfirm
                            plan={assistant.plan}
                            busy={assistant.awaitingReceipt}
                            onCancel={() => setDismissedPlanTurn(latestTurnId)}
                            onAdjust={adjustPlan}
                            onStart={startPlan}
                        />
                    ) : null}
                    {questionPending && !resume.panel ? <p className="canvas-assistant-meta" role="status">助手正在等你回答上面的问题，回答或取消后才能继续发消息。</p> : null}
                    <CanvasAssistantAttachments attachments={inputReady ? attachments : []} onChange={(index, value) => setAttachments(items => items.map((item, i) => i === index ? value : item))} onRemove={index => setAttachments(items => items.filter((_, i) => i !== index))} />
                    {(inputReady ? uploads : []).map(item => <div key={item.id} className="canvas-assistant-notice" role="status"><span>{item.file.name} · {item.busy ? "正在保存素材…" : item.error}</span>
                        {!item.busy ? <><Button size="small" onClick={() => void upload(item.id, item.file)}>重试上传</Button><Button size="small" onClick={() => setUploads(items => items.filter(value => value.id !== item.id))}>移除</Button></> : null}</div>)}
                    {inputError ? <p className="canvas-assistant-meta" role="status">{inputError}</p> : null}
                    {draftLoaded && loadedDraftIdentity !== draftIdentity ? <Button size="small" onClick={() => setDraftReadAttempt(value => value + 1)}>重新读取草稿</Button> : null}
                    {(inputReady ? selectedSkills : []).map(skill => <span className="canvas-assistant-chip" key={skill.skillId}>技能：{skill.skillName || skill.skillId} · {skill.version || skill.versionId}<button aria-label={`移除技能 ${skill.skillName || skill.skillId}`} onClick={() => setSelectedSkills(items => items.filter(item => item.skillId !== skill.skillId))}><X size={12} /></button></span>)}
                    {skillsOpen && inputReady ? <div className="canvas-assistant-picker" aria-label="已安装技能">{skillsLoading ? <span>正在读取技能…</span> : skillsError ? <><span role="status">{skillsError}</span><Button size="small" onClick={() => void loadSkills()}>重新读取</Button></> : availableSkills.length ? availableSkills.map(skill => <button key={skill.skillId} type="button" aria-pressed={selectedSkills.some(item => item.skillId === skill.skillId)} onClick={() => setSelectedSkills(items => items.some(item => item.skillId === skill.skillId) ? items.filter(item => item.skillId !== skill.skillId) : [...items, { skillId: skill.skillId, versionId: skill.versionId, contentHash: skill.contentHash, skillName: skill.skillName, version: skill.version }])}>{skill.skillName} · {skill.version}</button>) : <span>{agentSkillIds && agentSkillIds !== "*" ? "当前助手没有可用技能。" : "还没有已安装的技能。"}</span>}<Button size="small" disabled={readOnly} onClick={() => { setSkillInstallGeneration(inputGeneration.current); setSkillInstallOpen(true); }}>安装技能</Button></div> : null}
                    {referencePickerOpen && inputReady ? <div className="canvas-assistant-picker" aria-label="画布参考素材">{mediaReferences.length ? mediaReferences.map(reference => <button type="button" key={reference.id} onClick={() => { try { if (attachmentCount.current >= 8) throw new Error("一次最多添加 8 份参考素材"); const item = attachmentFromCanvasReference(reference); attachmentCount.current++; setAttachments(items => [...items, item]); setReferencePickerOpen(false); } catch (error) { setInputError(error instanceof Error ? error.message : "无法添加素材"); } }}>{reference.title || reference.label}</button>) : <span className="canvas-assistant-meta">当前画布暂无可用素材</span>}</div> : null}
                </>}
            />
            <SkillInstallModal open={skillInstallOpen} onClose={() => setSkillInstallOpen(false)} onInstalled={skill => {
                if (skillInstallGeneration !== inputGeneration.current) return;
                setSkillInstallOpen(false);
                if (!skill.versionId || !/^[a-f0-9]{64}$/i.test(skill.contentHash)) {
                    setInputError("技能已安装，但没有读到可用版本，请重新读取技能。");
                    void loadSkills();
                    return;
                }
                setSelectedSkills(items => [...items.filter(item => item.skillId !== skill.skillId), { skillId: skill.skillId, versionId: skill.versionId, contentHash: skill.contentHash, skillName: skill.skillName, version: skill.version }]);
                setSkillsOpen(true);
                void loadSkills();
            }} />
                </>
            )}
        </div></AssistantReferences.Provider>
    );

    if (!dockable) {
        return (
            <AppDrawer
                flush
                open={assistant.open}
                placement="right"
                title={null}
                closable={false}
                onClose={() => assistant.setOpen(false)}
                size="min(380px, 92vw)"
                aria-label="创作助手"
            >
                {content}
            </AppDrawer>
        );
    }

    return (
        <aside ref={sidebarRef} className="canvas-assistant-sidebar" aria-label="创作助手" style={{ width: assistant.width, flexBasis: assistant.width }}>
            <button
                type="button"
                className="canvas-assistant-resize"
                aria-label="调整 Agent 宽度"
                onPointerDown={startResize}
                onKeyDown={(event) => {
                    if (event.key === "ArrowLeft") assistant.setWidth(Math.min(ASSISTANT_MAX_WIDTH, assistant.width + 16));
                    if (event.key === "ArrowRight") assistant.setWidth(Math.max(ASSISTANT_MIN_WIDTH, assistant.width - 16));
                }}
            />
            {content}
        </aside>
    );
}
