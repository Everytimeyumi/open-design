import { expect, test } from "bun:test";
import { targetAvailable, type MemberTarget } from "../src/pages/canvas/design-target";
import type { DesignRun } from "../src/services/api/assistant-agents";

const target: MemberTarget = { scope: "session-a", revision: 2, stage: "copy", ownerId: "writer", owner: "文案", kind: "consult" };
const run: DesignRun = { runId: "a", revision: 2, state: "ready",
    stages: [{ key: "copy", task: "写标语", owner: "文案", ownerId: "writer", ready: false }] };

test("旧会话、旧版本和被移除的成员不得回退成默认发送", () => {
    expect(targetAvailable(target, run, "session-a")).toBe(true);
    expect(targetAvailable(target, run, "session-b")).toBe(false);
    expect(targetAvailable(target, { ...run, revision: 3 }, "session-a")).toBe(false);
    expect(targetAvailable(target, { ...run, stages: [] }, "session-a")).toBe(false);
    expect(targetAvailable(target, { ...run, manualPause: true }, "session-a")).toBe(false);
    expect(targetAvailable({ ...target, kind: "assign" }, run, "session-a")).toBe(false);
});
