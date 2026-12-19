/**
 * 资产入口反代（等价 cmd/desktop/app.go:337-457 desktopAssetHandler）。
 *
 * 前端用 opendesign://app/ 加载，相对路径 /api 请求**不经 fetch 包装**
 * （desktop-runtime.ts:154-156 直接放行），所以双 token 与 nonce 的注入必须在这里做。
 * 纯改写逻辑与 Electron API 分离，便于对拍。
 */
import { isTrustedDesktopAssetAPIRequest, shouldInjectUIBootstrapToken } from "./origin-guard.js";

export type AssetKind = "api" | "runtime-config" | "desktop-bridge" | "static";

export function classifyAssetPath(pathname: string): AssetKind {
  if (pathname === "/__desktop/runtime-config") return "runtime-config";
  // 业务桥只允许壳自己直连 sidecar；前端同名路径必须在此分流出去（回 404），否则落到静态兜底。
  if (pathname === "/__desktop/bridge") return "desktop-bridge";
  if (pathname === "/api" || pathname.startsWith("/api/")) return "api";
  if (pathname === "/resources" || pathname.startsWith("/resources/")) return "api";
  return "static";
}

/** legacy /resources/* 别名重写为 /api/resources/*（app.go:341-345，冻结名）。 */
export function rewriteAlias(pathname: string): string {
  if (pathname === "/resources") return "/api/resources";
  if (pathname.startsWith("/resources/")) return "/api" + pathname;
  return pathname;
}

export interface ProxyRequestInput {
  endpoint: string;
  pathname: string;
  search: string;
  method: string;
  headers: Record<string, string>;
  body?: Uint8Array | null;
}

export interface UpstreamRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  body?: Uint8Array;
}

/**
 * 构造上游请求：注入桌面 token + nonce，UI bootstrap 仅在可信同源且原头为空时注入。
 * Host 由 fetch 按 URL 自动写对；RemoteAddr 天然是 127.0.0.1（真回环 TCP，
 * 不像 Go 进程内直调需要伪造 127.0.0.1:0）。
 */
export function buildUpstreamRequest(
  input: ProxyRequestInput,
  proxyHeaders: Record<string, string>,
  allowedOriginsEnv = "",
): UpstreamRequest {
  const originHeaders = { origin: input.headers.origin, secFetchSite: input.headers["sec-fetch-site"] };
  const headers: Record<string, string> = { ...input.headers };
  delete headers.host;
  delete headers.connection;
  delete headers["content-length"];
  // Go 的 Header.Set 大小写不敏感覆盖；纯对象保留 "x-desktop-token"/"X-Desktop-Token"
  // 两个键会让 Node 把它们合并成「a, a」，sidecar 的 compare_digest 必然失败。
  let clientUIToken = false;
  for (const name of Object.keys(headers)) {
    const lower = name.toLowerCase();
    if (lower === "x-desktop-token" || lower === "x-opendesign-instance-nonce") {
      delete headers[name];
    } else if (lower === "x-opendesign-ui-bootstrap") {
      clientUIToken = true;
    }
  }
  headers["X-Desktop-Token"] = proxyHeaders["X-Desktop-Token"] ?? "";
  headers["X-Opendesign-Instance-Nonce"] = proxyHeaders["X-Opendesign-Instance-Nonce"] ?? "";
  const uiToken = proxyHeaders["X-Opendesign-UI-Bootstrap"];
  if (uiToken && !clientUIToken
    && shouldInjectUIBootstrapToken(originHeaders, allowedOriginsEnv)) {
    headers["X-Opendesign-UI-Bootstrap"] = uiToken;
  }
  const url = input.endpoint + rewriteAlias(input.pathname) + (input.search || "");
  const request: UpstreamRequest = { url, method: input.method, headers };
  if (input.body && input.method !== "GET" && input.method !== "HEAD") request.body = input.body;
  return request;
}

export function isTrustedAssetRequest(headers: Record<string, string>, allowedOriginsEnv = ""): boolean {
  return isTrustedDesktopAssetAPIRequest(
    { origin: headers.origin, secFetchSite: headers["sec-fetch-site"] }, allowedOriginsEnv);
}

/** runtime-config 响应：Sec-Fetch-Site 非空且不可注入时抹掉 UIBootstrapToken（app.go:419-421）。 */
export function runtimeConfigPayload(
  state: Record<string, unknown>,
  headers: Record<string, string>,
  allowedOriginsEnv = "",
): Record<string, unknown> {
  const site = (headers["sec-fetch-site"] || "").trim();
  const injectable = shouldInjectUIBootstrapToken(
    { origin: headers.origin, secFetchSite: headers["sec-fetch-site"] }, allowedOriginsEnv);
  if (site && !injectable) {
    const { uiBootstrapToken: _dropped, ...rest } = state;
    return rest;
  }
  return state;
}

/** 逐跳头与浏览器专属头不透传给上游；响应侧同样过滤，避免 SSE/Range 被破坏。 */
const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
]);

export function filterResponseHeaders(headers: Headers): Record<string, string> {
  const out: Record<string, string> = {};
  headers.forEach((value, key) => {
    if (!HOP_BY_HOP.has(key.toLowerCase())) out[key] = value;
  });
  return out;
}
