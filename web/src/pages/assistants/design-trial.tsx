import { Radio } from "antd";
import { useState } from "react";

import type { DesignProfile, DesignStageEdits } from "@/services/api/assistant-agents";

type Mode = "canvas" | "read" | "plan" | "storyboard";

export function orderDesignStages(card: DesignProfile, edits: DesignStageEdits) {
    const graph = card.stagePreview ?? {};
    const remaining = new Set(Object.keys(graph));
    const order: string[] = [];
    while (remaining.size) {
        const key = [...remaining].find((id) => [...graph[id].required, ...(edits[id]?.after ?? [])]
            .every((dep) => order.includes(dep)));
        if (!key) break;
        order.push(key);
        remaining.delete(key);
    }
    return { order, blocked: [...remaining] };
}

type TrialProps = {
    card: DesignProfile;
    profiles: DesignProfile[];
    edits: DesignStageEdits;
    tools: string[];
    limit: number;
    enabled: boolean;
    rosterChanged: boolean;
};

export function DesignTrial({ card, profiles, edits, tools, limit, enabled, rosterChanged }: TrialProps) {
    const [mode, setMode] = useState<Mode>("canvas");
    const { order, blocked } = orderDesignStages(card, edits);
    const candidates = card.modePreview?.[mode];
    const allowed = tools.filter((tool) => candidates?.includes(tool));
    const excluded = tools.filter((tool) => !candidates?.includes(tool));
    const stages = card.kind === "team" && mode !== "plan";
    return (
        <details className="rounded-lg border p-3">
            <summary className="cursor-pointer font-medium">本地试跑 · 检查当前草稿</summary>
            <p className="my-2">仅推演工具和阶段。不会保存设置、调用模型或修改画布。</p>
            {!enabled || card.unavailable.length ? <p>当前模板不可用，启用并核对所有席位后再试。</p>
                : rosterChanged ? <p>席位顺序或人员已变化，保存后可核对新的依赖顺序。</p>
                : <>
                    <Radio.Group value={mode} onChange={(e) => setMode(e.target.value)} size="small" optionType="button"
                        options={[{ value: "canvas", label: "画布" }, { value: "read", label: "只读" },
                            { value: "plan", label: "计划" }, { value: "storyboard", label: "分镜" }]} />
                    {candidates ? <>
                        <p className="mt-2 break-words">{stages ? "交付后负责人" : "本轮"}可用工具 · {allowed.join("、") || "无"}</p>
                        {!!excluded.length && <p className="break-words">本模式不可用 · {excluded.join("、")}</p>}
                        <p>实际操作仍须核对选区、引用、技能版本与审批。</p>
                    </> : <p>服务端未提供模式预览。</p>}
                    {stages && !blocked.length && <>
                        <p className="mt-2">依次执行 {order.length} 个只读阶段，至少需要 {order.length} 次模型请求。</p>
                        {order.length > limit && <p role="alert">请求上限为 {limit} 次，无法跑完全部阶段。</p>}
                        <ol className="list-decimal pl-5">
                            {order.map((key) => {
                                const stage = card.stagePreview![key];
                                const owner = profiles.find((profile) => profile.id === stage.owner);
                                return <li className="my-1" key={key}>
                                    <strong>{owner?.name ?? stage.owner}</strong> · {stage.baseTask ?? stage.task}
                                    {edits[key]?.check && <p>检查 · {edits[key]?.check}</p>}
                                    {key === "direction" && <p>等待方向确认</p>}
                                    {key === "page" && <p>等待代表页面确认</p>}
                                </li>;
                            })}
                        </ol>
                    </>}
                    {card.kind === "team" && !stages && <p>负责人单独答复，不推进团队阶段。</p>}
                </>}
        </details>
    );
}
