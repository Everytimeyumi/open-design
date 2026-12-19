import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { App } from "antd";
import { QueryClientProvider } from "@tanstack/react-query";
import { appQueryClient } from "@/lib/query-client";
import { useCanvasAssistant } from "@/pages/canvas/use-canvas-assistant";
import { CanvasAssistantSidebar } from "@/pages/canvas/canvas-assistant-sidebar";
import { hydrateModelConfig } from "@/services/model-config-repository";
import "@/pages/canvas/canvas-assistant-sidebar.css";

await hydrateModelConfig();
function Harness() {
    const assistant = useCanvasAssistant({ canvasId: "approval-test" });
    Object.assign(window, {
        approvalFixture: {
            // 确认弹窗后走真实的提案执行路径，这里只记录调用，不提交任何生成。
            run: (proposalId: string) => { (window as any).__approvedProposal = proposalId; },
            refresh: assistant.reloadHistory,
        },
    });
    return <App><div style={{ height: "100vh", display: "flex" }}>
        <CanvasAssistantSidebar assistant={assistant} canvasTitle="审批弹窗测试" dockable readOnly={false} selectedNodeIds={[]} references={[]}
            onLocateNodes={() => {}}
            onRunProposal={(proposal) => { (window as any).__approvedProposal = proposal.proposalId; }}
            onOpenModelSettings={() => {}} />
    </div></App>;
}
createRoot(document.getElementById("root")!).render(<MemoryRouter><QueryClientProvider client={appQueryClient}><Harness /></QueryClientProvider></MemoryRouter>);
