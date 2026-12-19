import { Button, Dropdown, type MenuProps } from "antd";
import { Copy, MoreHorizontal, Pencil, Power, Trash2, Users } from "lucide-react";

import { AgentAvatar, AgentBadge, AgentStack } from "@/components/assistant/agent-identity";
import { cn } from "@/lib/utils";
import type { AssistantAgent } from "@/services/api/assistant-agents";
import { TOOL_MODE_LABEL } from "@/services/api/assistant-agents";
import { modelDisplayName, useConfigStore } from "@/stores/use-config-store";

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
    const config = useConfigStore((state) => state.config);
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
    const model = agent.modelKey ? modelDisplayName(config, agent.modelKey) : "跟随默认";
    const skills = agent.skillIds === "*" ? "全部技能" : `${agent.skillIds.length} 个技能`;
    const teamMembers = agent.teamMemberIds
        .map((id) => members.find((member) => member.agentId === id))
        .filter((member): member is AssistantAgent => Boolean(member));

    return (
        <article
            className={cn("assistant-card", !agent.enabled && "is-disabled")}
            role="button"
            tabIndex={0}
            onClick={onEdit}
            onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onEdit(); } }}
            aria-label={`编辑助手 ${agent.name}`}
        >
            <div className="assistant-card-head">
                {agent.kind === "team" ? <AgentStack members={teamMembers.map((member) => ({ agentId: member.agentId, name: member.name }))} size={36} /> : <AgentAvatar agentId={agent.agentId} name={agent.name} kind={agent.kind} size={36} />}
                <div className="assistant-card-title">
                    <div className="assistant-card-name-row">
                        <span className="assistant-card-name">{agent.name}</span>
                        <AgentBadge kind={agent.kind} builtin={agent.builtin} toolMode={agent.toolMode} enabled={agent.enabled} memberCount={agent.teamMemberIds.length} />
                    </div>
                    <span className="assistant-card-mode">{TOOL_MODE_LABEL[agent.toolMode]}</span>
                </div>
                <Dropdown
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
                </Dropdown>
            </div>
            <p className="assistant-card-description">{agent.description || "还没有填写描述。"}</p>
            <div className="assistant-card-chips">
                <span>{model}</span>
                <span>{skills}</span>
                {agent.kind === "team" ? <span><Users className="size-3" aria-hidden="true" />{agent.teamMemberIds.length} 位成员</span> : null}
            </div>
        </article>
    );
}
