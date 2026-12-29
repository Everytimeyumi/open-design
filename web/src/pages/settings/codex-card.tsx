import { invalidateInventory, refreshInventory } from "@/services/creation-inventory";
export { isCodexHost } from "@/services/creation-inventory";
import { CodexInventory } from "./codex-inventory";
import { Button } from "antd";
import { ExternalLink, Terminal } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { withAssistantUiSession } from "@/services/api/agent-assistant";
import { ApiError, http } from "@/services/api/request";

const deviceURL = "https://auth.openai.com/codex/device";

const labels = {
    checking: "正在检查本机 Codex…",
    disconnected: "在本机独立登录，桌面和浏览器共用连接。",
    pending: "等待本机确认登录。已在 OpenAI 完成授权？无需再次输入，系统会自动检查。",
    busy: "另一个窗口正在连接。若原窗口已关闭，可取消后重新登录。",
    connected: "已连接。可在创作助手和画布选择模型，使用前检查套餐额度。",
    unsaved: "OpenAI 已确认授权，但本机未能读取登录凭据。请检查系统凭据库后重试。",
    expired: "设备码已过期，请重新登录。",
    exchange_failed: "Codex 交换授权令牌失败，本机尚未连接。请检查网络和账号授权状态。",
    storage_failed: "Codex 无法保存登录凭据。请检查系统钥匙串或凭据库的访问权限。",
    failed: "Codex 未完成本机登录，尚未取得具体失败原因。",
    unavailable: "连接失败，请检查本机 Codex、凭据库和后端服务。",
    missing: "找不到本机 Codex，请安装官方客户端后重试。",
    unsafe: "无法确认账号隔离，已停止连接。请检查专用目录。",
};
type State = keyof typeof labels;
type Action = "start" | "cancel" | "status" | "logout";
type LoginData = { state: State; userCode?: string };

/** 仅发起授权的窗口持有一次性设备码。禁止从状态接口读取或在浏览器存储。 */
export function updateChallenge(previous: string, action: Action, data: LoginData) {
    if (data.state !== "pending") return "";
    return action === "start" ? data.userCode || "" : previous;
}

export function CodexCard() {
    const [state, setState] = useState<State>("checking");
    const [code, setCode] = useState("");
    const [busy, setBusy] = useState(false);
    const queuedCancel = useRef(false);
    const active = useRef(false);
    const pending = state === "pending";
    const retry = state === "unavailable" || state === "unsafe" || state === "missing";

    async function request(action: Action) {
        if (active.current) {
            if (action === "cancel") queuedCancel.current = true;
            return;
        }
        active.current = true;
        if (action !== "status") setBusy(true);
        try {
            const result = await withAssistantUiSession((config) =>
                http.post<LoginData>("/assistant/codex/" + action, {}, config), 30000);
            if (!Object.hasOwn(labels, result.state)) throw new Error("未知的 Codex 状态");
            if (result.state !== "connected") invalidateInventory();
            else if (state !== "connected") void refreshInventory();
            setState(result.state);
            setCode(previous => updateChallenge(previous, action, result));
        } catch (err) {
            invalidateInventory();
            const reason = err instanceof ApiError ? err.reason : "";
            setState(reason === "codex_missing" ? "missing" : reason === "unsafe_home" ? "unsafe" : "unavailable");
            setCode("");
        } finally {
            active.current = false;
            setBusy(false);
            if (queuedCancel.current) {
                queuedCancel.current = false;
                void request("cancel");
            }
        }
    }
    useEffect(() => {
        const refresh = () => { if (!document.hidden) void request("status"); };
        refresh();
        window.addEventListener("focus", refresh);
        return () => window.removeEventListener("focus", refresh);
    }, []);
    useEffect(() => {
        if (!pending && state !== "busy") return;
        const timer = window.setInterval(() => void request("status"), 2000);
        return () => window.clearInterval(timer);
    }, [state, pending]);

    const action = pending || state === "busy" ? "cancel" : state === "connected" ? "logout" : retry ? "status" : "start";
    const button = { start: "设备码登录", status: "重新检查", cancel: "取消登录", logout: "退出 Codex" };
    return (
        <section aria-label="Codex 引擎" className="mb-4 flex flex-wrap items-center gap-4 rounded-xl border border-foreground/10 p-4">
            <Terminal size={20} aria-hidden />
            <div className="min-w-0 flex-1 basis-56">
                <h2 className="font-semibold">OpenAI Codex</h2>
                <p role="status" className="mt-1 text-sm text-foreground/65">
                    {pending && !code ? "请在原窗口查看设备码。已完成官方授权请等待本机确认。仅在未输入且原窗口已关闭时取消并重新取码。" : labels[state]}
                </p>
                {(pending || state === "busy") && <>
                    <div className="mt-3 flex flex-wrap items-center gap-4">
                        {code && <code className="select-all rounded-md bg-foreground/5 px-3 py-2 text-lg tracking-widest">{code}</code>}
                        <a className="inline-flex items-center gap-1 underline" href={deviceURL} target="_blank" rel="noopener noreferrer">
                            {code ? "打开 OpenAI 授权页" : "重新打开授权页"} <ExternalLink size={14} />
                        </a>
                    </div>
                    <p className="mt-2 text-xs text-foreground/65">仅在 auth.openai.com 输入设备码，请勿分享。</p>
                </>}
            </div>
            {(pending || state === "busy") && <Button disabled={busy} onClick={() => void request("status")}>{pending ? "检查登录状态" : "重新检查"}</Button>}
            <Button type={action === "start" ? "primary" : "default"} disabled={state === "checking" || busy}
                loading={busy} onClick={() => void request(action)}>{button[action]}</Button>
            {state === "connected" && <CodexInventory />}
        </section>
    );
}
