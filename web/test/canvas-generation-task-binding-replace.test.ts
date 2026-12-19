import { expect, test } from "bun:test";

import { canvasGenerationTaskNodes } from "@/pages/canvas/canvas-generation-failure";
import type { GenerationTask } from "@/services/api/task-center";
import { CanvasNodeType, type CanvasNodeData } from "@/types/canvas";

function boundNode(): CanvasNodeData {
    return {
        id: "n1",
        title: "镜 1 首帧",
        type: CanvasNodeType.Image,
        position: { x: 0, y: 0 },
        width: 720,
        height: 405,
        metadata: {
            status: "success",
            taskId: "old-task",
            taskStatus: "succeeded",
            taskClientOperationId: "proposal:prop-old:node-n1",
            generationSubmissionState: "accepted",
            content: "/api/resources/old/file",
        },
    };
}

const newTask = { id: "new-task", type: "canvas_image", status: "queued", clientOperationId: "proposal:prop-new:node-n1" } as unknown as GenerationTask;

test("a node keeps its previous task binding when the replacement is not requested", () => {
    const [node] = canvasGenerationTaskNodes([boundNode()], "n1", newTask);
    expect(node.metadata?.taskId).toBe("old-task");
    expect(node.metadata?.taskStatus).toBe("succeeded");
});

test("a freshly created task replaces the previous binding when the caller asks for it", () => {
    const [node] = canvasGenerationTaskNodes([boundNode()], "n1", newTask, { replaceBinding: true });
    expect(node.metadata?.taskId).toBe("new-task");
    expect(node.metadata?.taskStatus).toBe("queued");
    expect(node.metadata?.taskClientOperationId).toBe("proposal:prop-new:node-n1");
    expect(node.metadata?.status).toBe("loading");
    // 旧结果先留着，等新任务落定后再被替换。
    expect(node.metadata?.content).toBe("/api/resources/old/file");
});

test("an upload-sourced node is never taken over by a generated task", () => {
    const uploaded: CanvasNodeData = {
        ...boundNode(),
        metadata: { ...boundNode().metadata, resultOrigin: "upload", taskId: "old-task" },
    };
    const [node] = canvasGenerationTaskNodes([uploaded], "n1", newTask, { replaceBinding: true });
    expect(node.metadata?.taskId).toBe("old-task");
});
