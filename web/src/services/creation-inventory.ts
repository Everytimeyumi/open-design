import { useEffect, useSyncExternalStore } from "react";
import type { Inventory, CreationKind } from "@/lib/creation-models";
import { getActiveUserScope } from "@/lib/user-scope";
import { withAssistantUiSession } from "./api/agent-assistant";
import { ApiError, http } from "./api/request";

/** 目录仅驻留内存。并发入口共用一次请求，登录态切换后丢弃迟到响应。 */
export function isCodexHost({ protocol, hostname }: Pick<Location, "protocol" | "hostname">) {
    if (protocol === "opendesign:") return hostname === "app";
    return protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
}

type Snapshot = { inventory?: Inventory; loading?: boolean; error?: string };
const empty: Snapshot = {};
let state = empty;
let epoch = 0;
let refreshed = 0;
const subscribers = new Set<() => void>();
const subscribe = (fn: () => void) => { subscribers.add(fn); return () => { subscribers.delete(fn); }; };
function publish(next: Snapshot) {
    state = next;
    subscribers.forEach(fn => fn());
}

export function invalidateInventory() {
    epoch++;
    refreshed = 0;
    publish(empty);
}

export async function refreshInventory(force = true) {
    if (typeof window === "undefined" || !isCodexHost(window.location) || state.loading || (!force && Date.now() - refreshed < 60000)) return;
    const id = ++epoch;
    publish({ ...state, loading: true });
    try {
        const inventory = await withAssistantUiSession(config => http.post<Inventory>("/assistant/codex/inventory", {}, config), 30000);
        if (id !== epoch) return;
        if (typeof inventory.connected !== "boolean" || (inventory.connected && !Array.isArray(inventory.models))) throw new Error();
        publish({ inventory });
    } catch (err) {
        if (id !== epoch) return;
        const error = err instanceof ApiError && err.status === 404 ? "当前后端没有模型目录接口，请更新或重启后端"
            : err instanceof ApiError && err.reason === "account_busy" ? "Codex 正忙，请在本轮结束后刷新"
            : "Codex 目录查询失败，请检查连接并刷新";
        publish({ error });
    } finally {
        if (id === epoch) refreshed = Date.now();
    }
}

export function useInventory(enabled = true) {
    const snapshot = useSyncExternalStore(subscribe, () => state, () => empty);
    useEffect(() => {
        if (!enabled) return;
        void refreshInventory(false);
        const refresh = () => void refreshInventory(false);
        window.addEventListener("focus", refresh);
        return () => window.removeEventListener("focus", refresh);
    }, [enabled]);
    return snapshot;
}

// 本机授权偏好与 API 渠道配置隔离，防止通用渠道归一化误替换失效的授权选择。
function key(kind: CreationKind) { return "opendesign.creation.codex." + getActiveUserScope() + "." + kind; }
export function useCodexDefault(kind: CreationKind) {
    return useSyncExternalStore(subscribe, () => {
        try { return localStorage.getItem(key(kind)) || ""; } catch { return ""; }
    }, () => "");
}
export function setCodexDefault(kind: CreationKind, value: string) {
    localStorage.setItem(key(kind), value);
    subscribers.forEach(fn => fn());
}
