/**
 * 桌面二进制 argv 守卫（等价 cmd/desktop/command_guard.go:10-45）。
 * 桌面 app 不是 CLI：子命令一律拒绝并指向 opendesign 命令行程序。纯函数便于对拍。
 */
import { parseSkillLink } from "./skill-link.js";

export const GUARD_MESSAGE =
  "此程序是 OpenDesign 桌面应用。CLI/MCP 请使用 opendesign 命令行程序；在 OpenDesign 设置中重新复制客户端配置";

const FORBIDDEN = new Set([
  "mcp", "ops", "canvas", "asset", "task", "client", "help",
  "--help", "-h", "--version", "--json", "-json",
]);

export interface GuardResult {
  ok: boolean;
  message?: string;
  dataDir?: string;
  skillLinks: string[];
}

export function validateDesktopArgs(argv: string[]): GuardResult {
  const skillLinks: string[] = [];
  let dataDir: string | undefined;
  let attachOnly = false;
  let harnessRuntime = false;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (FORBIDDEN.has(arg)) return { ok: false, message: GUARD_MESSAGE, skillLinks };
    if (arg === "--harness-attach-only") { attachOnly = true; continue; }
    if (arg === "--harness-runtime") { harnessRuntime = true; continue; }
    if (arg === "--data-dir") {
      if (i + 1 >= argv.length) return { ok: false, message: "--data-dir 需要明确的绝对目录", skillLinks };
      dataDir = argv[i + 1];
      i += 1;
      continue;
    }
    if (arg.startsWith("--data-dir=")) { dataDir = arg.slice("--data-dir=".length); continue; }
    if (arg.startsWith("opendesign:")) {
      if (parseSkillLink(arg)) skillLinks.push(arg);
      continue;
    }
    // macOS  LaunchServices 与 Windows  shell 会塞进自己的旗标值对，放行但不解释。
    if (arg.startsWith("-NS") || arg.startsWith("-Apple")) {
      if (i + 1 < argv.length && !argv[i + 1].startsWith("-")) i += 1;
      continue;
    }
    if (!arg.startsWith("-")) return { ok: false, message: GUARD_MESSAGE, skillLinks };
  }

  if (attachOnly && !harnessRuntime) {
    return { ok: false, message: "--harness-attach-only 只能与 --harness-runtime 一起使用", skillLinks };
  }
  if (dataDir !== undefined) {
    const trimmed = dataDir.trim();
    if (!trimmed.startsWith("/")) return { ok: false, message: "--data-dir 需要明确的绝对目录", skillLinks };
    if (trimmed === "/" || trimmed === "") return { ok: false, message: "--data-dir 不能是磁盘根目录", skillLinks };
  }
  return { ok: true, dataDir, skillLinks };
}
