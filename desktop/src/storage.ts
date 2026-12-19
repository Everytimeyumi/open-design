/**
 * 数据目录解析（等价 cmd/desktop/main.go:162-195 + desktopstorage/location.go）。
 * 返回 (dataDir, storageRoot)：显式 --data-dir/env 指定时 storageRoot 为空 → 拒绝迁移。
 * 品牌为 openDesign。首次品牌迁移的判定与执行都在 Python 侧（desktop_storage.brand_migration），
 * 壳只负责把默认根声明出去：同一个结论只允许一处计算。
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export const LOCATION_FILE = "storage-location.json";
export const BRAND = "openDesign";
export const LEGACY_BRAND = "OpenDesign";

export function configRoot(): string {
  if (process.platform === "darwin") return path.join(os.homedir(), "Library", "Application Support");
  if (process.platform === "win32") return process.env.APPDATA || path.join(os.homedir(), "AppData", "Roaming");
  return process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config");
}

export function defaultRoot(): string {
  return path.join(configRoot(), BRAND);
}

export function legacyRoot(): string {
  return path.join(configRoot(), LEGACY_BRAND);
}

export function resolvePointer(root: string): string {
  const canonical = path.resolve(root.trim());
  if (!canonical || canonical === ".") throw new Error("存储目录设置无效");
  const file = path.join(canonical, LOCATION_FILE);
  let body: Buffer;
  try {
    body = fs.readFileSync(file);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return canonical;
    throw error;
  }
  const text = body.toString("utf8").replace(/^\uFEFF/, "");
  const location = JSON.parse(text) as { dataDir?: string };
  const dataDir = path.resolve((location.dataDir || "").trim());
  if (!dataDir || dataDir === "." || path.dirname(dataDir) === dataDir) throw new Error("存储目录设置无效");
  if (!fs.existsSync(dataDir) || !fs.statSync(dataDir).isDirectory()) {
    throw new Error(`存储目录无法访问，请连接对应磁盘后重试：${dataDir}`);
  }
  return dataDir;
}

export function explicitDataDir(argv: string[]): string {
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    let value = "";
    if (arg === "--data-dir") {
      if (i + 1 >= argv.length) throw new Error("--data-dir 需要明确的绝对目录");
      value = argv[i + 1];
    } else if (arg.startsWith("--data-dir=")) {
      value = arg.slice("--data-dir=".length);
    } else {
      continue;
    }
    const trimmed = value.trim();
    if (!path.isAbsolute(trimmed)) throw new Error("--data-dir 需要明确的绝对目录");
    const canonical = path.resolve(trimmed);
    if (path.dirname(canonical) === canonical) throw new Error("--data-dir 不能是磁盘根目录");
    return canonical;
  }
  return "";
}

export function resolveDesktop(argv: string[]): { dataDir: string; storageRoot: string } {
  const explicit = explicitDataDir(argv);
  if (explicit) return { dataDir: explicit, storageRoot: "" };
  const override = (process.env.CANVAS_DESKTOP_DATA_DIR || "").trim();
  if (override) return { dataDir: override, storageRoot: "" };
  const root = defaultRoot();
  return { dataDir: resolvePointer(root), storageRoot: root };
}

/** TMPDIR/TEMP/TMP 重定向到 <dataDir>/cache/tmp（main.go:224-235），重定向前快照系统 temp。 */
export function redirectTempDir(dataDir: string): string {
  const fallback = os.tmpdir();
  const target = path.join(dataDir, "cache", "tmp");
  try {
    fs.mkdirSync(target, { recursive: true, mode: 0o700 });
    process.env.TMPDIR = target;
    process.env.TEMP = target;
    process.env.TMP = target;
  } catch {
    /* 重定向失败只降级，不阻断启动 */
  }
  return fallback;
}
