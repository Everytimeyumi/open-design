import { Button, Select, Tooltip } from "antd";
import { ArrowUp, Square, X, Paperclip, Sparkles, ListTodo } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { CanvasResourceMentionTextarea, type MemberMention } from "@/components/canvas/canvas-resource-mention-textarea";
import type { CanvasResourceReference } from "@/lib/canvas/canvas-resource-references";
import type { AssistantPermissionMode } from "@/services/api/agent-assistant";
import { PERMISSION_RANK, type AssistantPermissionCeiling } from "@/services/api/assistant-agents";
import { CanvasAssistantModelPicker, type SessionPicker } from "./canvas-assistant-model-picker";
import { parsePlanCommand } from "./canvas-assistant-plan-command";

const LINE_HEIGHT = 21;
const MIN_LINES = 3;
const MAX_LINES = 8;

const PERMISSION_OPTIONS: { value: AssistantPermissionMode; label: string; title: string }[] = [
    { value: "read-only", label: "只读", title: "查看和分析，不修改内容" },
    { value: "canvas", label: "当前画布", title: "查看素材并修改当前画布" },
    { value: "full-access", label: "完全访问", title: "查看素材，可修改所有画布" },
];

type Props = {
    value: string;
    onChange: (value: string) => void;
    onSend: () => void;
    onStop: () => void;
    streaming: boolean;
    disabled: boolean;
    disabledReason?: string;
    references: CanvasResourceReference[];
    selectedCount: number;
    selectionAttached: boolean;
    onDetachSelection: () => void;
    modelBusy?: boolean;
    canSupplement?: boolean;
    supplementBusy?: boolean;
    hasAttachments?: boolean;
    inputBusy?: boolean;
    onFiles?: (files: File[]) => void;
    onOpenSkills?: () => void;
    onOpenReferences?: () => void;
    memberMentions?: MemberMention[];
    memberPicker?: React.ReactNode;
    inputContent?: React.ReactNode;
    /** 输入框底部模型旁的上下文用量入口。 */
    contextUsage?: React.ReactNode;
    permissionMode?: AssistantPermissionMode;
    /** 当前助手能拿到的最高权限；超出上限的选项不出现。 */
    permissionCeiling?: AssistantPermissionCeiling;
    permissionLocked?: boolean;
    teamAgent?: boolean;
    fixedModel?: string;
    sessionPicker?: SessionPicker;
    imageAction?: React.ReactNode;
    onPermissionChange?: (mode: AssistantPermissionMode) => void;
    /** 递增一次就把焦点放回输入框（审批弹窗里「调整要求」后用）。 */
    focusSignal?: number;
};

