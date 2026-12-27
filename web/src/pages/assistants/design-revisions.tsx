import { useQuery } from "@tanstack/react-query";
import { Button, InputNumber } from "antd";
import { useState } from "react";

import { readDesignRevision, type DesignProfile } from "@/services/api/assistant-agents";

const fields: Record<string, string> = {
    name: "显示名称", persona: "补充要求", description: "用途", enabled: "启用模板", lead: "负责人",
    members: "成员", memberOrder: "席位顺序", modelKey: "对话模型", allowedSkills: "方法范围",
    memberAccess: "成员权限", memberDuties: "团队职责", leadAccess: "负责人交付权限",
    allowedOps: "工具范围", limits: "请求与工具限额", stageEdits: "阶段规则", useProjectMemory: "使用项目方向",
};

function format(value: unknown): string {
    if (value === undefined) return "继承当时模板";
    if (typeof value === "boolean") return value ? "开启" : "关闭";
    if (typeof value === "string") return value || "空";
    if (Array.isArray(value)) return value.join("、") || "无";
    return JSON.stringify(value, null, 2);
}

export function DesignRevisions({ card }: { card: DesignProfile }) {
    const [revision, setRevision] = useState<number | null>(card.revision - 1);
    const [selected, setSelected] = useState<number | null>(null);
    const { data, isFetching, isError, refetch } = useQuery({
        queryKey: ["design-revision", card.id, card.revision, selected],
        queryFn: () => readDesignRevision(card.id, selected!),
        enabled: selected !== null,
        retry: false,
        gcTime: 0,
    });
    const current = card.changes ?? {};
    const previous = data?.changes ?? {};
    const keys = [...new Set([...Object.keys(previous), ...Object.keys(current)])]
        .filter((key) => JSON.stringify(previous[key]) !== JSON.stringify(current[key]));
    return (
        <details className="break-words">
            <summary className="cursor-pointer">比较个人修订</summary>
            <p>仅比较已保存的个人设置，保留当前草稿和权限。</p>
            <div className="my-2 flex items-center gap-2">
                <InputNumber aria-label="历史修订号" min={1} max={card.revision - 1} precision={0} value={revision}
                    onChange={(n) => { setRevision(n); setSelected(null); }} />
                <Button size="small" loading={isFetching} disabled={!revision || revision >= card.revision || revision < 1}
                    onClick={() => selected === revision ? void refetch() : setSelected(revision)}>与当前修订比较</Button>
            </div>
            {isError && <p role="alert">未能读取这次修订，请核对版本后重试。</p>}
            {data && !isError && <>
                <p>修订 {data.revision}（模板 v{data.baseVersion}）→ 修订 {card.revision}（模板 v{card.version}）</p>
                {data.baseVersion !== card.version && <p>基础模板版本不同，继承项的实际内容可能变化。</p>}
                {!keys.length && <p>个人设置相同。</p>}
                {keys.map((key) => <section key={key} className="mt-2 whitespace-pre-wrap">
                    <strong>{fields[key] ?? key}</strong>
                    <p>历史 · {format(previous[key])}</p>
                    <p>当前 · {format(current[key])}</p>
                </section>)}
            </>}
        </details>
    );
}
