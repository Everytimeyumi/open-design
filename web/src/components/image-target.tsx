import { useState } from "react";
import { Button, InputNumber, Popover, Select } from "antd";

export const defaultTarget = { ratio: "自动", width: 1920, height: 1080 };
export type ImageTarget = typeof defaultTarget;

/** Codex 授权通道只接收文本和原图。尺寸是构图目标，不能保证输出像素。 */
export function targetPrompt(text: string, target: ImageTarget) {
    if (target.ratio === "自动") return text;
    const size = target.ratio === "自定义" ? target.width + "×" + target.height + " 像素" : target.ratio;
    return text.trim() + "\n目标画幅（宽×高）：" + size + "，请按此比例构图。";
}

export function ImageTargetPicker({ value, change }: { value: ImageTarget; change: (next: ImageTarget) => void }) {
    const [open, toggle] = useState(false);
    const custom = value.ratio === "自定义";
    return <Popover open={open} onOpenChange={toggle} trigger="click" title="目标画幅" content={<div className="grid gap-2" onKeyDown={e => e.stopPropagation()}>
        <Select aria-label="目标比例" value={value.ratio} onChange={ratio => { change({ ...value, ratio }); if (ratio !== "自定义") toggle(false); }}
            getPopupContainer={el => el.parentElement!}
            options={["自动", "1:1", "4:3", "3:4", "16:9", "9:16", "3:2", "2:3", "21:9", "自定义"].map(value => ({ value }))} />
        {custom && <div className="flex gap-2">{(["width", "height"] as const).map(key =>
            <InputNumber key={key} aria-label={key === "width" ? "目标宽度" : "目标高度"} min={1} max={65535} precision={0}
                value={value[key]} onChange={n => n && change({ ...value, [key]: n })} />)}</div>}
        {custom && <Button size="small" onClick={() => toggle(false)}>完成</Button>}
        <span className="text-xs">按提示词构图，实际尺寸以预览为准。</span>
    </div>}><Button size="small" type="text" aria-label="目标画幅">{custom ? value.width + "×" + value.height : "比例 · " + value.ratio}</Button></Popover>;
}
