import { describe, expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { CanvasAssistantComposer } from "@/pages/canvas/canvas-assistant-composer";

function render(value: string) {
    return renderToStaticMarkup(
        <QueryClientProvider client={new QueryClient()}>
            <CanvasAssistantComposer
                value={value}
                onChange={() => {}}
                onSend={() => {}}
                onStop={() => {}}
                streaming={false}
                disabled={false}
                references={[]}
                selectedCount={0}
                selectionAttached={false}
                onDetachSelection={() => {}}
            />
        </QueryClientProvider>,
    );
}

/** `/plan` 只对下一条消息生效：输入框里带命令时显示计划模型，只写命令时不能发空消息。 */
describe("输入框的计划模式提示", () => {
    test("以 /plan 开头时显示计划模型", () => {
        expect(render("/plan 拆分三个镜头")).toContain("计划模型");
    });

    test("普通消息不显示计划模型", () => {
        expect(render("拆分三个镜头")).not.toContain("计划模型");
    });

    test("只写命令时提示补内容，并禁用发送", () => {
        const html = render("/plan");
        expect(html).toContain("在 /plan 后面写上要规划的内容。");
        expect(html).toContain("canvas-assistant-plan-hint");
        expect(html).toContain("canvas-assistant-plan-model");
        expect(html).toMatch(/class="[^"]*canvas-assistant-send[^"]*"[^>]*disabled=""/);
    });
});
