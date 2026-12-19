import { Crown, Lock, Users } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";

import { cn } from "@/lib/utils";
import type { AssistantAgentKind } from "@/services/api/agent-assistant";
import type { AssistantToolMode } from "@/services/api/assistant-agents";
import "./agent-identity.css";

const TINTS = [
    "var(--palette-node-skill)",
    "var(--palette-node-audio)",
    "var(--palette-node-frame)",
    "var(--palette-node-character)",
    "var(--palette-node-script)",
    "var(--palette-node-image)",
];

/** 身份色只由标识稳定推导：导演固定橙色，其他助手散列到六个节点色板。 */
export function agentTint(agentId: string | undefined, kind?: AssistantAgentKind) {
    if (kind === "director" || !agentId || agentId === "director") return "var(--palette-node-skill)";
    let hash = 0;
    for (const ch of agentId) hash = (hash * 31 + (ch.codePointAt(0) ?? 0)) >>> 0;
    return TINTS[hash % TINTS.length];
}

function initials(name: string, compact: boolean) {
    const clean = (name || "").trim();
    if (!clean) return "助";
    const han = clean.match(/[\u4e00-\u9fff]/g);
    if (han?.length) return compact ? han[0] : han.slice(0, 2).join("");
    return clean.slice(0, 1).toUpperCase();
}

type AvatarSize = 18 | 20 | 24 | 28 | 36;

export function AgentAvatar({ agentId, name, kind, size = 24, className }: { agentId?: string; name?: string; kind?: AssistantAgentKind; size?: AvatarSize; className?: string }) {
    const tint = agentTint(agentId, kind);
    // 小头像只放一个字，避免两个汉字挤在圆形边缘里被裁切；36px 卡片头像保留双字。
    const compact = size < 36;
    const style: CSSProperties = {
        width: size,
        height: size,
        fontSize: Math.max(9, Math.round(size * (compact ? 0.44 : 0.32))),
        background: `color-mix(in srgb, ${tint} 16%, var(--card))`,
        color: `color-mix(in srgb, ${tint} 70%, var(--foreground))`,
    };
    return <span aria-hidden="true" className={cn("agent-avatar", className)} style={style}>{initials(name || "", compact)}</span>;
}

/** 团队叠头：最多两张成员头像，其余合并成 +N。 */
export function AgentStack({ members, size = 36, className }: { members: { agentId?: string; name?: string }[]; size?: AvatarSize; className?: string }) {
    const shown = members.slice(0, 2);
    const rest = members.length - shown.length;
    const overlap = Math.round(size * 0.24);
    return (
        <span className={cn("agent-stack", className)} aria-label={`${members.length} 位成员`}>
            {shown.map((member, index) => (
                <span key={member.agentId || index} className="agent-stack-item" style={{ marginLeft: index === 0 ? 0 : -overlap }}>
                    <AgentAvatar agentId={member.agentId} name={member.name} size={size} />
                </span>
            ))}
            {rest > 0 ? <span className="agent-stack-more" style={{ width: size, height: size, marginLeft: -overlap, fontSize: Math.max(9, Math.round(size * 0.36)) }}>+{rest}</span> : null}
        </span>
    );
}

export function AgentBadge({ kind, builtin, toolMode, enabled = true, memberCount, className }: { kind?: AssistantAgentKind; builtin?: boolean; toolMode?: AssistantToolMode; enabled?: boolean; memberCount?: number; className?: string }) {
    if (!enabled) return <span className={cn("agent-badge", className)}>已停用</span>;
    if (kind === "director") return <span className={cn("agent-badge agent-badge-director", className)}><Crown className="size-2.5" aria-hidden="true" />内置</span>;
    if (kind === "team") return <span className={cn("agent-badge", className)}><Users className="size-2.5" aria-hidden="true" />团队{memberCount ? ` · ${memberCount} 人` : ""}</span>;
    if (kind === "preset") return <span className={cn("agent-badge", className)}>预置</span>;
    if (builtin) return <span className={cn("agent-badge agent-badge-director", className)}><Crown className="size-2.5" aria-hidden="true" />内置</span>;
    if (toolMode === "read") return <span className={cn("agent-badge", className)}><Lock className="size-2.5" aria-hidden="true" />只读</span>;
    return null;
}

/** 回合身份标签：头像 + 名称 + 一个语义徽章；无任何卡片底色。 */
export function AgentIdentity({ agentId, name, kind, toolMode, memberCount, trailing, className }: { agentId?: string; name: string; kind?: AssistantAgentKind; toolMode?: AssistantToolMode; memberCount?: number; trailing?: ReactNode; className?: string }) {
    return (
        <div className={cn("agent-identity", className)} aria-label={`本条由${name}回复`}>
            <AgentAvatar agentId={agentId} name={name} kind={kind} size={18} />
            <span className="agent-identity-name">{name}</span>
            <AgentBadge kind={kind} toolMode={toolMode} memberCount={memberCount} />
            {trailing}
        </div>
    );
}
