import { describe, expect, test } from "bun:test";

import { buildAssistantApprovals, dismissedApprovalKey, dismissedProposalKey } from "@/pages/canvas/use-canvas-assistant";
import { assistantOrderTargetLines, assistantProductionProposalParts, assistantProposalText } from "@/pages/canvas/canvas-assistant-copy";
import type { AssistantGenerationProposal, AssistantScriptProposal } from "@/services/api/agent-assistant";

const proposal = (id: string, overrides: Partial<AssistantGenerationProposal> = {}): AssistantGenerationProposal => ({
    proposalId: id,
    kind: "image",
    nodeIds: ["node-1"],
    model: "图片模型",
    modelKey: "channel::image",
    ...overrides,
});

const script = (id: string, overrides: Partial<AssistantScriptProposal> = {}): AssistantScriptProposal => ({
    proposalId: id,
    title: "整理素材",
    command: "ls",
    ...overrides,
} as AssistantScriptProposal);

describe("审批队列只收还需要用户确认的提案", () => {
    test("pending 提案按出现顺序入队，脚本提案排在生成提案之后", () => {
        const items = buildAssistantApprovals({
            canvasId: "canvas",
            sessionId: "session",
            turnId: "turn-1",
            proposals: [proposal("p1"), proposal("p2")],
            scriptProposals: [script("s1")],
        });
        expect(items.map(item => item.key)).toEqual([
            "canvas:session:turn-1:p1",
            "canvas:session:turn-1:p2",
            "canvas:session:turn-1:script:0",
        ]);
        expect(items.map(item => item.kind)).toEqual(["generation", "generation", "script"]);
    });

    test("已处理、已谢绝、已完成或没有目标的提案都不再入队", () => {
        const items = buildAssistantApprovals({
            canvasId: "canvas",
            sessionId: "session",
            turnId: "turn-1",
            proposals: [
                proposal("done", { status: "confirmed" }),
                proposal("no-target", { nodeIds: [] }),
                proposal("missing-id", { proposalId: "" }),
                proposal("keep"),
            ],
            scriptProposals: [script("s-done", { status: "completed" })],
            handled: new Set(["handled-one", dismissedProposalKey("skipped-one")]),
        });
        expect(items.map(item => item.proposal.proposalId)).toEqual(["keep"]);
    });

    test("已处理与已谢绝的提案不会重复入队", () => {
        const items = buildAssistantApprovals({
            canvasId: "canvas",
            sessionId: "session",
            turnId: "turn-1",
            proposals: [proposal("handled-one"), proposal("skipped-one"), proposal("dismissed-one")],
            handled: new Set(["handled-one", dismissedProposalKey("skipped-one"), dismissedApprovalKey("dismissed-one")]),
        });
        expect(items.map(item => item.proposal.proposalId)).toEqual([]);
    });

    test("取消只写 dismissed 键，不会把卡片标记成先不用", () => {
        expect(dismissedApprovalKey("p1")).toBe("p1:dismissed");
        expect(dismissedProposalKey("p1")).toBe("p1:skipped");
        expect(dismissedApprovalKey("p1")).not.toBe(dismissedProposalKey("p1"));
    });

    test("审批项带上画布与会话归属，切换画布不会串台", () => {
        const [item] = buildAssistantApprovals({
            canvasId: "canvas-a",
            sessionId: "session-a",
            turnId: "turn-1",
            proposals: [proposal("p1")],
        });
        expect(item.canvasId).toBe("canvas-a");
        expect(item.sessionId).toBe("session-a");
        expect(item.turnId).toBe("turn-1");
    });
});

describe("审批弹窗展示的是要生成什么，不含任何金额", () => {
    const audioProposal: AssistantGenerationProposal = {
        proposalId: "gp-audio",
        kind: "audio",
        nodeIds: ["voice"],
        model: "语音模型",
        modelKey: "channel::speech",
        production: {
            targets: [{
                nodeId: "voice",
                title: "中文旁白",
                kind: "audio",
                modelKey: "channel::speech",
                prompt: "把春天带回家。",
                parameters: { audioVoice: "female-tianmei", audioFormat: "mp3", audioSpeed: "1.1" },
                referenceNodeIds: [],
            }],
        },
    };

    test("音频方案展示音色、格式与语速", () => {
        const parts = assistantProductionProposalParts(audioProposal, true);
        const text = [parts?.header, ...(parts?.targetLines ?? []), parts?.footer].filter(Boolean).join("\n");
        expect(text).toContain("把春天带回家。");
        expect(text).toContain("female-tianmei");
        expect(text).toContain("mp3");
        expect(text).toContain("1.1");
    });

    test("弹窗用到的每一处文案都不出现费用字样", () => {
        const lines = [
            assistantProposalText(audioProposal, true),
            assistantProductionProposalParts(audioProposal, true)?.header ?? "",
            ...(assistantProductionProposalParts(audioProposal, true)?.targetLines ?? []),
            ...assistantOrderTargetLines(audioProposal),
        ];
        const joined = lines.join("\n");
        for (const word of ["费用", "价格", "计费", "付费", "扣费", "积分", "余额", "报价", "预估", "¥", "￥"]) {
            expect(joined).not.toContain(word);
        }
    });
});

import { groupTurnApprovals } from "@/pages/canvas/canvas-assistant-projection";

test("同轮生成只确认一次，重复编号去重，脚本保持独立", () => {
    const queue = buildAssistantApprovals({ canvasId: "a", sessionId: "s", turnId: "t",
        proposals: [proposal("one"), proposal("one"), proposal("two", { nodeIds: ["node-2"] })],
        scriptProposals: [script("other")] });
    const grouped = groupTurnApprovals(queue);
    expect(grouped.map(item => item.kind)).toEqual(["generation", "script"]);
    expect(grouped[0].batch?.map(p => p.proposalId)).toEqual(["one", "two"]);
    for (const patch of [{ turnId: "other" }, { canvasId: "other" }, { sessionId: "other" }]) {
        expect(groupTurnApprovals([queue[0], { ...queue[2], ...patch }])).toHaveLength(2);
    }
});
