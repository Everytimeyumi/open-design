/**
 * 页面来源信任与 UI bootstrap 注入判据（IsAllowedDesktopOrigin）。
 *
 * 前端用 opendesign://app/ 加载（自定义 privileged scheme），因此精确白名单命中，
 * 无需给 sidecar 注入 OPENDESIGN_ALLOWED_ORIGINS。
 */
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);

export function isAllowedDesktopOrigin(origin: string, allowedOriginsEnv = ""): boolean {
  const value = (origin || "").trim();
  if (!value) return false;
  if (value.toLowerCase() === "opendesign://app") return true;
  for (const extra of allowedOriginsEnv.split(",")) {
    const trimmed = extra.trim();
    if (trimmed && trimmed.toLowerCase() === value.toLowerCase()) return true;
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.username || url.password || url.search || url.hash) return false;
  if (url.pathname !== "" && url.pathname !== "/") return false;
  const host = url.hostname.toLowerCase();
  if (url.protocol === "opendesign:") return host === "app";
  if (url.protocol === "http:" || url.protocol === "https:") return LOOPBACK_HOSTS.has(host);
  return false;
}

export interface OriginHeaders {
  origin?: string;
  secFetchSite?: string;
}

/** 资产入口的 API 请求是否可信：Sec-Fetch-Site 非空且非 same-origin 拒；Origin 非空且不在白名单拒。 */
export function isTrustedDesktopAssetAPIRequest(headers: OriginHeaders, allowedOriginsEnv = ""): boolean {
  const site = (headers.secFetchSite || "").trim();
  if (site && site.toLowerCase() !== "same-origin") return false;
  const origin = (headers.origin || "").trim();
  if (origin && !isAllowedDesktopOrigin(origin, allowedOriginsEnv)) return false;
  return true;
}

/** 只有可信同源页面才拿得到 UI bootstrap token（跨站读取必须抹掉）。 */
export function shouldInjectUIBootstrapToken(headers: OriginHeaders, allowedOriginsEnv = ""): boolean {
  const origin = (headers.origin || "").trim();
  if (origin && isAllowedDesktopOrigin(origin, allowedOriginsEnv)) return true;
  return (headers.secFetchSite || "").trim().toLowerCase() === "same-origin";
}
