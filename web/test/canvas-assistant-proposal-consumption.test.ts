import { expect, test } from "bun:test";

import type { GenerationTask } from "@/services/api/task-center";
import { consumeAssistantOrderTasks } from "@/pages/canvas/use-canvas-assistant-proposal";

test("confirmed assistant orders bind each task before applying its result", async () => {
    const calls: string[] = [];
    const tasks: GenerationTask[] = ["task-1", "task-2"].map(id => ({ id, status: "succeeded" }) as GenerationTask);
    await consumeAssistantOrderTasks({
        nodeIds: ["n1", "n2"],
        taskIds: ["task-1", "task-2"],
        queryTask: async id => {
            calls.push(`query:${id}`);
            return tasks.find(task => task.id === id)!;
        },
        bindTask: (nodeId, task) => calls.push(`bind:${nodeId}:${task.id}`),
        applyResult: async (nodeId, task) => { calls.push(`apply:${nodeId}:${task.id}`); },
    });
    expect(calls).toEqual([
        "query:task-1", "bind:n1:task-1", "apply:n1:task-1",
        "query:task-2", "bind:n2:task-2", "apply:n2:task-2",
    ]);
});

test("confirmed assistant orders bind the freshly created task over the previous binding", async () => {
    const calls: string[] = [];
    const tasks: GenerationTask[] = ["task-2"].map(id => ({ id, status: "succeeded" }) as GenerationTask);
    await consumeAssistantOrderTasks({
        nodeIds: ["n1"],
        taskIds: ["task-2"],
        queryTask: async id => {
            calls.push(`query:${id}`);
            return tasks.find(task => task.id === id)!;
        },
        bindTask: (nodeId, task, binding) => calls.push(`bind:${nodeId}:${task.id}:replace=${Boolean(binding?.replaceBinding)}`),
        applyResult: async (nodeId, task) => { calls.push(`apply:${nodeId}:${task.id}`); },
    });
    expect(calls).toEqual(["query:task-2", "bind:n1:task-2:replace=true", "apply:n1:task-2"]);
});

test("tasks still queued are subscribed and written back once they settle", async () => {
    const calls: string[] = [];
    const listeners = new Map<string, (task: GenerationTask) => void>();
    const unsubscribe = () => { calls.push("unsubscribe"); };
    await consumeAssistantOrderTasks({
        nodeIds: ["n1"],
        taskIds: ["task-1"],
        queryTask: async id => {
            calls.push(`query:${id}`);
            return { id, status: "queued" } as GenerationTask;
        },
        bindTask: (nodeId, task) => calls.push(`bind:${nodeId}:${task.id}`),
        applyResult: async (nodeId, task) => { calls.push(`apply:${nodeId}:${task.id}`); },
        subscribeTasks: (ids, listener) => {
            calls.push(`subscribe:${ids.join(",")}`);
            for (const id of ids) listeners.set(id, listener);
            return unsubscribe;
        },
    });
    // 任务还没落定，不能提前写回结果，也不能凭空结束订阅。
    expect(calls).toEqual(["query:task-1", "bind:n1:task-1", "subscribe:task-1"]);

    listeners.get("task-1")!({ id: "task-1", status: "running" } as GenerationTask);
    expect(calls).toEqual(["query:task-1", "bind:n1:task-1", "subscribe:task-1"]);

    listeners.get("task-1")!({ id: "task-1", status: "succeeded" } as GenerationTask);
    await Promise.resolve();
    expect(calls).toEqual([
        "query:task-1", "bind:n1:task-1", "subscribe:task-1",
        "apply:n1:task-1", "unsubscribe",
    ]);
});

test("failed subscribed tasks bind their failure state instead of staying queued", async () => {
    const calls: string[] = [];
    let listener: ((task: GenerationTask) => void) | undefined;
    await consumeAssistantOrderTasks({
        nodeIds: ["n1"],
        taskIds: ["task-1"],
        queryTask: async id => ({ id, status: "queued" } as GenerationTask),
        bindTask: (nodeId, task) => calls.push(`bind:${nodeId}:${task.status}`),
        applyResult: async (nodeId, task) => { calls.push(`apply:${nodeId}:${task.id}`); },
        subscribeTasks: (_ids, next) => {
            listener = next;
            return () => calls.push("unsubscribe");
        },
    });
    listener!({ id: "task-1", status: "failed", error: "余额不足" } as GenerationTask);
    await Promise.resolve();
    expect(calls).toEqual(["bind:n1:queued", "bind:n1:failed", "unsubscribe"]);
});
