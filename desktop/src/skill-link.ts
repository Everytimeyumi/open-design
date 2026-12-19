/**
 * opendesign: 技能链接与技能市场外链白名单（等价 cmd/desktop/skill_links.go:16-78）。
 * 纯函数，便于对拍；投递路由形状 `/skills?skillId=&releaseId=` 冻结。
 */
const RESOURCE_ID = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const MARKET_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);

export interface SkillLink {
  skillId: string;
  releaseId: string;
}

/** 解析 opendesign://skills/install?id=&version=；任何不合规一律 null（不抛错，静默丢弃）。 */
export function parseSkillLink(raw: string): SkillLink | null {
  if (!raw || raw.length > 1024) return null;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== "opendesign:" || url.hostname !== "skills" || url.pathname !== "/install") return null;
  if (url.username || url.password || url.hash || url.searchParams.size !== 2) return null;
  const ids = url.searchParams.getAll("id");
  const versions = url.searchParams.getAll("version");
  if (ids.length !== 1 || versions.length !== 1) return null;
  if (!RESOURCE_ID.test(ids[0]) || !RESOURCE_ID.test(versions[0])) return null;
  return { skillId: ids[0], releaseId: versions[0] };
}

export function skillLinkRoute(link: SkillLink): string {
  const params = new URLSearchParams({ skillId: link.skillId, releaseId: link.releaseId });
  return "/skills?" + params.toString();
}

/** OpenSkillMarketURL：只允许 OpenDesign 技能页或回环调试源。 */
export function isAllowedSkillMarketURL(raw: string): boolean {
  if (!raw || raw.length > 2048) return false;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  if (url.username || url.password || url.hash) return false;
  const path = url.pathname;
  if (path.includes("\\") || normalizePath(path) !== path) return false;
  if (path !== "/skills" && !path.startsWith("/skills/")) return false;
  if (url.protocol === "http:") return MARKET_HOSTS.has(url.hostname);
  return false;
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

/** 从二次实例 argv 里挑出合法技能链接（等价 main.go 的 data.Args 遍历）。 */
export function skillLinksFromArgv(argv: string[]): SkillLink[] {
  const links: SkillLink[] = [];
  for (const arg of argv) {
    if (!arg.startsWith("opendesign:")) continue;
    const link = parseSkillLink(arg);
    if (link) links.push(link);
  }
  return links;
}
