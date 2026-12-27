import type { IncomingHttpHeaders } from "node:http";
import type { Plugin } from "vite";
import { accountSession } from "../desktop/src/chatgpt-session";
import { signIn } from "../desktop/src/chatgpt-profile";
import { browse } from "../desktop/src/chatgpt-browser";

/** 开发服务器可监听局域网，身份操作额外限制为本机同源直连。 */
export function allowed(method: string | undefined, peer: string | undefined, port: number | undefined, headers: IncomingHttpHeaders) {
    return method === "POST" && ["127.0.0.1","::1","::ffff:127.0.0.1"].includes(peer ?? "")
        && ["localhost","127.0.0.1","[::1]"].some(host => headers.host === host + ":" + port)
        && headers.origin === "http://" + headers.host && headers["x-od-login"] === "1"
        && !Object.keys(headers).some(key => key === "forwarded" || key.startsWith("x-forwarded-"));
}

/** 与原生菜单一样，单个本机服务共享默认账号，仅返回状态。 */
export function chatGPTWeb(): Plugin {
    return {
        name: "opendesign-local-chatgpt",
        apply: "serve",
        configureServer(server) {
            const account = accountSession(signal => signIn("default", signal, browse), () => {});
            server.httpServer?.once("close", () => account.reset());
            server.middlewares.use((req,res,next) => {
                if (!req.url?.startsWith("/__od/chatgpt/")) return next();
                res.setHeader("Cache-Control","no-store");
                if (!allowed(req.method,req.socket.remoteAddress,req.socket.localPort,req.headers)) {
                    res.writeHead(403).end();
                    return;
                }
                switch (req.url) {
                    case "/__od/chatgpt/start": void account.start(); break;
                    case "/__od/chatgpt/reset": account.reset(); break;
                    case "/__od/chatgpt/status": break;
                    default: res.writeHead(404).end(); return;
                }
                res.writeHead(200,{"Content-Type":"application/json"}).end(JSON.stringify({status:account.status()}));
            });
        },
    };
}
