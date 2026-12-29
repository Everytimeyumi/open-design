import { useEffect, useState } from "react";
import { ChevronDown, CircleAlert, Check } from "lucide-react";
import { scopedLocalStorage } from "@/lib/user-scope";
import "./canvas-assistant-activity.css";

const tips = [
    "用 @ 引用画布素材，告诉助手每张图的用途。",
    "选中画布节点后，可以让助手只调整选中的内容。",
    "用「/plan」先整理步骤，再决定是否执行。",
];
const seriesTips = [
    "在「系列创作」中把主角设为必选图，让不同镜头沿用同一形象。",
    "先试做一两个镜头，确认风格后再补齐其余分镜。",
    "想比较不同造型？在「系列创作」中选择「自由探索」。",
];
const tipKey = "canvas.assistant.hide-wait-tips";

type Props = {
    label: string;
    series: boolean;
    history?: string[];
    lastEvent?: number;
    warning?: string;
    onCheck?: () => void;
};

/** 时间只决定是否显示辅助提示，进度文字始终来自当前活动。 */
export function AssistantActivity({ label, series, history, lastEvent, warning, onCheck }: Props) {
    const [start] = useState(Date.now);
    const [now, tick] = useState(Date.now);
    const [hidden, hide] = useState(() => scopedLocalStorage.getItem(tipKey) === "1");
    const [expanded, expand] = useState(false);
    useEffect(() => {
        if (warning) return;
        const timer = window.setInterval(() => tick(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [warning]);
    const elapsed = Math.floor((now - start) / 1000);
    const quiet = lastEvent !== undefined && now - lastEvent >= 30000;
    const options = series ? [...seriesTips, ...tips] : tips;
    const tip = options[Math.floor((elapsed - 4) / 10) % options.length];
    return <div className="canvas-activity">
        <div className="canvas-activity-line">
            {warning ? <CircleAlert size={15} aria-hidden /> :
                <span className="canvas-activity-grid" aria-hidden>{Array.from({ length: 16 }, (_, i) =>
                    <i key={i} style={{ animationDelay: ((i % 4) + Math.floor(i / 4)) * 110 - 1100 + "ms" }} />)}</span>}
            {warning ? <span role="alert">{warning}</span> :
                <span className="canvas-assistant-working-text" role="status">{label}</span>}
            {!warning && elapsed > 0 && <time aria-hidden>{elapsed} 秒</time>}
        </div>
        {!!history?.length && <>
            <button type="button" aria-expanded={expanded} className="canvas-activity-toggle" onClick={() => expand(!expanded)}>
                已完成 {history.length} 项操作 <ChevronDown size={13} aria-hidden />
            </button>
            {expanded && <ol>{history.map((item, i) => <li key={i}><Check size={13} aria-hidden />{item}</li>)}</ol>}
        </>}
        {quiet && !warning && <div className="canvas-activity-note">已超过 30 秒没有新进度，任务可能仍在执行。</div>}
        {(warning || quiet) && onCheck && <button type="button" className="canvas-activity-check" onClick={onCheck}>核对最新状态</button>}
        {!warning && !quiet && !hidden && elapsed >= 4 && <div className="canvas-activity-tip">
            <span key={tip}>{tip}</span>
            <button type="button" onClick={() => { scopedLocalStorage.setItem(tipKey, "1"); hide(true); }}>不再显示</button>
        </div>}
    </div>;
}
