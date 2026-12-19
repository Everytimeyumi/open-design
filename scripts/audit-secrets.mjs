#!/usr/bin/env node
// G1 机密扫描门禁（零依赖 Node ESM）。
// 为什么需要它：本项目是本地优先的桌面应用，分发包与 git 仓库都会被用户完整拿到；
// 任何 API Key、私钥、硬编码凭据一旦入库，就会随仓库（含公开镜像）与历史永久扩散，
// 事后从 git 历史中清除的成本极高，所以必须在提交/发布前用静态扫描拦截，
// 而不是依赖运行期防护。
// 豁免方式：在命中行本身或其上一行写（由 gate-directive.mjs 统一校验，
// 编号不符或理由为空一律无效，防止"万能注释"绕过门禁）：
//   OPENDESIGN-GATE: allow G1 reason="非空理由"
// 模式：开发期默认警告不拦截；发布定稿前人工设 OPENDESIGN_GATE_MODE=strict（GOVERNANCE.md §5.4）。
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { findSuppression, finishGate, gateMode, loadSuppressionBaseline } from "./gate-directive.mjs";

// 用 fileURLToPath 而非 import.meta.dirname：后者要求 Node ≥20.11，本机 Node 较旧。
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const GATE_ID = "G1";

// 单文件上限：超过 2MB 的多为数据/资源文件，逐行正则既慢又容易误报，直接跳过。
const MAX_FILE_BYTES = 2 * 1024 * 1024;

// 非 git 工作区（例如公开导出树或未初始化的源码树）的文件遍历排除项。
// 这些目录只含本地私有状态、依赖或生成物，不属于公开源码。
const SKIP_DIR_NAMES = new Set([
  ".git", ".local", ".worktrees", ".playwright", ".playwright-mcp", ".venv", ".pytest_cache",
  "node_modules", "__pycache__", "dist", "release", "build", "data", "artifacts", "test-evidence",
  "coverage", "htmlcov",
]);
const SKIP_FILE_NAMES = new Set([".env", ".DS_Store", ".settings-key"]);
const SKIP_FILE_PATTERNS = [/^\.env\./, /\.pyc$/i, /\.(db|sqlite3?|dmg|opendesign-plugin)$/i];

function shouldSkipWorkspaceFile(name) {
  if (SKIP_FILE_NAMES.has(name)) return true;
  if (name === ".env.example") return false;
  return SKIP_FILE_PATTERNS.some((re) => re.test(name));
}

function walkWorkspace(scanRoot) {
  const files = [];
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const abs = path.join(dir, entry.name);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) {
        if (!SKIP_DIR_NAMES.has(entry.name)) walk(abs);
        continue;
      }
      if (!entry.isFile() || shouldSkipWorkspaceFile(entry.name)) continue;
      files.push(path.relative(scanRoot, abs).split(path.sep).join("/"));
    }
  };
  walk(scanRoot);
  return files;
}

function listFiles(scanRoot) {
  try {
    return execFileSync("git", ["ls-files", "-z"], { cwd: scanRoot, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })
      .split("\0")
      .filter(Boolean);
  } catch {
    return walkWorkspace(scanRoot);
  }
}

// 二进制/资源扩展名：不含可扫描的源码文本，读取后按 UTF-8 解码只会产生乱码误报。
const BINARY_EXT = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".mp4", ".mp3", ".zip", ".pdf"]);

function shouldSkip(file) {
  const f = file.toLowerCase();
  // 锁文件（package-lock.json、*.lock 等）充满哈希与签名串，是凭据误报的重灾区，且由工具自动生成、人工无凭据风险。
  if (f.endsWith(".lock") || f.endsWith("lock.json")) return true;
  const ext = path.extname(f);
  return ext.startsWith(".woff") || BINARY_EXT.has(ext);
}

