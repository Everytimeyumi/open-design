import { CreationModelSelect } from "@/components/creation-model-select";
import { useEditPreference } from "@/services/creation-inventory";
import { maskEditPlan } from "@/services/codex-reference";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import { CanvasAssistantModelPicker } from "@/pages/canvas/canvas-assistant-model-picker";
import { AssistantImageCard, ImageCreationProvider, useImageCreation, useNodeImageTask } from "@/components/creation-image-dialog";
import { streamAgentChat } from "@/services/api/agent-assistant";
import { useConfigStore, createModelChannel, defaultConfig } from "@/stores/use-config-store";

useConfigStore.getState().replaceConfig({ ...defaultConfig, imageModel: "scope::paint", assistantModel: "scope::chat",
    channels: [createModelChannel({ id: "scope", name: "ModelScope", apiKey: "fake-test-only", models: ["chat", "paint"],
        modelProfiles: [{ model: "chat", capability: "text", protocol: "chat-completion" },
            { model: "paint", capability: "image", protocol: "modelscope-image" }] })] });

function Composer() {
    const [value, change] = useState("scope::chat");
    const [reply, show] = useState("");
    const task = useNodeImageTask();
    const [editMode, switchMode] = useState(false);
    const [selected, pick] = useState("scope::paint");
    const remembered = useEditPreference("mask");
    const open = useImageCreation();
    function edit(vision: boolean, light = false) {
        const canvas = document.createElement("canvas");
        canvas.width = 2;
        canvas.height = 1;
        const ctx = canvas.getContext("2d")!;
        ctx.fillRect(0, 0, 1, 1);
        const plan = maskEditPlan(canvas);
        ctx.fillStyle = "red";
        ctx.fillRect(0, 0, 2, 1);
        void task?.generate("codex:second", vision ? "reverse" : light ? "light" : "edit", "edit-node",
            { name: "test.png", id: "source", type: "image/png", dataUrl: canvas.toDataURL() },
            vision || light ? undefined : plan.compose, vision);
    }
    return <>
        <button onClick={() => switchMode(true)}>编辑选模</button>
        {editMode && <section data-model={selected} data-default={remembered}>
            <CreationModelSelect kind="image" compact tool="mask" value={selected} onChange={pick}
                requirements={{ capability: "image", input: { imageCount: 1, textCount: 1, audioCount: 0, videoCount: 0, characterCount: 0 } }} />
        </section>}
        <button onClick={() => edit(false, true)}>打光测试</button>
        <button onClick={() => edit(false)}>蒙版测试</button>
        <button onClick={() => edit(true)}>反推测试</button>
        <CanvasAssistantModelPicker busy={false} session={{ value, change, manage: () => {} }} />
        <button onClick={() => void streamAgentChat("canvas", "synthetic", { onTurnEnd: end => show(end.reply) },
            { agentId: "director", selectedModel: value })}>对话</button>
        <button onClick={() => open?.({ prompt: reply, chat: value })}>生图</button>
        <button onClick={() => void task?.generate("codex:demo", "node prompt", "node")}>节点生成</button>
        {task?.nodeId && <>{task.result}{task.actions}</>}
        <AssistantImageCard /><output>{reply}</output>
    </>;
}
createRoot(document.getElementById("app")!).render(<ImageCreationProvider canvasId="canvas" disabled={false}
    manage={() => {}} insert={async files => { document.body.dataset.inserted = files[0].type; return true; }} submit={async (model, prompt) => {
        await fetch("/api/mock-submit", { method: "POST", body: JSON.stringify({ model, prompt }) });
    }}><Composer /></ImageCreationProvider>);
