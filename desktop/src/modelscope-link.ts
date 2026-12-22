/**
 * OpenModelScopeURL：魔搭官方页面外链白名单（F-04-10 账号直连）。
 * 纯函数便于对拍：只允许 https、魔搭两主域、三个固定页面路径，拒绝 query/hash/userinfo/尾斜杠/路径穿越。
 */
export const MODELSCOPE_PATHS = new Set([
  "/my/myaccesstoken",
  "/my/settings/account",
  "/docs/accounts/aliyun-binding-and-authorization",
]);

const MODELSCOPE_HOSTS = new Set(["www.modelscope.cn", "modelscope.cn"]);

export function isAllowedModelScopeURL(raw: string): boolean {
  if (!raw || raw.length > 2048) return false;
  // URL 解析会把反斜杠与 . / .. 段规范化掉，必须在原始串上先拒绝。
  if (raw.includes("\\") || /\/\.\.?(\/|$)/.test(raw)) return false;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  if (url.protocol !== "https:" || !MODELSCOPE_HOSTS.has(url.hostname)) return false;
  if (url.username || url.password || url.hash || url.search !== "") return false;
  const path = url.pathname;
  if (path.includes("\\") || normalizePath(path) !== path) return false;
  return MODELSCOPE_PATHS.has(path);
}

function normalizePath(path: string): string {
  const out: string[] = [];
  for (const segment of path.split("/")) {
    if (segment === "" || segment === ".") continue;
    if (segment === "..") out.pop();
    else out.push(segment);
  }
  return "/" + out.join("/");
}
