import { useLayoutEffect, useRef, useState } from "react";
import { readDesignRun, type DesignRun } from "@/services/api/assistant-agents";
import type { CanvasAssistantController } from "./use-canvas-assistant";

type Mode = "step" | "balanced" | "auto";
type Send = CanvasAssistantController["send"];

/** 只有用户发送新简报或点击连续推进才能启动。界面不从历史记录、重连或重新挂载恢复调度。 */
export function useDesignSequence(assistant: CanvasAssistantController) {
    const [mode, setMode] = useState<Mode>("step");
    const [automatic, setAutomatic] = useState(true);
    const active = useRef<AbortController | null>(null);
    const [advancing, setAdvancing] = useState(false);
    const [running, setRunning] = useState(false);
    const [stopping, setStopping] = useState(false);
    const [notice, setNotice] = useState("");
    const { canvasId, sessionId, agentId, open, send, permissionMode } = assistant;
    const session = useRef(sessionId);
    useLayoutEffect(() => {
        // 首次发送会创建会话。已有会话的任何切换都必须停止。
        if (session.current && session.current !== sessionId) active.current?.abort();
        session.current = sessionId;
    }, [sessionId]);
    useLayoutEffect(() => {
        const stop = () => active.current?.abort();
        window.addEventListener("offline", stop);
        return () => { stop(); window.removeEventListener("offline", stop); };
    }, [agentId, canvasId, open, permissionMode]);

    async function drive(initial?: DesignRun, brief?: Parameters<Send>) {
        if (active.current) return;
        const policy = brief ? "creative" : mode;
        if (policy === "step" || (!brief && (!sessionId || !initial?.canStartSequence || !navigator.onLine))) return;
        const token = new AbortController();
        active.current = token;
        setNotice("");
        setRunning(true);
        setStopping(false);
        try {
            let snapshot = initial;
            let previous = "";
            if (brief) {
                const id = await send(...brief);
                if (!id || token.signal.aborted || !session.current) return;
                const { run } = await readDesignRun(canvasId, session.current, agentId);
                if (!run || run.runId !== id || run.continueFrom?.turnId !== id || run.continueFrom.mode !== policy) return;
                snapshot = run;
                previous = id;
            }
            if (!snapshot || !session.current) return;
            const bound = session.current;
            const runId = snapshot.runId;
            // 草稿阶段只读。交付后最多再给负责人一次处理原简报的机会，不重复发送附件或技能。
            const limit = snapshot.stages.filter(s => !s.historyOnly && !s.version).length + (brief ? 1 : 0);
            for (let i = 0; i < limit && !token.signal.aborted && navigator.onLine; i++) {
                const delivery = policy === "creative" && snapshot.state === "done";
                if (session.current !== bound || (!delivery && snapshot.state !== "ready") ||
                    snapshot.pendingAttempt || snapshot.manualPause || snapshot.invalidDraft) break;
                setAdvancing(true);
                const id = await send(delivery ? "按原始简报处理本次交付" : previous ? "连续推进下一阶段" : "开始连续推进",
                    delivery && brief ? brief[1] : [], [], {
                        agentId, permissionMode, designAction: { kind: "advance", runId, revision: snapshot.revision, mode: policy, value: previous },
                    });
                if (!id || delivery || token.signal.aborted) break;
                const { run: updated } = await readDesignRun(canvasId, bound, agentId);
                if (!updated || updated.runId !== runId || updated.revision <= snapshot.revision ||
                    updated.continueFrom?.turnId !== id || updated.continueFrom.mode !== policy) break;
                snapshot = updated;
                previous = id;
            }
        } catch {
            setNotice("未能核对阶段回执，连续推进已停止。请刷新后再决定是否继续。");
        } finally {
            active.current = null;
            setAdvancing(false);
            setRunning(false);
            setStopping(false);
            setMode("step");
        }
    }
    return { mode, setMode, automatic, setAutomatic, running, advancing, stopping, notice,
        start: (run: DesignRun) => drive(run),
        startBrief: (...args: Parameters<Send>) => drive(undefined, args),
        stop: () => { active.current?.abort(); setStopping(true); } };
}
