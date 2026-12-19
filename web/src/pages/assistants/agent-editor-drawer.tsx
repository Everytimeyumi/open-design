import { useQuery } from "@tanstack/react-query";
import { App, Button, Checkbox, Input, Radio, Select, Switch } from "antd";
import { Crown, Eye, Lock, Pencil, Users } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";

import { AgentAvatar, AgentBadge } from "@/components/assistant/agent-identity";
import { AppDrawer } from "@/components/ui/product/app-drawer";
import { assistantModelOptions } from "@/lib/assistant-model";
import { cn } from "@/lib/utils";
import {
    agentPermissionCeiling,
    createAssistantAgent,
    deleteAssistantAgent,
    updateAssistantAgent,
    type AssistantAgent,
    type AssistantAgentDraft,
    type AssistantAgentOptions,
    type AssistantToolMode,
    type AssistantToolOption,
} from "@/services/api/assistant-agents";
import { ApiError } from "@/services/api/request";
import { listAddedSkills } from "@/services/api/skills";
import { modelDisplayName, useConfigStore } from "@/stores/use-config-store";

import { AssistantAgentMemberPicker } from "./agent-member-picker";

export type AgentEditorSeed = {
    mode: "create" | "edit";
    agent: AssistantAgent | null;
    draft?: Partial<AssistantAgentDraft>;
    /** 从「组建团队」进入时只影响标题与头像，保存后按是否含成员自动归类。 */
    team?: boolean;
};

type Props = {
    open: boolean;
    seed: AgentEditorSeed;
    agents: AssistantAgent[];
    options: AssistantAgentOptions | null;
    optionsLoading: boolean;
    optionsError: boolean;
    onReloadOptions: () => void;
    onClose: () => void;
    onSaved: (agent: AssistantAgent) => void;
    onDeleted: (agentId: string) => void;
};

type FormState = {
    name: string;
    description: string;
    persona: string;
    toolMode: AssistantToolMode;
    toolIds: string[];
    allSkills: boolean;
    skillIds: string[];
    modelKey: string;
    teamMemberIds: string[];
    enabled: boolean;
};

const NAME_MAX = 40;
const DESCRIPTION_MAX = 200;
const PERSONA_MAX = 2000;
const MAX_TEAM_MEMBERS = 8;

const MODE_OPTIONS: { mode: AssistantToolMode; icon: typeof Eye; title: string; description: string }[] = [
    { mode: "read", icon: Eye, title: "只读", description: "查看画布和素材，不修改。" },
    { mode: "edit", icon: Pencil, title: "可编辑画布", description: "可修改当前画布；不能生成图片或视频。" },
    { mode: "director", icon: Crown, title: "导演", description: "可修改画布，并提出图片/视频生成，需你确认后执行。" },
];

const TOOL_GROUP_LABEL: Record<string, string> = {
    canvas: "画布",
    node: "节点",
    project: "项目",
    asset: "素材",
    storyboard: "分镜",
    script: "剧本",
    skill: "技能",
    image: "图片",
    video: "视频",
    audio: "音频",
    frame: "帧",
    character: "角色",
};

function formFrom(seed: AgentEditorSeed): FormState {
    const agent = seed.agent;
    const draft = seed.draft || {};
    const skillIds = draft.skillIds ?? agent?.skillIds ?? "*";
    return {
        name: draft.name ?? agent?.name ?? "",
        description: draft.description ?? agent?.description ?? "",
        persona: draft.persona ?? agent?.persona ?? "",
        toolMode: draft.toolMode ?? agent?.toolMode ?? "edit",
        toolIds: draft.toolIds ?? agent?.toolIds ?? [],
        allSkills: skillIds === "*",
        skillIds: skillIds === "*" ? [] : [...skillIds],
        modelKey: draft.modelKey ?? agent?.modelKey ?? "",
        teamMemberIds: draft.teamMemberIds ?? agent?.teamMemberIds ?? [],
        enabled: draft.enabled ?? agent?.enabled ?? true,
    };
}

