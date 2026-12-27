import { useQuery, useQueryClient } from "@tanstack/react-query";
import { App, Button, Input } from "antd";
import { AlertCircle, Plus, Search, Users } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { PageHeader, WorkspacePage } from "@/components/layout/workspace-page";
import { EmptyState } from "@/components/ui/product/empty-state";
import { cn } from "@/lib/utils";
import {
    deleteAssistantAgent,
    listAssistantAgentOptions,
    listAssistantAgents,
    teamRoster,
    updateAssistantAgent,
    type AssistantAgent,
    type AssistantAgentDraft,
} from "@/services/api/assistant-agents";

import { AssistantAgentCard } from "./agent-card";
import { DesignTemplates } from "./design-templates";
import { AgentEditorDrawer, type AgentEditorSeed } from "./agent-editor-drawer";
import "./assistants.css";

const AGENTS_QUERY_KEY = ["assistant-agents"] as const;
const OPTIONS_QUERY_KEY = ["assistant-agent-options"] as const;

type TabKey = "all" | "presets" | "mine" | "teams";

const TABS: { key: TabKey; label: string }[] = [
    { key: "all", label: "全部" },
    { key: "presets", label: "预置助手" },
    { key: "mine", label: "我的助手" },
    { key: "teams", label: "团队" },
];

type EditorState = { key: string; seed: AgentEditorSeed };

