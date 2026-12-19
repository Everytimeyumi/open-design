import assert from "node:assert/strict";
import test, { describe } from "node:test";

import { pruneFailedImageBatchChildren } from "./canvas-image-batch-retry";
import { CanvasNodeType, type CanvasConnection, type CanvasNodeData } from "@/types/canvas";

function imageNode(id: string, metadata: CanvasNodeData["metadata"]): CanvasNodeData {
    return { id, type: CanvasNodeType.Image, title: id, position: { x: 0, y: 0 }, width: 320, height: 320, metadata };
}

function batch() {
    const root = imageNode("root", {
        status: "success",
        content: "https://example.com/ok.png",
        isBatchRoot: true,
        batchChildIds: ["child-ok", "child-failed", "child-pending"],
        batchFailedCount: 1,
        primaryImageId: "child-ok",
    });
    const nodes = [
        root,
        imageNode("child-ok", { status: "success", content: "https://example.com/ok.png", batchRootId: "root" }),
        imageNode("child-failed", {
            status: "error",
            batchRootId: "root",
            errorDetails: "生成轮询超时",
            taskOutcome: { phase: "failed", regenerate: "allowed", reason: "task_failed" },
        }),
        imageNode("child-pending", {
            status: "error",
            batchRootId: "root",
            errorDetails: "已停止等待，任务已保留，请继续查询原任务",
            taskOutcome: { phase: "retrievable", regenerate: "blocked", reason: "delivery_pending" },
        }),
    ];
    const connections: CanvasConnection[] = [
        { id: "c1", fromNodeId: "root", toNodeId: "child-ok" },
        { id: "c2", fromNodeId: "root", toNodeId: "child-failed" },
        { id: "c3", fromNodeId: "root", toNodeId: "child-pending" },
    ];
    return { nodes, connections };
}

describe("pruneFailedImageBatchChildren", () => {
    test("移除确定失败且无结果可取回的子节点，保留可取回与已成功的子节点", () => {
        const { nodes, connections } = batch();
        const pruned = pruneFailedImageBatchChildren("root", ["child-ok", "child-failed", "child-pending"], nodes, connections);

        assert.deepEqual(pruned.removedIds, ["child-failed"]);
        assert.ok(!pruned.nodes.some((node) => node.id === "child-failed"));
        assert.ok(pruned.nodes.some((node) => node.id === "child-pending"), "结果仍可取回的子节点必须保留");
        assert.ok(pruned.nodes.some((node) => node.id === "child-ok"));
        assert.deepEqual(pruned.connections.map((connection) => connection.id), ["c1", "c3"]);

        const root = pruned.nodes.find((node) => node.id === "root")!;
        assert.deepEqual(root.metadata?.batchChildIds, ["child-ok", "child-pending"]);
        assert.equal(root.metadata?.isBatchRoot, true);
        assert.equal(root.metadata?.batchFailedCount, 1);
    });

    test("移除后只剩一个子节点时收起重批结构，并解除剩余子节点的批次归属", () => {
        const nodes = [
            imageNode("root", { status: "success", content: "https://example.com/ok.png", isBatchRoot: true, batchChildIds: ["child-ok", "child-failed"], batchFailedCount: 1, primaryImageId: "child-ok" }),
            imageNode("child-ok", { status: "success", content: "https://example.com/ok.png", batchRootId: "root" }),
            imageNode("child-failed", { status: "error", batchRootId: "root", errorDetails: "生成轮询超时", taskOutcome: { phase: "failed", regenerate: "allowed", reason: "task_failed" } }),
        ];
        const pruned = pruneFailedImageBatchChildren("root", ["child-ok", "child-failed"], nodes, []);
        assert.deepEqual(pruned.removedIds, ["child-failed"]);
        const root = pruned.nodes.find((node) => node.id === "root")!;
        assert.equal(root.metadata?.batchChildIds, undefined);
        assert.equal(root.metadata?.isBatchRoot, undefined);
        assert.equal(root.metadata?.batchFailedCount, undefined);
        assert.equal(root.metadata?.primaryImageId, undefined);
        assert.equal(root.metadata?.content, "https://example.com/ok.png");
        const kept = pruned.nodes.find((node) => node.id === "child-ok")!;
        assert.equal(kept.metadata?.batchRootId, undefined);
    });

    test("全部子节点都确定失败时全部移除，根节点不再残留批次字段", () => {
        const nodes = [
            imageNode("root", { status: "error", isBatchRoot: true, batchChildIds: ["a", "b"], batchFailedCount: 2 }),
            imageNode("a", { status: "error", batchRootId: "root", errorDetails: "生成失败", taskOutcome: { phase: "failed", regenerate: "allowed", reason: "task_failed" } }),
            imageNode("b", { status: "error", batchRootId: "root", errorDetails: "生成失败", taskOutcome: { phase: "failed", regenerate: "allowed", reason: "not_charged" } }),
        ];
        const pruned = pruneFailedImageBatchChildren("root", ["a", "b"], nodes, []);
        assert.deepEqual(pruned.removedIds.sort(), ["a", "b"]);
        const root = pruned.nodes.find((node) => node.id === "root")!;
        assert.equal(root.metadata?.batchChildIds, undefined);
        assert.equal(root.metadata?.batchFailedCount, undefined);
        assert.equal(root.metadata?.status, "error");
    });

    test("有内容、仍在生成或正在核对的子节点一律不移除", () => {
        const nodes = [
            imageNode("root", { status: "loading", isBatchRoot: true, batchChildIds: ["with-content", "loading", "reconciling", "no-outcome-running"] }),
            imageNode("with-content", { status: "error", batchRootId: "root", content: "https://example.com/a.png", taskOutcome: { phase: "failed", regenerate: "allowed", reason: "task_failed" } }),
            imageNode("loading", { status: "loading", batchRootId: "root" }),
            imageNode("reconciling", {
                status: "error",
                batchRootId: "root",
                taskOutcome: { phase: "failed", regenerate: "blocked", reason: "settlement_pending" },
            }),
            // 没有明确 outcome、且后端任务还没终态失败：结果可能还能取回，不能移除。
            imageNode("no-outcome-running", { status: "error", batchRootId: "root", errorDetails: "网络异常", taskId: "task-1", taskStatus: "running" }),
        ];
        const pruned = pruneFailedImageBatchChildren("root", ["with-content", "loading", "reconciling", "no-outcome-running"], nodes, []);
        assert.deepEqual(pruned.removedIds, []);
        assert.equal(pruned.nodes.length, 5);
    });

    test("没有明确 outcome 但后端任务已终态失败时可以移除", () => {
        const nodes = [
            imageNode("root", { status: "error", isBatchRoot: true, batchChildIds: ["a", "b"], batchFailedCount: 1 }),
            imageNode("a", { status: "error", batchRootId: "root", errorDetails: "生成轮询超时", taskId: "task-a", taskStatus: "failed" }),
            imageNode("b", { status: "success", batchRootId: "root", content: "https://example.com/b.png" }),
        ];
        const pruned = pruneFailedImageBatchChildren("root", ["a", "b"], nodes, []);
        assert.deepEqual(pruned.removedIds, ["a"]);
    });
});
