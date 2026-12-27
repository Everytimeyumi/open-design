import { useLayoutEffect, useRef, useState } from "react";
import { readDesignRun, type DesignRun } from "@/services/api/assistant-agents";
import type { CanvasAssistantController } from "./use-canvas-assistant";

type Mode = "step" | "balanced" | "auto";

/** 只由显式点击启动，不在挂载、恢复历史或重新联网时启动。服务端逐次复核来源回执和运行版本。 */
export function useDesignSequence(assistant: CanvasAssistantController) {
    const [mode, setMode] = useState<Mode>("step");
    const active = useRef<AbortController | null>(null);
    const [running, setRunning] = useState(false);
    const [stopping, setStopping] = useState(false);
    const [notice, setNotice] = useState("");
    const { canvasId, sessionId, agentId, open, send } = assistant;
    useLayoutEffect(() => {
        const stop = () => active.current?.abort();
        window.addEventListener("offline", stop);
        return () => { stop(); window.removeEventListener("offline", stop); };
    }, [agentId, canvasId, sessionId, open]);

    async function start(run: DesignRun) {
        if (active.current || !sessionId || mode === "step" || !run.canStartSequence || !navigator.onLine) return;
        const token = new AbortController();
        active.current = token;
        setNotice("");
        setRunning(true);
        setStopping(false);
        let snapshot = run;
        let previous = "";
        try {
            // 每次只允许推进本轮已有阶段，不扩大范围，不携带首轮用户选区。
            const limit = run.stages.filter(s => !s.historyOnly && !s.version).length;
            for (let i = 0; i < limit && !token.signal.aborted; i++) {
                const id = await send(previous ? "连续推进下一阶段" : "开始连续推进", [], [], {
                    agentId, designAction: { kind: "advance", runId: run.runId, revision: snapshot.revision, mode, value: previous },
                });
                if (!id || token.signal.aborted) break;
                const { run: updated } = await readDesignRun(canvasId, sessionId, agentId);
                if (!updated || updated.runId !== run.runId || updated.revision <= snapshot.revision ||
                    updated.state !== "ready" || updated.pendingAttempt || updated.manualPause || updated.invalidDraft ||
                    updated.continueFrom?.turnId !== id || updated.continueFrom.mode !== mode) break;
                snapshot = updated;
                previous = id;
            }
        } catch {
            setNotice("未能核对阶段回执，连续推进已停止。请刷新后再决定是否继续。");
        } finally {
            active.current = null;
            setRunning(false);
            setStopping(false);
            setMode("step");
        }
    }
    return { mode, setMode, running, stopping, notice, start,
        stop: () => { active.current?.abort(); setStopping(true); } };
}