export function CanvasAssistantComposer({
    value,
    onChange,
    onSend,
    onStop,
    streaming,
    disabled,
    disabledReason,
    references,
    selectedCount,
    selectionAttached,
    onDetachSelection,
    modelBusy,
    canSupplement,
    supplementBusy,
    hasAttachments,
    inputBusy,
    onFiles,
    onOpenSkills,
    onOpenReferences,
    memberPicker, memberMentions,
    inputContent,
    contextUsage,
    permissionMode = "canvas",
    permissionCeiling = "full-access",
    permissionLocked,
    teamAgent,
    fixedModel, sessionPicker, imageAction,
    onPermissionChange,
    focusSignal,
}: Props) {
    const [contentHeight, setContentHeight] = useState(LINE_HEIGHT);
    const fileInput = useRef<HTMLInputElement>(null);
    const textareaRef = useRef<HTMLTextAreaElement | null>(null);
    useEffect(() => {
        if (!focusSignal) return;
        textareaRef.current?.focus();
    }, [focusSignal]);
    const height = Math.min(MAX_LINES * LINE_HEIGHT, Math.max(MIN_LINES * LINE_HEIGHT, contentHeight));
    const permissionOptions = PERMISSION_OPTIONS.filter((option) => PERMISSION_RANK[option.value] <= PERMISSION_RANK[permissionCeiling]);
    const planCommand = parsePlanCommand(value);
    const planArmed = planCommand.planMode;
    // 只写了命令、还没写内容：不能发空消息，提示补上要规划的事。
    const planOnly = planArmed && !planCommand.message && !hasAttachments;
    const canSend = !disabled && !planOnly && (!streaming || canSupplement) && !supplementBusy && !inputBusy && (Boolean(value.trim()) || Boolean(hasAttachments));
    const permissionValue = PERMISSION_RANK[permissionMode] > PERMISSION_RANK[permissionCeiling] ? permissionCeiling : permissionMode;
    const permissionHint = permissionLocked
        ? "本轮权限已固定，结束后可更改"
        : teamAgent
          ? "团队成员按分工协作，结果由负责人汇总"
          : permissionCeiling === "read-only"
            ? "这位助手只读，不会改动画布"
            : permissionCeiling === "canvas"
              ? "该助手的权限上限更低，可在助手管理里调整"
              : "选择助手可访问和修改的范围";

    return (
        <footer className="canvas-assistant-composer" onDragOver={event => { if (onFiles && !disabled && event.dataTransfer.types.includes("Files")) { event.preventDefault(); event.stopPropagation(); } }}
            onDrop={event => { if (onFiles && !disabled && event.dataTransfer.files.length) { event.preventDefault(); event.stopPropagation(); onFiles([...event.dataTransfer.files]); } }}
            onPasteCapture={event => { const files = [...event.clipboardData.files]; if (onFiles && !disabled && files.length) { event.preventDefault(); event.stopPropagation(); onFiles(files); const text = event.clipboardData.getData("text/plain"); if (text) onChange(value + text); } }}>
            <input ref={fileInput} type="file" accept="image/*,video/*,audio/*" multiple hidden aria-label="添加参考素材文件" onChange={event => { onFiles?.([...event.target.files || []]); event.target.value = ""; }} />
            {!streaming && selectionAttached && selectedCount > 0 ? <div className="canvas-assistant-chips">
                    <span className="canvas-assistant-chip">
                        已选 {selectedCount} 个节点
                        <button type="button" aria-label="这条消息不带已选节点" onClick={onDetachSelection}>
                            <X className="size-3" />
                        </button>
                    </span>
            </div> : null}

            {inputContent}

            <div className="canvas-assistant-input" style={{ height: height + 14 }}>
                <CanvasResourceMentionTextarea
                    memberMentions={memberMentions}
                    ref={textareaRef}
                    value={value}
                    references={references}
                    onChange={onChange}
                    onSubmit={() => { if (canSend) onSend(); }}
                    includeAssetLibrary
                    containerClassName="h-full min-h-0"
                    className="thin-scrollbar h-full w-full resize-none overflow-y-auto border-none bg-transparent px-3 py-1.5 text-[var(--fs-caption)] leading-[21px] !shadow-none !outline-none !ring-0 focus:!shadow-none focus:!outline-none focus:!ring-0 placeholder:text-[var(--muted-foreground)]"
                    onContentSizeChange={setContentHeight}
                    disabled={disabled}
                    placeholder={streaming ? "补充这次创作的要求" : planArmed ? "描述要规划的任务，或用 @ 引用素材" : "描述你的想法，或用 @ 引用素材"}
                    aria-label="给助手的消息"
                />
            </div>

            {disabled && disabledReason ? <span className="canvas-assistant-meta">{disabledReason}</span> : null}
            {planOnly ? (
                <div className="canvas-assistant-plan-hint" role="note">
                    <ListTodo className="size-3.5" aria-hidden="true" />
                    <span>在 /plan 后面写上要规划的内容。</span>
                </div>
            ) : null}

            <div className="canvas-assistant-composer-tools">
                {onFiles ? <Tooltip title="添加参考素材"><Button type="text" size="small" aria-label="添加参考素材" disabled={disabled || inputBusy} icon={<Paperclip size={15} />} onClick={() => fileInput.current?.click()} /></Tooltip> : null}
                {onOpenSkills ? <Tooltip title="选择技能"><Button type="text" size="small" aria-label="选择技能" disabled={disabled} icon={<Sparkles size={15} />} onClick={onOpenSkills} /></Tooltip> : null}
                {imageAction}
                {memberPicker}
                {onOpenReferences ? <Button type="text" size="small" disabled={disabled} onClick={onOpenReferences}>画布素材</Button> : null}
            </div>
            <div className="canvas-assistant-composer-footer">
                <div className="canvas-assistant-composer-settings">
                {contextUsage}
                <CanvasAssistantModelPicker session={sessionPicker} fixed={fixedModel} busy={disabled || streaming || Boolean(modelBusy)} />
                {planArmed ? <Tooltip title="这条消息只做调研和计划，不会改动画布"><span className="canvas-assistant-plan-model"><ListTodo className="size-3" aria-hidden="true" />计划模型</span></Tooltip> : null}
                {onPermissionChange ? <Tooltip title={permissionHint}>
                    <Select className="canvas-assistant-permission" size="small" variant="borderless" aria-label="助手权限" value={permissionValue} disabled={disabled || permissionLocked || permissionOptions.length <= 1}
                        placement="topRight" popupMatchSelectWidth={false} onChange={onPermissionChange} options={permissionOptions} />
                </Tooltip> : null}
                </div>
                <div className="canvas-assistant-composer-actions">
                {streaming ? (
                    <>
                        <Button size="small" disabled={!canSend} loading={supplementBusy} onClick={onSend}>补充</Button>
                        <Button size="small" icon={<Square className="size-3" />} onClick={onStop}>停止</Button>
                    </>
                ) : (
                    <Tooltip title="Enter 发送 · Shift + Enter 换行" placement="topRight">
                        <Button className="canvas-assistant-send" shape="circle" type="primary" aria-label="发送" disabled={!canSend} icon={<ArrowUp className="size-4" />} onClick={onSend} />
                    </Tooltip>
                )}
                </div>
            </div>
        </footer>
    );
}
