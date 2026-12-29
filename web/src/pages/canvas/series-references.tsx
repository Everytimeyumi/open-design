import { Checkbox, Image, Select } from "antd";
import { useEffect, useState } from "react";
import { dimensions, type AssetChoice, type Dimension, type Override } from "@/lib/canvas/creation-series";
import { resolveImageUrl } from "@/services/image-storage";

export function Thumbnail({ asset, large = false }: { asset: AssetChoice; large?: boolean }) {
    const [src, set] = useState("");
    const { storageKey, dataUrl } = asset.image;
    useEffect(() => {
        let active = true;
        void resolveImageUrl(storageKey, dataUrl, { renderable: true }).then(url => { if (active) set(url); }).catch(() => {});
        return () => { active = false; };
    }, [storageKey, dataUrl]);
    return <span className="inline-flex items-center gap-2 align-middle">
        {src && (large ? <Image src={src} width={160} alt={asset.name} /> : <img src={src} alt="" className="size-10 rounded object-cover" />)}
        <span>{asset.name} <small className="opacity-60">{asset.version}</small></span>
    </span>;
}

export type Setting = { role: Dimension; required: boolean; shared: boolean };

export function AssetList({ assets, change }: { assets: AssetChoice[]; change: (id: string, next: Setting) => void }) {
    return <div className="flex flex-col gap-2">
        <p>仅用于当前任务。勾选候选图参与智能筛选，必选图用于每一张。已连线的图片默认参与对应镜头。</p>
        {!assets.length && <p>画布还没有图片。请先导入或生成角色、场景等定稿图。</p>}
        {assets.map(a => {
            const { role, shared, required } = a;
            return <div key={a.id} className="flex flex-wrap items-center gap-3 border-b border-current/10 py-2">
                <div className="min-w-32 flex-1"><Thumbnail asset={a} /></div>
                <Select size="small" aria-label={a.name + "用途"} value={role} style={{ width: 100 }}
                    options={dimensions.map(value => ({ value }))} onChange={role => change(a.id, { role, shared: true, required })} />
                <Checkbox checked={shared} disabled={required} onChange={e => change(a.id, { role, required, shared: e.target.checked })}>候选</Checkbox>
                <Checkbox checked={required} onChange={e => change(a.id, { role, shared: shared || e.target.checked, required: e.target.checked })}>必选</Checkbox>
            </div>;
        })}
    </div>;
}

export function ReferenceList({ selected, omitted, override, change }: {
    selected: AssetChoice[]; omitted: AssetChoice[]; override: Override; change: (o: Override) => void;
}) {
    const row = (a: AssetChoice, index: number, checked: boolean) =>
        <Checkbox key={a.id} disabled={a.required} checked={checked} onChange={e => change({ ...override, [a.id]: e.target.checked })}>
            {checked && index + 1 + ". "}<Thumbnail asset={a} /> · {a.role}{a.required && " · 必选"}
        </Checkbox>;
    return <div className="flex flex-col items-start gap-2 p-2">
        {selected.map((a, index) => row(a, index, true))}
        {!!omitted.length && <><span className="opacity-60">未选 · {omitted.length}</span>{omitted.map((a, index) => row(a, index, false))}</>}
        <button type="button" className="cursor-pointer underline" onClick={() => change({})}>恢复推荐</button>
    </div>;
}
