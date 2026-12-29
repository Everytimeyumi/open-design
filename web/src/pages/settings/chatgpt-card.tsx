import { Button } from "antd";
import { useEffect, useRef, useState } from "react";

/** 浏览器只读取本机服务的状态，授权流程由服务端持有。 */
export function ChatGPTCard() {
    const [status, setStatus] = useState("检查中");
    const current = useRef(0);
    async function request(action: "start" | "reset" | "status") {
        const id = ++current.current;
        try {
            const response = await fetch("/__od/chatgpt/" + action, {
                method: "POST", mode: "same-origin", redirect: "error", credentials: "omit",
                headers: { "X-OD-Login": "1" }, signal: AbortSignal.timeout(5000),
            });
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (typeof data.status !== "string") throw new Error();
            if (id === current.current) setStatus(data.status);
        } catch {
            if (id === current.current) setStatus("仅支持本机 Web 开发服务");
        }
    }
    const waiting = status === "等待浏览器授权";
    const signed = status === "身份已验证";
    const retry = status === "仅支持本机 Web 开发服务";
    useEffect(() => {
        void request("status");
        const refresh = () => void request("status");
        window.addEventListener("focus", refresh);
        const timer = waiting || signed ? window.setInterval(refresh, waiting ? 1200 : 15000) : undefined;
        return () => { current.current++; window.clearInterval(timer); window.removeEventListener("focus", refresh); };
    }, [waiting, signed]);
    return (
        <section aria-label="ChatGPT 登录" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-foreground/10 p-4">
            <div>
                <h2 className="font-semibold">ChatGPT 登录</h2>
                <p role="status" className="mt-1 text-sm text-foreground/65">{status} · 仅验证身份，未启用会员推理和生图</p>
            </div>
            <Button type={waiting || signed ? "default" : "primary"} disabled={status === "检查中"}
                onClick={() => void request(retry ? "status" : waiting || signed ? "reset" : "start")}>
                {retry ? "重新检查" : waiting ? "取消登录" : signed ? "退出登录" : "Continue with ChatGPT"}
            </Button>
        </section>
    );
}
