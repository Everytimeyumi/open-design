import { ImageCreationProvider } from "@/components/creation-image-dialog";
import { createModelChannel, useConfigStore, defaultConfig } from "@/stores/use-config-store";
import { createRoot } from "react-dom/client";
import { DesignTemplates } from "@/pages/assistants/design-templates";
import { MemoryRouter } from "react-router";
import { App } from "antd";
import { QueryClientProvider } from "@tanstack/react-query";
import { appQueryClient } from "@/lib/query-client";
import { useCanvasAssistant } from "@/pages/canvas/use-canvas-assistant";
import { CanvasAssistantSidebar } from "@/pages/canvas/canvas-assistant-sidebar";
import { hydrateModelConfig } from "@/services/model-config-repository";
import "@/pages/canvas/canvas-assistant-sidebar.css";

await hydrateModelConfig();
const mixed = location.search === "?mixed";
if (mixed) useConfigStore.getState().replaceConfig({ ...defaultConfig, imageModel: "scope::paint", assistantModel: "scope::chat",
    channels: [createModelChannel({ id: "scope", name: "ModelScope", apiKey: "fake-test-only", models: ["chat", "paint"],
        modelProfiles: [{ model: "chat", capability: "text", protocol: "chat-completion" },
            { model: "paint", capability: "image", protocol: "modelscope-image" }] })] });
const images = location.hash === "#refs" ? ["red", "blue"].map(id => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 2;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = id;
    ctx.fillRect(0, 0, 2, 2);
    return { id, nodeId: id, label: id, title: "生成结果", previewUrl: canvas.toDataURL(), kind: "image" as const, active: true };
}) : [];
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
        <ImageCreationProvider canvasId="approval-test" disabled={!mixed} manage={() => {}} insert={async () => true}
            submit={async (model, prompt) => { await fetch("/mock-submit", { method: "POST", body: JSON.stringify({ model, prompt }) }); }}>
        <CanvasAssistantSidebar onCodexInsert={mixed ? async () => true : undefined} assistant={assistant} canvasTitle="审批弹窗测试" dockable readOnly={false} selectedNodeIds={location.search === "?design" ? ["poster"] : []} references={images}
            onLocateNodes={(ids) => { (window as any).__located = ids; }}
            onRunProposal={(proposal) => {
                (window as any).__approvedProposal = proposal.proposalId;
                ((window as any).__approvedProposals ??= []).push(proposal.proposalId);
                assistant.markProposalHandled(proposal.proposalId);
            }}
            onOpenModelSettings={() => {}} />
        </ImageCreationProvider>
    </div></App>;
}
function Templates() {
    const roster = location.search === "?roster";
    const people = [
        ["od_creative", "创意总监"], ["od_graphic", "平面设计师"], ["od_copy", "文案设计师"],
    ].map(([id, name]) => ({ id, name, kind: "agent" as const, version: 1, revision: 0, enabled: true,
        conflict: false, inputs: "简报", prompt: "核对", example: "海报", candidateOps: [], unavailable: [] }));
    return <App><DesignTemplates refresh={async () => {}} profiles={[{
        id: "od_team_brand", name: "品牌设计团队", kind: "team", version: 1, revision: 2,
        ...(roster || location.search === "?preset" ? { private: roster, lead: "od_creative", slots: people.slice(0, 2)
            .map(({ id }) => ({ id, output: "稿件", boundary: "只读", skills: [] })) } : {}),
        changes: { name: "品牌设计团队" }, defaults: { name: "品牌原型" },
        enabled: true, unavailable: [], conflict: false, inputs: "LUMA", example: "杯身和海报",
        effectiveOps: ["canvas.get", "canvas.node.update"], candidateOps: ["canvas.get", "canvas.node.update"],
        modePreview: { canvas: ["canvas.get", "canvas.node.update"], plan: ["canvas.get"], read: ["canvas.get"], storyboard: ["canvas.get"] },
        prompt: "核对证据", stagePreview: {
            brief: { owner: "od_strategy", task: "核对简报", depends: [], required: [] },
            copy: { owner: "od_copy", task: "确定标语", depends: ["brief"], required: ["brief"] },
        },
    }, {
        id: "od_space", name: "空间设计", kind: "agent", category: "空间", version: 1, revision: 0,
        enabled: false, unavailable: ["od_space"], conflict: false, inputs: "面积", example: "展台",
        candidateOps: ["canvas.get"], effectiveOps: [], prompt: "核对尺寸",
    }, ...(roster || location.search === "?preset" ? people : [])]} /></App>;
}
createRoot(document.getElementById("root")!).render(<MemoryRouter><QueryClientProvider client={appQueryClient}>{location.pathname === "/templates" ? <Templates /> : <Harness />}</QueryClientProvider></MemoryRouter>);
