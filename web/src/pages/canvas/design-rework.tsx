import { Button, Input, Popconfirm } from "antd";
import { useState } from "react";
import type { DesignRun } from "@/services/api/assistant-agents";

export function ReworkButton({ run, stageKey, button, disabled, submit }: {
    run: DesignRun; stageKey: string; button: string; disabled: boolean;
    submit: (reason: string, version?: number) => void;
}) {
    const [reason, setReason] = useState("");
    const [version, setVersion] = useState("");
    const current = run.stages.find(s => s.key === stageKey)?.version;
    const affected = run.reworkImpact?.[stageKey];
    const versions = run.stages.filter(stage => affected?.includes(stage.key));
    const earlier = run.usage?.filter(u => u.stage === stageKey && u.status === "done" &&
        u.version && current && u.version < current) ?? [];
    return <Popconfirm title="确认返工范围" okText="开始返工" cancelText="保留原稿"
        description={<div className="design-impact">
            {versions.length ? versions.map(stage =>
                <p key={stage.key}>{stage.key === stageKey ? "重做" : "需重新处理"} · {stage.owner} v{stage.version} · {stage.task}</p>
            ) : <p>没有记录完整依赖，关联的后续成果可能需要重新处理。</p>}
            {!!earlier.length && stageKey !== "review" && <label>修改依据
                <select value={version} onChange={e => setVersion(e.target.value)}>
                    <option value="">当前 v{current}</option>
                    {earlier.map(u => <option key={u.turnId} value={u.version}>历史 v{u.version}</option>)}
                </select>
            </label>}
            {stageKey !== "review" && <Input.TextArea rows={2} aria-label="返工要求" maxLength={1000}
                placeholder="说明要调整和保留的内容" value={reason} onChange={e => setReason(e.target.value)} />}
            <p>原稿保留，受影响版本将退出当前交付，未执行提案失效。不会自动修改画布。</p>
        </div>} onConfirm={() => submit(reason.trim(), version ? Number(version) : undefined)}
        onCancel={() => { setReason(""); setVersion(""); }}>
        <Button autoInsertSpace={false} aria-label={button} size="small" disabled={disabled}>{button}</Button>
    </Popconfirm>;
}
