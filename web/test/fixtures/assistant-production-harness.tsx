import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { useEffect, useRef, useState } from "react";
import { App } from "antd";
import { QueryClientProvider } from "@tanstack/react-query";
import { appQueryClient } from "@/lib/query-client";
import { useCanvasAssistant } from "@/pages/canvas/use-canvas-assistant";
import { useCanvasAssistantContinuation } from "@/pages/canvas/use-canvas-assistant-continuation";
import { useCanvasAssistantProposal } from "@/pages/canvas/use-canvas-assistant-proposal";
import { CanvasAssistantSidebar } from "@/pages/canvas/canvas-assistant-sidebar";
import { useCanvasStore } from "@/stores/canvas/use-canvas-store";
import { openLocalCanvasProjectFromBackend } from "@/services/local-workspace-repository";
import { getModelConfigPersistenceState } from "@/services/model-config-repository";
import { readAssistantProposalSourceState, readPersistedAssistantProposalSource } from "@/pages/canvas/canvas-assistant-proposal-source";
import { hydrateModelConfig } from "@/services/model-config-repository";
import { localWorkspaceConfig } from "@/lib/user-session";
import { normalizeConfigSnapshot, useConfigStore } from "@/stores/use-config-store";
import { CanvasNodeType, type CanvasConnection, type CanvasNodeData } from "@/types/canvas";
import { readAssistantInputDraft } from "@/services/assistant-attachments";

const hydratedConfig = await hydrateModelConfig();
if (!hydratedConfig.supersededByLocalEdit) {
    useConfigStore.getState().replaceConfig(localWorkspaceConfig(normalizeConfigSnapshot({ config: hydratedConfig.config }).config));
}
const realProduction = Boolean((window as any).__productionNodeId);
if (realProduction) {
    await useCanvasStore.persist.rehydrate();
    await openLocalCanvasProjectFromBackend("production-test");
}
function Harness() {
    const [visible, setVisible] = useState(true);
    const nodeId = (window as any).__productionNodeId || "result";
    const assistant = useCanvasAssistant({ canvasId: "production-test" });
    const assistantRef = useRef(assistant); assistantRef.current = assistant;
    const loadedNodes = useCanvasStore.getState().projects.find(project => project.id === "production-test")?.nodes;
    const [nodes, setNodes] = useState<CanvasNodeData[]>(loadedNodes || [{ id: nodeId, type: CanvasNodeType.Image, title: "雨夜街角首帧", position: { x: 0, y: 0 }, width: 100, height: 100,
        metadata: { taskId: "task", taskClientOperationId: "proposal:p1:source", taskStatus: "running", status: "loading" } }]);
    const nodesRef = useRef(nodes); nodesRef.current = nodes;
    const connectionsRef = useRef<CanvasConnection[]>([]);
    const continuation = useCanvasAssistantContinuation(assistant, realProduction);
    const proposal = useCanvasAssistantProposal({
        projectId: "production-test", addedSkills: [], nodesRef, connectionsRef,
        handledProposals: assistant.handledProposals, markProposalHandled: assistant.markProposalHandled,
        continuationSessionId: realProduction ? assistant.sessionId : undefined, continuePlan: realProduction,
        onContinuationArmed: realProduction ? continuation.refresh : undefined,
        handleGenerateNode: async () => ({}),
        bindGenerationTask: () => {}, applyGenerationTaskResult: async () => {},
    });
    useEffect(() => {
        assistant.markProposalHandled("p1");
        Object.assign(window, { productionFixture: {
            finish: () => setNodes(current => current.map(node => ({ ...node, metadata: { ...node.metadata, taskStatus: "succeeded", status: "success", storageKey: "resource:fixture" } }))),
            refresh: () => assistant.reloadHistory(),
            draft: () => readAssistantInputDraft("production-test"),
            debug: async () => ({
                proposalSources: assistantRef.current.turns.flatMap(turn => turn.proposals.map(proposal => proposal.source)),
                current: readAssistantProposalSourceState("production-test", nodesRef.current, connectionsRef.current, []),
                persisted: await readPersistedAssistantProposalSource("production-test"),
                persistence: getModelConfigPersistenceState(),
            }),
            show: (next: boolean) => setVisible(next),
        } });
    }, []);
    return <App><div style={{ height: "100vh", display: "flex", justifyContent: "flex-end" }}>
        {visible ? <CanvasAssistantSidebar assistant={assistant} continuation={continuation} nodes={nodes} canvasTitle="双镜头创作验收（测试数据）" dockable readOnly={false} selectedNodeIds={realProduction ? [nodeId] : ["original"]} references={[]}
            proposalFeedback={proposal.assistantProposalFeedback} runningProposalIds={proposal.runningProposalIds}
            onLocateNodes={() => {}} onRunProposal={realProduction ? proposal.runAssistantProposal : () => {}} onOpenModelSettings={() => {}} /> : null}
    </div></App>;
}
createRoot(document.getElementById("root")!).render(<MemoryRouter><QueryClientProvider client={appQueryClient}><Harness /></QueryClientProvider></MemoryRouter>);
