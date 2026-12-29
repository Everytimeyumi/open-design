import { App } from "antd";
import { useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { useSeries } from "@/components/series-entry";
import { SeriesProvider } from "@/pages/canvas/creation-series";
import { setCodexDefault } from "@/services/creation-inventory";
import { CanvasNodeType, type CanvasNodeData } from "@/types/canvas";

setCodexDefault("image", "codex:test");
const source = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
const nodes: CanvasNodeData[] = Array.from({ length: 10 }, (_, i) => ({
    id: "item" + i, type: CanvasNodeType.Image, width: 250, height: 250, position: { x: 0, y: i * 300 },
    title: i < 8 ? "镜头" + (i + 1) : i === 8 ? "小猫" : "客厅",
    metadata: i < 8 ? { prompt: "动画 " + i } : { content: source },
}));
const connections = nodes.slice(0, 8).flatMap(n => [{ id: "script" + n.id, fromNodeId: "script", toNodeId: n.id, relation: "storyboard-output" as const },
    ...nodes.slice(8).map(a => ({
    id: a.id + n.id, fromNodeId: a.id, toNodeId: n.id,
}))]);
function Launcher() {
    const series = useSeries();
    return <button onClick={() => series?.open()}>打开面板</button>;
}
function Harness() {
    const [items, set] = useState(nodes);
    const nodesRef = useRef(nodes);
    const [here, visit] = useState(true);
    return <App><button onClick={() => visit(!here)}>{here ? "离开画布" : "返回画布"}</button>
        {here && <SeriesProvider projectId="project" actor="custom" selected={new Set()} disabled={false}
        nodes={items} connections={connections} dest={{ nodesRef, writable: () => true, view: () => "", locate: () => {},
            setNodes: list => { nodesRef.current = list; set(list); } }}>
        <Launcher /><output>{items.filter(n => n.metadata?.seriesResult).length}</output>
    </SeriesProvider>}</App>;
}
createRoot(document.getElementById("app")!).render(<Harness />);
