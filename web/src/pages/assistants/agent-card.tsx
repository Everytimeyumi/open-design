import { Button, Dropdown, type MenuProps } from "antd";
import { Copy, MoreHorizontal, Pencil, Power, Trash2 } from "lucide-react";

import { AgentAvatar, AgentBadge, AgentStack } from "@/components/assistant/agent-identity";
import { cn } from "@/lib/utils";
import type { AssistantAgent } from "@/services/api/assistant-agents";
import { teamRoster, accessLabel } from "@/services/api/assistant-agents";

type Props = {
    agent: AssistantAgent;
    members: AssistantAgent[];
    usageCount: number;
    onEdit: () => void;
    onCopy: () => void;
    onToggle: () => void;
    onDelete: () => void;
};

export function AssistantAgentCard({ agent, members, usageCount, onEdit, onCopy, onToggle, onDelete }: Props) {
    const canDelete = !agent.builtin && usageCount === 0;
    const deleteReason = agent.builtin ? "内置与预置助手不能删除" : usageCount ? `正在被 ${usageCount} 个团队使用，先从团队中移除后再删除。` : "";
    const deleteScopeLabel = agent.kind === "preset" ? "预置" : "内置";
    const items: MenuProps["items"] = [
        { key: "edit", icon: <Pencil className="size-3.5" />, label: "编辑" },
        { key: "copy", icon: <Copy className="size-3.5" />, label: "复制" },
        ...(agent.builtin && agent.kind === "director" ? [] : [{ key: "toggle", icon: <Power className="size-3.5" />, label: agent.enabled ? "停用" : "启用" }]),
        { type: "divider" as const },
        { key: "delete", danger: true, disabled: !canDelete, icon: <Trash2 className="size-3.5" />, label: canDelete ? "删除" : <span title={deleteReason}>删除<span className="ml-1 text-[var(--muted-foreground)]">（{agent.builtin ? deleteScopeLabel : "被团队使用"}）</span></span> },
    ];
    const teamMembers = teamRoster(agent)
        .map((id) => members.find((member) => member.agentId === id))
        .filter((member): member is AssistantAgent => Boolean(member));

    return (
        <article
            className={cn("assistant-card", !agent.enabled && "is-disabled")}
            role="button"
            tabIndex={0}
            onClick={onEdit}
            onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); onEdit(); } }}
            aria-label={`编辑助手 ${agent.name}`}
        >
            <div className="assistant-card-head">
                {agent.kind === "team" ? <AgentStack members={teamMembers.map((member) => ({ agentId: member.agentId, name: member.name }))} size={28} /> : <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={36} />}
                <div className="assistant-card-title">
                    <div className="assistant-card-name-row">
                        <span className="assistant-card-name">{agent.name}</span>
                        {(!agent.enabled || agent.kind !== "team") && <AgentBadge kind={agent.kind} builtin={agent.builtin} enabled={agent.enabled} />}
                    </div>
                    {agent.kind === "team" && <span className="assistant-card-mode">{agent.builtin ? "预置团队" : "我的团队"} · {teamMembers.length} 人</span>}
                    {agent.kind === "custom" && <span className="assistant-card-mode">{accessLabel(agent)}</span>}
                </div>
                {!agent.designInfo && <Dropdown
                    trigger={["click"]}
                    menu={{
                        items,
                        onClick: ({ key, domEvent }) => {
                            domEvent.stopPropagation();
                            if (key === "edit") onEdit();
                            if (key === "copy") onCopy();
                            if (key === "toggle") onToggle();
                            if (key === "delete") onDelete();
                        },
                    }}
                >
                    <Button type="text" size="small" aria-label={`更多操作 ${agent.name}`} icon={<MoreHorizontal className="size-4" />} onClick={(event) => event.stopPropagation()} />
                </Dropdown>}
            </div>
            <p className="assistant-card-description">{agent.kind === "team"
                ? teamMembers.map(m => m.name).join(" · ")
                : agent.description?.split("。输入")[0] || "尚未填写描述"}</p>
        </article>
    );
}
