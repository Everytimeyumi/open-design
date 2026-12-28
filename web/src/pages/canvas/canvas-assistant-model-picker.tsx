import { CreationModelSelect } from "@/components/creation-model-select";
import { Select } from "antd";
import { assistantModelOptions, resolveAssistantModel } from "@/lib/assistant-model";
import { modelDisplayName, resolveModelChannel, useConfigStore } from "@/stores/use-config-store";

export type SessionPicker = { value: string; change: (value: string) => void; manage: () => void };
export function CanvasAssistantModelPicker({ busy, fixed, session }: { busy: boolean; fixed?: string; session?: SessionPicker }) {
    const config = useConfigStore((state) => state.config);
    const selected = resolveAssistantModel(config);
    const options = assistantModelOptions(config).map((value) => ({
        value,
        label: modelDisplayName(config, value),
        title: `${modelDisplayName(config, value)} · ${resolveModelChannel(config, value).name}`,
    }));
    if (fixed) return (
        <span className="canvas-assistant-model truncate" title={"模板指定模型 · " + fixed}>
            {options.find((o) => o.value === fixed)?.label ?? fixed}
        </span>
    );
    if (session) return <CreationModelSelect kind="assistant" className="canvas-assistant-model" compact
        disabled={busy} value={session.value} onChange={session.change} onManage={session.manage} />;
    return (
        <Select
            className="canvas-assistant-model"
            aria-label="助手模型"
            size="small"
            variant="borderless"
            value={selected || undefined}
            placeholder={options.length ? "选择助手模型" : "暂无可用模型"}
            options={options}
            disabled={busy || options.length === 0}
            placement="topLeft"
            popupMatchSelectWidth={false}
            onChange={(value) => {
                if (!busy && assistantModelOptions(useConfigStore.getState().config).includes(value)) {
                    useConfigStore.getState().updateConfig("assistantModel", value);
                }
            }}
        />
    );
}
