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
    const open = useImageCreation();
    return <>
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
