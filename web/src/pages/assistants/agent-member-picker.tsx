import { Button, Input, Popover } from "antd";
import { Plus, Search, X } from "lucide-react";
import { useMemo, useRef, useState } from "react";

import { AgentAvatar, AgentBadge } from "@/components/assistant/agent-identity";
import type { AssistantAgent } from "@/services/api/assistant-agents";
import { TOOL_MODE_LABEL } from "@/services/api/assistant-agents";

type Props = {
    agents: AssistantAgent[];
    selectedIds: string[];
    max: number;
    selfId: string | null;
    onChange: (ids: string[]) => void;
};

/** 团队成员选择：只列启用、非导演、非团队、非自己、未入队的助手。 */
export function AssistantAgentMemberPicker({ agents, selectedIds, max, selfId, onChange }: Props) {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState("");
    const inputRef = useRef<HTMLInputElement>(null);
    const selected = selectedIds
        .map((id) => agents.find((agent) => agent.agentId === id))
        .filter((agent): agent is AssistantAgent => Boolean(agent));
    const candidates = useMemo(() => {
        const keyword = query.trim().toLowerCase();
        return agents.filter((agent) =>
            agent.enabled
            && agent.kind !== "director"
            && agent.kind !== "team"
            && agent.agentId !== selfId
            && !selectedIds.includes(agent.agentId)
            && (!keyword || agent.name.toLowerCase().includes(keyword) || agent.description.toLowerCase().includes(keyword)),
        );
    }, [agents, query, selectedIds, selfId]);

    const add = (agentId: string) => {
        if (selectedIds.length >= max || selectedIds.includes(agentId)) return;
        onChange([...selectedIds, agentId]);
        setQuery("");
        setOpen(false);
    };

    const panel = (
        <div className="assistant-member-panel">
            <Input
                ref={inputRef as never}
                size="small"
                allowClear
                prefix={<Search className="size-3.5 text-[var(--muted-foreground)]" aria-hidden="true" />}
                placeholder="搜索助手"
                aria-label="搜索可加入团队的助手"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
            />
            <div className="assistant-member-list">
                {candidates.length ? candidates.map((agent) => (
                    <button key={agent.agentId} type="button" className="assistant-member-row" onClick={() => add(agent.agentId)}>
                        <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={24} />
                        <span className="assistant-member-row-main">
                            <span className="assistant-member-row-name">{agent.name}</span>
                            <span className="assistant-member-row-meta">{TOOL_MODE_LABEL[agent.toolMode]} · {agent.description || "没有描述"}</span>
                        </span>
                    </button>
                )) : <p className="assistant-member-empty">{query.trim() ? "没有匹配的助手" : "没有可加入的助手"}</p>}
            </div>
        </div>
    );

    return (
        <div className="assistant-member-picker">
            {selected.length ? (
                <div className="assistant-member-selected">
                    {selected.map((agent) => (
                        <div key={agent.agentId} className="assistant-member-selected-row">
                            <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={36} />
                            <div className="assistant-member-selected-main">
                                <div className="assistant-member-selected-name">
                                    {agent.name}
                                    <AgentBadge kind={agent.kind} toolMode={agent.toolMode} />
                                </div>
                                <span className="assistant-member-selected-description">{agent.description || "没有描述"}</span>
                            </div>
                            <Button type="text" size="small" aria-label={`移除成员 ${agent.name}`} icon={<X className="size-3.5" />} onClick={() => onChange(selectedIds.filter((id) => id !== agent.agentId))} />
                        </div>
                    ))}
                </div>
            ) : <p className="assistant-member-empty">还没有成员。成员只读，不能继续委派。</p>}
            <Popover
                trigger="click"
                open={open}
                onOpenChange={(next) => { setOpen(next); if (next) requestAnimationFrame(() => inputRef.current?.focus()); else setQuery(""); }}
                placement="bottomLeft"
                arrow={false}
                content={panel}
                overlayClassName="assistant-member-popover"
            >
                <Button size="small" icon={<Plus className="size-3.5" />} disabled={selectedIds.length >= max}>{selectedIds.length >= max ? `已满 ${max} 人` : "添加成员"}</Button>
            </Popover>
        </div>
    );
}
