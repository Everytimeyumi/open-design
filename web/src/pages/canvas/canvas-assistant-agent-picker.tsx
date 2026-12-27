import { Button, Input, Popover, Tooltip } from "antd";
import { Check, ChevronDown, Search, Users } from "lucide-react";
import { useMemo, useRef, useState } from "react";

import { AgentAvatar, AgentBadge, AgentStack } from "@/components/assistant/agent-identity";
import type { AssistantAgent } from "@/services/api/assistant-agents";
import { AGENT_KIND_LABEL, accessLabel, teamRoster } from "@/services/api/assistant-agents";

type Props = {
    separateAvatar?: boolean;
    agents: AssistantAgent[];
    selected: AssistantAgent | null;
    selectedId: string;
    loading: boolean;
    error: boolean;
    disabled?: boolean;
    streaming?: boolean;
    runningDelegations?: number;
    onSelect: (agentId: string) => void;
    onCreate: () => void;
    onManage: () => void;
    onReload: () => void;
};

function memberCount(agent: AssistantAgent) {
    return teamRoster(agent).length;
}

function secondLine(agent: AssistantAgent | null) {
    return agent ? accessLabel(agent) : "创作助手";
}

/** 侧栏标题位的助手身份与切换器；切换只影响下一条消息。 */
export function CanvasAssistantAgentPicker({ separateAvatar, agents, selected, selectedId, loading, error, disabled, streaming, runningDelegations = 0, onSelect, onCreate, onManage, onReload }: Props) {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState("");
    const searchRef = useRef<HTMLInputElement>(null);

    const enabled = useMemo(() => agents.filter((agent) => agent.enabled), [agents]);
    const filtered = useMemo(() => {
        const keyword = query.trim().toLowerCase();
        return keyword ? enabled.filter((agent) => [agent.name, agent.description, agent.designInfo?.example, agent.designInfo?.category,
            agent.toolIds?.join(" "), ...teamRoster(agent).map(id => agents.find(a => a.agentId === id)?.name)].join(" ").toLowerCase().includes(keyword)) : enabled;
    }, [agents, enabled, query]);
    const director = filtered.filter((agent) => agent.kind === "director");
    const presets = filtered.filter((agent) => agent.kind === "preset" && agent.agentId !== "od_general");
    const mine = filtered.filter((agent) => agent.kind === "custom");
    const teams = filtered.filter((agent) => agent.kind === "team");
    const hasCustom = enabled.some((agent) => agent.kind === "custom");

    const row = (agent: AssistantAgent) => {
        const members = teamRoster(agent)
            .map((id) => agents.find((item) => item.agentId === id))
            .filter((item): item is AssistantAgent => Boolean(item))
            .map((item) => ({ agentId: item.agentId, name: item.name }));
        return (
            <button key={agent.agentId} type="button" className="canvas-assistant-picker-row" aria-pressed={agent.agentId === selectedId} onClick={() => { onSelect(agent.agentId); setOpen(false); setQuery(""); }}>
                {agent.kind === "team" ? <AgentStack members={members} size={24} /> : <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={24} />}
                <span className="canvas-assistant-picker-row-main">
                    <span className="canvas-assistant-picker-row-name">{agent.name}</span>
                    <span className="canvas-assistant-picker-row-meta">
                        {AGENT_KIND_LABEL[agent.kind]}
                        {" · " + accessLabel(agent)}
                    </span>
                </span>
                {agent.agentId === selectedId ? <Check className="size-3.5 shrink-0" aria-hidden="true" /> : null}
            </button>
        );
    };

    const group = (title: string, items: AssistantAgent[]) => items.length ? (
        <div className="canvas-assistant-picker-group">
            <div className="canvas-assistant-picker-group-title">{title}</div>
            {items.map(row)}
        </div>
    ) : null;

    const panel = (
        <div className="canvas-assistant-agent-panel" aria-label="选择助手">
            <div className="canvas-assistant-agent-search">
                <Input
                    ref={searchRef as never}
                    size="small"
                    allowClear
                    prefix={<Search className="size-3.5 text-[var(--muted-foreground)]" aria-hidden="true" />}
                    placeholder="搜索助手"
                    aria-label="搜索助手"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}
                />
            </div>
            <div className="canvas-assistant-agent-list">
                {loading && !enabled.length ? <p className="canvas-assistant-meta">正在读取助手…</p> : null}
                {error ? <div className="canvas-assistant-agent-error"><span>没有读到助手列表</span><Button size="small" onClick={onReload}>重试</Button></div> : null}
                {group("默认", filtered.filter((agent) => agent.agentId === "od_general"))}
                {group("预置助手", presets)}
                {group("我的助手", mine)}
                {group("助手团队", teams)}
                {group("兼容助手", director)}
                {agents.filter((a) => !a.enabled && a.designInfo && (!query.trim() || a.name.includes(query.trim()))).map((a) => (
                    <p className="canvas-assistant-meta" key={a.agentId}>{a.name} · 请检查停用或冲突的模板 {a.designInfo?.unavailable.join("、")}</p>
                ))}
                {!loading && !filtered.length ? <p className="canvas-assistant-meta">{query.trim() ? "没有找到匹配的助手" : "还没有可选助手"}</p> : null}
                {!hasCustom && !query.trim() && !loading ? <p className="canvas-assistant-agent-empty">还没有自定义助手，可在下方新建。</p> : null}
            </div>
            <div className="canvas-assistant-agent-footer">
                <Button size="small" onClick={onCreate}>新建助手</Button>
                <Button size="small" type="text" onClick={onManage}>管理助手…</Button>
                <span className="canvas-assistant-agent-hint">切换只影响下一条消息</span>
            </div>
        </div>
    );

    const statusLine = streaming
        ? `正在处理${runningDelegations ? ` · ${runningDelegations} 位成员在协作` : ""}`
        : secondLine(selected);
    const avatar = selected
        ? selected.kind === "team"
            ? <AgentStack size={28} members={teamRoster(selected).map((id) => agents.find((agent) => agent.agentId === id)).filter((agent): agent is AssistantAgent => Boolean(agent)).map((agent) => ({ agentId: agent.agentId, name: agent.name }))} />
            : <AgentAvatar agentId={selected.agentId} name={selected.name} kind={selected.kind} size={28} />
        : <AgentAvatar agentId={selectedId} name="openDesign" kind="preset" size={28} />;

    const button = (
        <button type="button" className="canvas-assistant-identity" aria-label="选择助手" disabled={disabled} aria-haspopup="dialog" aria-expanded={open} title={disabled ? "当前回复结束后可切换" : "选择这个对话使用的助手"}>
            {!separateAvatar && avatar}
            <span className="canvas-assistant-identity-text">
                <span className="canvas-assistant-identity-name">{selected?.name || (loading ? "读取助手…" : "请选择助手")}</span>
                <span className="canvas-assistant-identity-detail" aria-live="polite">{statusLine}</span>
            </span>
            {selected && !separateAvatar ? <AgentBadge kind={selected.kind} builtin={selected.builtin} memberCount={selected.kind === "team" ? memberCount(selected) : undefined} /> : null}
            <ChevronDown className="size-3.5 shrink-0" aria-hidden="true" />
        </button>
    );

    if (disabled) return <Tooltip title="当前回复结束后可切换">{button}</Tooltip>;

    return (
        <Popover
            trigger="click"
            open={open}
            onOpenChange={(next) => { setOpen(next); if (next) { onReload(); requestAnimationFrame(() => searchRef.current?.focus()); } else setQuery(""); }}
            placement="bottomLeft"
            arrow={false}
            content={panel}
            overlayClassName="canvas-assistant-agent-popover"
        >
            {button}
        </Popover>
    );
}
