import { Button, Dropdown, Select } from "antd";
import { RefreshCw, SlidersHorizontal } from "lucide-react";
import { CODEX_REFERENCE_LIMIT, codexImageInputError, creationModels, isCodexModel, type CreationKind } from "@/lib/creation-models";
import { modelCompatibilityError, type ModelRequirements } from "@/lib/model-selection";
import { editTools, setEditPreference, useEditPreference, refreshInventory, useInventory, type EditTool } from "@/services/creation-inventory";
import { useEffectiveConfig } from "@/stores/use-config-store";

type Props = {
    tool?: EditTool; requirements?: ModelRequirements; kind: CreationKind; value: string; onChange: (value: string) => void;
    disabled?: boolean; compact?: boolean; className?: string; onManage?: () => void;
};

/** 两种引擎共享搜索与分组，已失效的选择保留提示，禁止替换成首项。 */
export function CreationModelSelect({ tool, requirements, kind, value, onChange, disabled, compact, className, onManage }: Props) {
    const config = useEffectiveConfig();
    const { inventory, loading, error } = useInventory();
    const remembered = useEditPreference(tool || "reference");
    const candidate = requirements?.input?.imageCount && !isCodexModel(value)
        ? inventory?.models?.find(m => m.imageInput) : undefined;
    const choices = creationModels(config, inventory, kind, candidate ? "codex:" + candidate.model : value).map(choice => {
        if (choice.disabled || !requirements) return choice;
        const input = requirements.input;
        const reason = isCodexModel(choice.value)
            ? codexImageInputError(kind === "assistant" && input ? { ...input, textCount: 1 } : input, true, inventory?.models?.find(m => "codex:" + m.model === choice.value)?.imageInput, kind === "image" && (!tool || tool === "reference") ? CODEX_REFERENCE_LIMIT : 1)
            : modelCompatibilityError(config, choice.value, { ...requirements, options: undefined, imageSize: undefined });
        return reason ? { ...choice, disabled: true, title: reason } : choice;
    });
    const name = kind === "assistant" ? "助手模型" : "生图模型";
    const groups = Array.from(new Set(choices.map(c => c.channel)), label => ({
        label, options: choices.filter(c => c.channel === label).map(c => ({ ...c,
            search: [label, c.label, c.value].join(" "), label: c.label + (c.disabled ? " · " + c.title : "") })),
    }));
    const current = choices.find(c => c.value === value);
    const engines = kind === "image" && compact && current && isCodexModel(value) ? inventory?.models : undefined;
    const adjustable = engines && engines.length > 1;
    const picker = <Select aria-label={name} className={adjustable ? "min-w-0 flex-1" : className} disabled={disabled}
        size={compact ? "small" : "middle"} variant={compact ? "borderless" : "outlined"}
        style={{ minWidth: 0, ...(!compact && { width: "100%" }) }}
        placeholder={value ? "已选模型不可用，请重选" : "选择" + name}
        showSearch={{ optionFilterProp: "search" }} value={current?.value} options={groups}
        onChange={onChange} popupMatchSelectWidth={false} placement={compact ? "topLeft" : "bottomLeft"}
        notFoundContent={loading ? "正在读取目录…" : "暂无匹配模型"}
        labelRender={() => current ? current.label + " · " + current.channel.split(" · ")[0] : ""}
        popupRender={menu => <div style={{ maxWidth: "min(400px, 88vw)" }}>
            {menu}
            {tool && current && <Button size="small" type="text" disabled={!!current.disabled && remembered !== value}
                onMouseDown={event => event.preventDefault()}
                onClick={() => setEditPreference(tool, remembered === value ? "" : value)}>
                {remembered === value ? "以后跟随默认" : "将当前模型设为" + editTools[tool] + "默认"}
            </Button>}
            {error && <div role="status" className="px-3 py-1 text-xs">{error}</div>}
            <div className="flex items-center justify-between gap-2 border-t border-foreground/10 pt-1" onMouseDown={e => e.preventDefault()}>
                <Button size="small" type="text" loading={loading} onClick={() => void refreshInventory()} icon={<RefreshCw size={12} />}>刷新 Codex</Button>
                {onManage && <Button type="link" size="small" onClick={onManage}>管理模型</Button>}
            </div>
        </div>} />;
    if (!adjustable) return picker;
    return <div className={"flex min-w-0 items-center gap-1 " + (className || "")}>
        {picker}
        <Dropdown trigger={["click"]} disabled={disabled} menu={{
            selectable: true, selectedKeys: [value],
            items: engines.map(m => ({ key: "codex:" + m.model, label: m.model, disabled: !!requirements?.input?.imageCount && !m.imageInput })),
            onClick: ({ key }) => onChange(key),
        }}>
            <Button size="small" type="text" title="执行生图的 Codex 模型" aria-label="执行生图的 Codex 模型"
                disabled={disabled} icon={<SlidersHorizontal size={14} />} />
        </Dropdown>
    </div>;
}
