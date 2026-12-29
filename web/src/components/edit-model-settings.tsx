import { Button, message } from "antd";
import { editPreference, editTools, setEditPreference, useEditPreference, useInventory, type EditTool } from "@/services/creation-inventory";
import { CreationModelSelect } from "./creation-model-select";

const tools = Object.keys(editTools) as EditTool[];
const input = { imageCount: 1, textCount: 1, videoCount: 0, audioCount: 0, characterCount: 0 };

function ToolRow({ tool }: { tool: EditTool }) {
    const value = useEditPreference(tool);
    return <div className="flex items-center gap-2">
        <span className="w-24">{editTools[tool]}</span>
        <CreationModelSelect kind="image" compact className="min-w-0 flex-1" requirements={{ capability: "image", input }}
            value={value} onChange={model => setEditPreference(tool, model)} />
        <Button size="small" type="text" disabled={!value} onClick={() => setEditPreference(tool, "")}>
            {value ? "恢复默认" : "跟随默认"}
        </Button>
    </div>;
}

export function EditModelSettings() {
    const { inventory } = useInventory();
    const model = inventory?.models?.find(m => m.imageInput);
    return <details className="mt-3 border-t border-foreground/10 py-3">
        <summary className="cursor-pointer font-medium">画布工具模型</summary>
        <p className="my-2 text-xs opacity-70">仅影响新编辑。单图编辑将发送原图，Codex 使用套餐额度，API 可能产生费用。</p>
        <div className="space-y-2">{tools.map(tool => <ToolRow key={tool} tool={tool} />)}</div>
        <div className="mt-3 flex flex-wrap gap-2">
            <Button size="small" disabled={!model || inventory?.windows?.some(w => w.usedPercent >= 100)}
                onClick={() => {
                    if (!model) return;
                    const pending = tools.filter(t => !editPreference(t));
                    pending.forEach(t => setEditPreference(t, "codex:" + model.model));
                    void message.success("已设置 " + pending.length + " 个工具，保留已有独立选择");
                }}>跟随默认的工具使用 Codex · {model?.model || "暂无可用模型"}</Button>
            <Button size="small" onClick={() => tools.forEach(t => setEditPreference(t, ""))}>全部跟随默认</Button>
        </div>
    </details>;
}
