import { describe, expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";

import { CanvasAssistantPlanConfirm } from "@/pages/canvas/canvas-assistant-plan-confirm";

describe("计划确认卡片", () => {
    test("展示待执行摘要与三个操作，确认入口是主按钮", () => {
        const html = renderToStaticMarkup(
            <CanvasAssistantPlanConfirm
                plan={{
                    goal: "",
                    items: [
                        { id: "1", title: "创建分镜节点", status: "todo" },
                        { id: "2", title: "准备参考素材", status: "done" },
                    ],
                    done: 1,
                    total: 2,
                    updatedAt: "2026-12-17T00:00:00Z",
                }}
                onCancel={() => {}}
                onAdjust={() => {}}
                onStart={() => {}}
            />,
        );
        expect(html).toContain('role="dialog"');
        expect(html).toContain("计划已就绪，开始执行吗？");
        expect(html).toContain("1 项待做");
        expect(html).toContain("1 个步骤：创建分镜节点");
        expect(html).toContain("暂不执行");
        expect(html).toContain("调整计划");
        expect(html).toContain("开始执行");
    });
});