function errorText(error: unknown) {
    if (!(error instanceof ApiError)) return error instanceof Error ? error.message : "保存失败，请稍后重试。";
    switch (error.reason) {
        case "name_taken":
            return "这个名称已经被别的助手使用了。";
        case "invalid_tool":
            return "有操作超出了当前能力范围，请移除后再试。";
        case "invalid_skill":
            return "有技能已不可用，请重新选择。";
        case "invalid_team_member":
            return error.message || "团队成员不符合要求，请检查后重试。";
        case "invalid_model":
            return "选择的模型当前不可用，请先在模型配置里启用。";
        default:
            return error.message || "保存失败，请稍后重试。";
    }
}

export function AgentEditorDrawer({ open, seed, agents, options, optionsLoading, optionsError, onReloadOptions, onClose, onSaved, onDeleted }: Props) {
    const { message, modal } = App.useApp();
    const config = useConfigStore((state) => state.config);
    const [form, setForm] = useState<FormState>(() => formFrom(seed));
    const [baseline] = useState(() => JSON.stringify(formFrom(seed)));
    const [formError, setFormError] = useState("");
    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const agent = seed.agent;
    const editing = Boolean(agent);
    const teamIntent = !agent && Boolean(seed.team);
    const isDirector = agent?.kind === "director";
    const isPreset = agent?.kind === "preset";
    const canEditTeam = !agent?.builtin;
    const dirty = JSON.stringify(form) !== baseline;
    const maxMembers = options?.maxTeamMembers ?? MAX_TEAM_MEMBERS;

    const skillsQuery = useQuery({ queryKey: ["added-skills"], queryFn: listAddedSkills, retry: false });
    const installedSkills = skillsQuery.data?.skills || [];
    const skillById = useMemo(() => new Map(installedSkills.map((skill) => [skill.skillId, skill])), [installedSkills]);

    const modelOptions = useMemo(
        () => [
            { value: "", label: "跟随默认" },
            ...assistantModelOptions(config).map((value) => ({ value, label: modelDisplayName(config, value) })),
        ],
        [config],
    );

    const toolGroups = useMemo(() => {
        const ceiling = agentPermissionCeiling(form.toolMode);
        const tools = (options?.tools || []).filter((tool) => tool.modes.includes(ceiling));
        const groups = new Map<string, AssistantToolOption[]>();
        for (const tool of tools) {
            const bucket = groups.get(tool.group) || [];
            bucket.push(tool);
            groups.set(tool.group, bucket);
        }
        return [...groups.entries()];
    }, [form.toolMode, options?.tools]);

    const changeMode = (mode: AssistantToolMode) => {
        if (isDirector || mode === "director") return;
        if (options) {
            const ceiling = agentPermissionCeiling(mode);
            const allowed = new Set(options.tools.filter((tool) => tool.modes.includes(ceiling)).map((tool) => tool.id));
            const kept = form.toolIds.filter((id) => allowed.has(id));
            if (kept.length !== form.toolIds.length) message.info("已移除新能力范围不支持的操作");
            setForm((current) => ({ ...current, toolMode: mode, toolIds: kept }));
            return;
        }
        setForm((current) => ({ ...current, toolMode: mode }));
    };

    const requestClose = () => {
        if (saving || deleting) return;
        if (!dirty) {
            onClose();
            return;
        }
        modal.confirm({
            title: "放弃未保存的修改？",
            content: "关闭后这次修改不会保留。",
            okText: "放弃",
            cancelText: "继续编辑",
            okButtonProps: { danger: true },
            onOk: onClose,
        });
    };

    const save = async () => {
        const name = form.name.trim();
        if (!name) {
            setFormError("请填写助手名称。");
            return;
        }
        if (name.length > NAME_MAX) {
            setFormError(`名称最多 ${NAME_MAX} 个字符。`);
            return;
        }
        const duplicated = agents.some((item) => item.agentId !== agent?.agentId && item.name.trim().toLowerCase() === name.toLowerCase());
        if (duplicated) {
            setFormError("这个名称已经被别的助手使用了。");
            return;
        }
        if (form.teamMemberIds.length > maxMembers) {
            setFormError(`团队最多 ${maxMembers} 位成员。`);
            return;
        }
        setSaving(true);
        setFormError("");
        const payload: AssistantAgentDraft = {
            name,
            description: form.description.trim(),
            persona: form.persona,
            toolMode: form.toolMode,
            toolIds: form.toolMode === "director" ? [] : form.toolIds,
            skillIds: form.allSkills ? "*" : form.skillIds,
            modelKey: form.modelKey,
            teamMemberIds: canEditTeam ? form.teamMemberIds : (agent?.teamMemberIds ?? []),
            enabled: isDirector ? true : form.enabled,
        };
        try {
            const saved = agent ? await updateAssistantAgent(agent.agentId, payload) : await createAssistantAgent(payload);
            message.success("助手已保存");
            onSaved(saved);
        } catch (error) {
            setFormError(errorText(error));
        } finally {
            setSaving(false);
        }
    };

    const confirmDelete = () => {
        if (!agent || agent.builtin) return;
        const usage = agents.filter((item) => item.teamMemberIds.includes(agent.agentId));
        modal.confirm({
            title: `删除「${agent.name}」？`,
            content: usage.length ? `正在被 ${usage.length} 个团队使用，先从团队中移除后再删除。` : "删除后不能恢复；已发生的对话记录仍然保留。",
            okText: "删除",
            cancelText: "取消",
            okButtonProps: { danger: true, disabled: usage.length > 0 },
            onOk: async () => {
                setDeleting(true);
                try {
                    await deleteAssistantAgent(agent.agentId);
                    message.success("助手已删除");
                    onDeleted(agent.agentId);
                } catch (error) {
                    setFormError(errorText(error));
                } finally {
                    setDeleting(false);
                }
            },
        });
    };

    const toggleSkill = (skillId: string) => {
        setForm((current) => ({
            ...current,
            skillIds: current.skillIds.includes(skillId) ? current.skillIds.filter((id) => id !== skillId) : [...current.skillIds, skillId],
        }));
    };

    const title = (
        <div className="assistant-editor-title">
            {agent ? <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={36} /> : <AgentAvatar agentId="new" name={form.name || (teamIntent ? "团队" : "新")} size={36} />}
            <div className="assistant-editor-title-text">
                <span>{editing ? "编辑助手" : teamIntent ? "新建团队" : "新建助手"}</span>
                <span className="assistant-editor-title-meta">
                    {form.name || "未命名"}
                    <AgentBadge kind={agent?.kind || (teamIntent ? "team" : "custom")} builtin={agent?.builtin} toolMode={form.toolMode} memberCount={form.teamMemberIds.length} />
                </span>
            </div>
        </div>
    );

    return (
        <AppDrawer
            open={open}
            onClose={requestClose}
            title={title}
            closable={!saving && !deleting}
            maskClosable={!saving && !deleting}
            width={560}
            className="assistant-editor-drawer"
            footer={(
                <div className="assistant-editor-footer">
                    {agent && !agent.builtin ? (
                        <Button danger loading={deleting} onClick={confirmDelete}>删除</Button>
                    ) : (
                        <span className="assistant-editor-footer-note">{isDirector ? "内置导演固定为单助手，不能组建团队" : isPreset ? "预置助手不能删除，可以复制成自己的助手" : ""}</span>
                    )}
                    <span className="assistant-editor-footer-spacer" />
                    <Button onClick={requestClose} disabled={saving || deleting}>取消</Button>
                    <Button type="primary" loading={saving} onClick={() => void save()}>保存</Button>
                </div>
            )}
        >
            <div className="assistant-editor-body">
                {formError ? <div className="assistant-editor-error" role="alert">{formError}</div> : null}

                <section className="assistant-editor-section">
                    <h3>基本信息</h3>
                    <label className="assistant-editor-label">
                        <span>名称<span className="assistant-editor-count">{form.name.length}/{NAME_MAX}</span></span>
                        <Input value={form.name} maxLength={NAME_MAX} onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))} placeholder="例如：分镜策划" />
                    </label>
                    <label className="assistant-editor-label">
                        <span>描述<span className="assistant-editor-count">{form.description.length}/{DESCRIPTION_MAX}</span></span>
                        <Input.TextArea value={form.description} maxLength={DESCRIPTION_MAX} autoSize={{ minRows: 2, maxRows: 3 }} onChange={(event) => setForm((current) => ({ ...current, description: event.target.value }))} placeholder="一句话说明它擅长什么。" />
                    </label>
                </section>

                <section className="assistant-editor-section">
                    <h3>身份与风格</h3>
                    <label className="assistant-editor-label">
                        <span>人设<span className="assistant-editor-count">{form.persona.length}/{PERSONA_MAX}</span></span>
                        <Input.TextArea value={form.persona} maxLength={PERSONA_MAX} autoSize={{ minRows: 5, maxRows: 10 }} onChange={(event) => setForm((current) => ({ ...current, persona: event.target.value }))} placeholder="用自然语言描述职责、语气和工作方式。例如：你是分镜策划，负责把故事拆成节奏清楚的镜头，并标出每镜的动作和台词。" />
                        <span className="assistant-editor-hint">只影响这位助手的职责与语气，不改变画布数据。</span>
                    </label>
                </section>

                <section className="assistant-editor-section">
                    <h3>能力范围</h3>
                    <div className="assistant-mode-grid">
                        {MODE_OPTIONS.map((option) => {
                            const lockedDirector = option.mode === "director" && !isDirector;
                            const active = form.toolMode === option.mode;
                            const Icon = option.icon;
                            return (
                                <button
                                    key={option.mode}
                                    type="button"
                                    className={cn("assistant-mode-card", active && "is-active")}
                                    aria-pressed={active}
                                    disabled={isDirector || lockedDirector}
                                    title={lockedDirector ? "只有内置导演拥有生成能力" : undefined}
                                    onClick={() => changeMode(option.mode)}
                                >
                                    <Icon className="size-4" aria-hidden="true" />
                                    <span className="assistant-mode-card-title">{option.title}{lockedDirector ? <Lock className="size-3" aria-hidden="true" /> : null}</span>
                                    <span className="assistant-mode-card-description">{option.description}</span>
                                </button>
                            );
                        })}
                    </div>
                    {isDirector ? <p className="assistant-editor-hint">导演的权限、工具边界与启用状态固定；名称、描述、人设、模型和技能仍可修改。</p> : null}
                    {isPreset ? <p className="assistant-editor-hint">预置助手不能获得导演权限，也不能编成团队；可以复制成自己的助手后继续调整。</p> : null}

                    <details className="assistant-editor-advanced">
                        <summary>高级：限定可用操作</summary>
                        {optionsLoading ? (
                            <p className="assistant-editor-hint">正在读取可用操作…</p>
                        ) : optionsError ? (
                            <div className="assistant-editor-inline-error"><span>没有读到可用操作</span><Button size="small" onClick={onReloadOptions}>重试</Button></div>
                        ) : (
                            <div className="assistant-editor-tools">
                                {toolGroups.length ? toolGroups.map(([group, tools]) => (
                                    <div key={group} className="assistant-editor-tool-group">
                                        <span className="assistant-editor-tool-group-title">{TOOL_GROUP_LABEL[group] || group}</span>
                                        {tools.map((tool) => (
                                            <Checkbox
                                                key={tool.id}
                                                checked={form.toolIds.includes(tool.id)}
                                                disabled={isDirector}
                                                onChange={(event) => setForm((current) => ({
                                                    ...current,
                                                    toolIds: event.target.checked ? [...current.toolIds, tool.id] : current.toolIds.filter((id) => id !== tool.id),
                                                }))}
                                            >
                                                <span title={tool.summary}>{tool.id}</span>
                                            </Checkbox>
                                        ))}
                                    </div>
                                )) : <p className="assistant-editor-hint">这个能力范围没有可限定的操作。</p>}
                                <p className="assistant-editor-hint">生成操作只属于导演。不选表示按能力范围默认。</p>
                            </div>
                        )}
                    </details>
                </section>

                <section className="assistant-editor-section">
                    <h3>模型与技能</h3>
                    <label className="assistant-editor-label">
                        <span>模型</span>
                        <Select value={form.modelKey} options={modelOptions} onChange={(value) => setForm((current) => ({ ...current, modelKey: value }))} />
                        <span className="assistant-editor-hint">用于对话、读图和规划。</span>
                    </label>
                    <div className="assistant-editor-skill-mode">
                        <Radio.Group value={form.allSkills ? "all" : "some"} onChange={(event) => setForm((current) => ({ ...current, allSkills: event.target.value === "all" }))}>
                            <Radio value="all">全部技能</Radio>
                            <Radio value="some">指定技能</Radio>
                        </Radio.Group>
                    </div>
                    {!form.allSkills ? (
                        <div className="assistant-editor-skills">
                            {skillsQuery.isPending ? <p className="assistant-editor-hint">正在读取技能…</p> : skillsQuery.error ? (
                                <div className="assistant-editor-inline-error"><span>没有读到技能</span><Button size="small" onClick={() => void skillsQuery.refetch()}>重试</Button></div>
                            ) : installedSkills.length ? installedSkills.map((skill) => (
                                <Checkbox key={skill.skillId} checked={form.skillIds.includes(skill.skillId)} onChange={() => toggleSkill(skill.skillId)}>
                                    {skill.skillName} · {skill.version}
                                </Checkbox>
                            )) : <p className="assistant-editor-hint">还没有已安装的技能。<Link to="/skills">去技能页安装</Link></p>}
                            {form.skillIds.filter((id) => !skillById.has(id)).map((id) => (
                                <Checkbox key={id} checked onChange={() => toggleSkill(id)}>{id}（已不可用）</Checkbox>
                            ))}
                        </div>
                    ) : null}
                </section>

                <section className="assistant-editor-section">
                    <h3>团队成员</h3>
                    {canEditTeam ? (
                        <>
                            <div className="assistant-editor-team-head">
                                <span>{form.teamMemberIds.length}/{maxMembers}</span>
                                <AssistantAgentMemberPicker
                                    agents={agents}
                                    selectedIds={form.teamMemberIds}
                                    max={maxMembers}
                                    selfId={agent?.agentId ?? null}
                                    onChange={(ids) => setForm((current) => ({ ...current, teamMemberIds: ids }))}
                                />
                            </div>
                            <div className="assistant-editor-team-note">
                                <Users className="size-3.5" aria-hidden="true" />
                                <span>成员只读，不能继续委派；团队回合不生成图片或视频。成员会重新开始，负责人保留上下文。</span>
                            </div>
                        </>
                    ) : <p className="assistant-editor-hint">{isDirector ? "内置导演固定为单助手，不能组建团队" : "预置助手不能编成团队；复制成自定义助手后可以组建。"}</p>}
                </section>

                {editing && !isDirector ? (
                    <section className="assistant-editor-section assistant-editor-section-inline">
                        <div>
                            <h3>启用</h3>
                            <p className="assistant-editor-hint">停用后不出现在画布助手的可选列表里，历史对话仍然保留。</p>
                        </div>
                        <Switch checked={form.enabled} onChange={(enabled) => setForm((current) => ({ ...current, enabled }))} />
                    </section>
                ) : null}
            </div>
        </AppDrawer>
    );
}