// 规则集：只收录"几乎不可能是巧合"的凭据形态，宁可漏报也不制造噪音，
// 否则开发者会习惯性忽略门禁，规则就形同虚设。
const RULES = [
  { rule: "pem-private-key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----/g },
  { rule: "openai-style-key", re: /\bsk-[A-Za-z0-9_\-]{16,}/g },
  { rule: "aws-access-key", re: /\bAKIA[0-9A-Z]{16}\b/g },
  // 键名 + 引号包裹的长字面量；捕获组 2 为值，须再过熵初筛（见 isHighEntropy）才算违规。
  { rule: "hardcoded-credential", re: /(token|secret|api[_-]?key|passwd|password)["']?\s*[:=]\s*["']([^"']{24,})["']/gi, valueGroup: 2, entropy: true },
  { rule: "bearer-literal", re: /\bBearer\s+[A-Za-z0-9+\/_.=\-]{32,}/g },
];

// 假值豁免：文档、示例、脚手架里的占位串不是真实凭据；
// 不放过它们，README 和模板文件会把门禁刷成噪音。
const FAKE_RE = /test|fake|dummy|example|placeholder|changeme|your[-_]|xxx/i;

// 熵初筛：真实密钥几乎必然字母数字混杂且无空格；
// 纯字母短语（如说明文字）即便长度够也不应判为凭据。
function isHighEntropy(value) {
  return value.length >= 24 && !/\s/.test(value) && /[A-Za-z]/.test(value) && /[0-9]/.test(value);
}

// 输出脱敏：门禁日志本身可能进 CI 产物，只保留前 6 个字符 + 长度，
// 保证"报告违规不复制违规"，不让扫描器成为二次泄露渠道。
function mask(value) {
  return `${value.slice(0, 6)}…(len=${value.length})`;
}

/**
 * 扫描单段文本，返回违规列表（不处理豁免，纯函数便于单测）。
 * @param {string} text 文件内容
 * @param {string} relPath 仓库相对路径（保留参数：规则按路径收窄时在此接入）
 * @returns {{rule: string, line: number, snippet: string}[]} line 为 1-based，snippet 已脱敏
 */
export function scanText(text, relPath) {
  const findings = [];
  const lines = text.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    for (const r of RULES) {
      for (const m of lines[i].matchAll(r.re)) {
        const value = r.valueGroup ? m[r.valueGroup] : m[0];
        if (FAKE_RE.test(value)) continue;
        if (r.entropy && !isHighEntropy(value)) continue;
        findings.push({ rule: r.rule, line: i + 1, snippet: mask(value) });
      }
    }
  }
  return findings;
}

/**
 * 扫描单文件文本并应用 G1 豁免指令：有效豁免的命中移入 suppressions，
 * 其余汇总为"文件:行号 [规则] 片段"格式的违规行，供 finishGate 打印。
 * @returns {{violations: string[], suppressions: {gate: string, file: string, line: number, reason: string}[]}}
 */
export function scanFileText(text, relPath) {
  const lines = text.split(/\r?\n/);
  const violations = [];
  const suppressions = [];
  for (const h of scanText(text, relPath)) {
    const sup = findSuppression(lines, h.line, GATE_ID);
    if (sup) suppressions.push({ gate: GATE_ID, file: relPath, line: h.line, reason: sup.reason });
    else violations.push(`${relPath}:${h.line} [${h.rule}] ${h.snippet}`);
  }
  return { violations, suppressions };
}

function main() {
  // 可显式传入待扫描目录（公开导出树）；未传时扫描当前仓库。
  // git 仓库只扫索引内文件；非 git 工作区回退为遍历源码文件并跳过私有/生成目录。
  const requestedRoot = process.argv.slice(2).find((arg) => !arg.startsWith("-"));
  const scanRoot = requestedRoot ? path.resolve(requestedRoot) : root;
  const files = listFiles(scanRoot);
  const violations = [];
  const suppressions = [];
  for (const file of files) {
    if (shouldSkip(file)) continue;
    const abs = path.join(scanRoot, file);
    let text;
    try {
      const st = fs.statSync(abs);
      // 非常规文件（符号链接、设备）与超大文件跳过，理由见常量注释。
      if (!st.isFile() || st.size > MAX_FILE_BYTES) continue;
      const buf = fs.readFileSync(abs);
      // NUL 字节是二进制的强信号（UTF-16、混合资源），解码无意义，跳过。
      if (buf.includes(0)) continue;
      text = buf.toString("utf8");
    } catch {
      // 读取失败（已删除、权限）不阻断门禁；这类文件由 git/CI 其他环节兜底。
      continue;
    }
    const found = scanFileText(text, file);
    violations.push(...found.violations);
    suppressions.push(...found.suppressions);
  }
  process.exitCode = finishGate("G1 机密扫描", violations, suppressions, {
    mode: gateMode(),
    suppressionCap: loadSuppressionBaseline(scanRoot).G1,
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) main();