export default function AssistantsPage() {
    const { message, modal } = App.useApp();
    const queryClient = useQueryClient();
    const [searchParams, setSearchParams] = useSearchParams();
    const [tab, setTab] = useState<TabKey>("all");
    const [query, setQuery] = useState("");
    const [editor, setEditor] = useState<EditorState | null>(null);
    const handledLink = useRef("");

    const agentsQuery = useQuery({ queryKey: AGENTS_QUERY_KEY, queryFn: listAssistantAgents, retry: false });
    const optionsQuery = useQuery({ queryKey: OPTIONS_QUERY_KEY, queryFn: listAssistantAgentOptions, retry: false, staleTime: 60_000 });

    const agents = useMemo(() => agentsQuery.data ?? [], [agentsQuery.data]);
    const usageOf = useMemo(() => {
        const counts = new Map<string, number>();
        for (const agent of agents) {
            for (const memberId of teamRoster(agent)) counts.set(memberId, (counts.get(memberId) || 0) + 1);
        }
        return counts;
    }, [agents]);

    const counts = useMemo(() => ({
        all: agents.length,
        presets: agents.filter(agent => agent.builtin && agent.kind !== "team").length,
        mine: agents.filter((agent) => !agent.builtin).length,
        teams: agents.filter((agent) => agent.kind === "team").length,
    }), [agents]);

    const filtered = useMemo(() => {
        const keyword = query.trim().toLowerCase();
        return agents
            .filter((agent) => (tab === "teams" ? agent.kind === "team" : tab === "mine" ? !agent.builtin : tab === "presets" ? agent.builtin && agent.kind !== "team" : true))
            .filter((agent) => !keyword || agent.name.toLowerCase().includes(keyword) || agent.description.toLowerCase().includes(keyword)
                || teamRoster(agent).some(id => agents.find(item => item.agentId === id)?.name.toLowerCase().includes(keyword)));
    }, [agents, query, tab]);

    const openEditor = (seed: AgentEditorSeed) => {
        setEditor({ key: `${seed.mode}:${seed.agent?.agentId ?? "new"}:${Date.now()}`, seed });
    };

    const closeEditor = () => {
        setEditor(null);
        if (searchParams.has("edit") || searchParams.has("new") || searchParams.has("type")) {
            setSearchParams({}, { replace: true });
        }
    };

    useEffect(() => {
        const editId = searchParams.get("edit");
        const wantsNew = searchParams.get("new") === "1";
        const wantsTeam = searchParams.get("type") === "team";
        const signature = editId ? `edit:${editId}` : wantsNew ? `new:${wantsTeam ? "team" : "agent"}` : "";
        if (!signature || handledLink.current === signature) return;
        if (editId) {
            if (!agentsQuery.isSuccess) return;
            const target = agents.find((agent) => agent.agentId === editId);
            handledLink.current = signature;
            if (!target) {
                message.warning("没有找到这位助手");
                return;
            }
            setEditor({ key: signature, seed: { mode: "edit", agent: target } });
            return;
        }
        handledLink.current = signature;
        setEditor({ key: signature, seed: { mode: "create", agent: null, draft: wantsTeam ? { teamMemberIds: [] } : undefined, team: wantsTeam } });
    }, [agents, agentsQuery.isSuccess, message, searchParams]);

    const openNew = (team = false) => openEditor({ mode: "create", agent: null, draft: team ? { teamMemberIds: [] } : undefined, team });

    const openCopy = (agent: AssistantAgent) => {
        const draft: Partial<AssistantAgentDraft> = {
            name: `${agent.name} 副本`,
            description: agent.description,
            persona: agent.persona,
            toolMode: agent.kind === "director" ? "edit" : agent.toolMode,
            toolIds: agent.kind === "director" ? [] : agent.toolIds,
            skillIds: agent.skillIds,
            modelKey: agent.modelKey,
            teamMemberIds: agent.teamMemberIds,
            memberModes: agent.memberModes,
            memberDuties: agent.memberDuties,
        };
        openEditor({ mode: "create", agent: null, draft, team: agent.kind === "team" });
    };

    const refresh = () => queryClient.invalidateQueries({ queryKey: AGENTS_QUERY_KEY });

    const refreshProfiles = () => Promise.all([optionsQuery.refetch(), refresh()]);
    const toggleAgent = (agent: AssistantAgent) => {
        const run = async () => {
            try {
                await updateAssistantAgent(agent.agentId, { name: agent.name, enabled: !agent.enabled });
                message.success(agent.enabled ? "已停用" : "已启用");
                await refresh();
            } catch (error) {
                message.error(error instanceof Error ? error.message : "操作失败，请稍后重试");
            }
        };
        const usage = usageOf.get(agent.agentId) || 0;
        if (agent.enabled && usage) {
            modal.confirm({
                title: `停用「${agent.name}」？`,
                content: `正在被 ${usage} 个团队使用，停用后这些团队将无法派它出场。`,
                okText: "停用",
                cancelText: "取消",
                okButtonProps: { danger: true },
                onOk: run,
            });
            return;
        }
        void run();
    };

    const deleteAgent = (agent: AssistantAgent) => {
        const usage = usageOf.get(agent.agentId) || 0;
        modal.confirm({
            title: `删除「${agent.name}」？`,
            content: usage ? `正在被 ${usage} 个团队使用，先从团队中移除后再删除。` : "删除后不能恢复；已发生的对话记录仍然保留。",
            okText: "删除",
            cancelText: "取消",
            okButtonProps: { danger: true, disabled: usage > 0 },
            onOk: async () => {
                try {
                    await deleteAssistantAgent(agent.agentId);
                    message.success("助手已删除");
                    await refresh();
                } catch (error) {
                    message.error(error instanceof Error ? error.message : "删除失败，请稍后重试");
                }
            },
        });
    };

    const loading = agentsQuery.isPending;

    return (
        <WorkspacePage className="assistant-page">
            <PageHeader
                title="创作助手"
                actions={(
                    <>
                        <DesignTemplates profiles={optionsQuery.data?.designProfiles ?? []} refresh={refreshProfiles} />
                        <Button icon={<Users className="size-3.5" />} onClick={() => openNew(true)}>组建团队</Button>
                        <Button type="primary" icon={<Plus className="size-3.5" />} onClick={() => openNew()}>新建助手</Button>
                    </>
                )}
            />

            <div className="assistant-page-toolbar">
                <div className="assistant-tabs" role="tablist" aria-label="助手分类">
                    {TABS.map((item) => (
                        <button
                            key={item.key}
                            type="button"
                            role="tab"
                            aria-selected={tab === item.key}
                            className={cn("assistant-tab", tab === item.key && "is-active")}
                            onClick={() => setTab(item.key)}
                        >
                            {item.label}
                            <span className="assistant-tab-count">{counts[item.key]}</span>
                        </button>
                    ))}
                </div>
                <Input
                    className="assistant-page-search"
                    allowClear
                    prefix={<Search className="size-3.5 text-[var(--muted-foreground)]" aria-hidden="true" />}
                    placeholder="搜索助手"
                    aria-label="搜索助手"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                />
            </div>

            {agentsQuery.isError ? (
                <EmptyState
                    icon={AlertCircle}
                    title="没有读到助手"
                    description="连接本地服务后即可管理助手。"
                    action={<Button onClick={() => void agentsQuery.refetch()}>重试</Button>}
                />
            ) : loading ? (
                <div className="assistant-grid" aria-hidden="true">
                    {Array.from({ length: 6 }).map((_, index) => <div key={index} className="assistant-card assistant-card-skeleton" />)}
                </div>
            ) : filtered.length ? (
                <div className="assistant-grid">
                    {filtered.map((agent) => (
                        <AssistantAgentCard
                            key={agent.agentId}
                            agent={agent}
                            members={agents}
                            usageCount={usageOf.get(agent.agentId) || 0}
                            onEdit={() => openEditor({ mode: "edit", agent })}
                            onCopy={() => openCopy(agent)}
                            onToggle={() => toggleAgent(agent)}
                            onDelete={() => deleteAgent(agent)}
                        />
                    ))}
                </div>
            ) : query.trim() ? (
                <EmptyState icon={Search} title="没有匹配的助手" description="换个关键词试试。" />
            ) : tab === "teams" ? (
                <EmptyState icon={Users} title="还没有团队" description="把几位助手编成一队，让负责人替你分工。" action={<Button onClick={() => openNew(true)}>组建团队</Button>} />
            ) : (
                <EmptyState icon={Plus} title="还没有自己的助手" description="新建一位，给它职责、能力和技能。" action={<Button type="primary" onClick={() => openNew()}>新建助手</Button>} />
            )}

            {editor?.seed.agent?.designInfo ? (
                <DesignTemplates key={editor.key} profiles={optionsQuery.data?.designProfiles ?? []}
                    initialId={editor.seed.agent.agentId} refresh={refreshProfiles} onDismiss={closeEditor}
                    teams={agents.filter(a => teamRoster(a).includes(editor.seed.agent!.agentId))} />
            ) : editor ? (
                <AgentEditorDrawer
                    key={editor.key}
                    open
                    seed={editor.seed}
                    agents={agents}
                    options={optionsQuery.data || null}
                    optionsLoading={optionsQuery.isPending}
                    optionsError={optionsQuery.isError}
                    onReloadOptions={() => void optionsQuery.refetch()}
                    onClose={closeEditor}
                    onSaved={(saved) => {
                        void refresh();
                        setEditor(null);
                        if (searchParams.has("edit") || searchParams.has("new") || searchParams.has("type")) setSearchParams({}, { replace: true });
                        setTab(saved.kind === "team" ? "teams" : tab);
                    }}
                    onDeleted={() => {
                        void refresh();
                        setEditor(null);
                        if (searchParams.has("edit") || searchParams.has("new") || searchParams.has("type")) setSearchParams({}, { replace: true });
                    }}
                />
            ) : null}
        </WorkspacePage>
    );
}
