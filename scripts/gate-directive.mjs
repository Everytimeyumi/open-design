// 数据安全门禁（G1~G4）共享模块：统一豁免指令解析 + 开发期警告模式。
// 指令格式（写在命中行本身或其上一行）：
//   OPENDESIGN-GATE: allow <G1|G2|G3|G4> reason="<非空理由>"
// 规则：编号与命中门禁不匹配、或 reason 为空 → 豁免无效（防万能注释）。
// 模式：环境变量 OPENDESIGN_GATE_MODE=strict 时违规拦截（退出码 1）；
//       未设置或其他值时按开发期警告模式运行（违规只报告、不拦截），
//       发布定稿前由人工切 strict（GOVERNANCE.md §5.4）。
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

export const DIRECTIVE_RE = /OPENDESIGN-GATE:\s*allow\s+(G[1-4])\s+reason="([^"]*)"/;

/**
 * 解析单行文本中的豁免指令。
 * @returns {{gate: string, reason: string}|null} 命中返回指令体，否则 null
 */
export function parseDirective(line) {
    const m = DIRECTIVE_RE.exec(line);
    return m ? { gate: m[1], reason: m[2] } : null;
}

/**
 * 检查 1-based 行号（或其上一行）是否存在对指定门禁的有效豁免。
 * @param {string[]} lines 文件按行拆分的数组
 * @param {number} lineNo 命中所在行（1-based）
 * @param {string} gateId 门禁编号（G1~G4）
 * @returns {{reason: string, line: number}|null} 有效豁免返回理由与指令所在行
 */
export function findSuppression(lines, lineNo, gateId) {
    for (const idx of [lineNo, lineNo - 1]) {
        if (idx < 1 || idx > lines.length) continue;
        const d = parseDirective(lines[idx - 1]);
        if (d && d.gate === gateId && d.reason.trim().length > 0) {
            return { reason: d.reason.trim(), line: idx };
        }
    }
    return null;
}

/** 返回当前门禁模式：'strict' 拦截；'warn' 开发期只警告。 */
export function gateMode(env = process.env) {
    return env.OPENDESIGN_GATE_MODE === "strict" ? "strict" : "warn";
}

/**
 * 读取各门禁豁免总数基线（scripts/gate-suppressions.json），缺失按全 0。
 * @returns {{G1:number,G2:number,G3:number,G4:number}}
 */
export function loadSuppressionBaseline(root) {
    const path = join(root, "scripts", "gate-suppressions.json");
    const empty = { G1: 0, G2: 0, G3: 0, G4: 0 };
    if (!existsSync(path)) return empty;
    const raw = JSON.parse(readFileSync(path, "utf8"));
    return { ...empty, ...raw };
}

/**
 * 门禁统一收尾输出：打印违规与豁免汇总，按模式决定退出码。
 * @param {string} name 门禁名（如 G1 机密扫描）
 * @param {string[]} violations 违规描述列表
 * @param {{gate: string, file: string, line: number, reason: string}[]} suppressions 生效豁免清单
 * @param {{mode: string, suppressionCap: number, log?: {log: Function, error: Function}}} opts
 * @returns {number} 退出码（warn 模式恒 0；strict 模式有违规为 1）
 */
export function finishGate(name, violations, suppressions, opts) {
    const { mode, suppressionCap, log = console } = opts;
    const lines = [];
    if (suppressions.length) {
        lines.push(`生效豁免 ${suppressions.length} 条：`);
        for (const s of suppressions) lines.push(`  [${s.gate}] ${s.file}:${s.line} 理由：${s.reason}`);
        if (suppressions.length > suppressionCap) {
            violations.push(`豁免数量 ${suppressions.length} 超过基线 ${suppressionCap}（gate-suppressions.json，收紧须人工确认）`);
        }
    }
    if (violations.length) {
        const prefix = mode === "strict" ? `${name} 未通过：` : `${name}（开发警告模式，未拦截）发现 ${violations.length} 处违规：`;
        log.error(prefix);
        for (const v of violations) log.error(`  - ${v}`);
        for (const l of lines) log.error(`  ${l}`);
        if (mode !== "strict") log.error("提示：发布定稿前须设 OPENDESIGN_GATE_MODE=strict 并由人工清零/核定豁免。");
        return mode === "strict" ? 1 : 0;
    }
    for (const l of lines) log.log(`${name}: ${l}`);
    log.log(`${name} 通过。`);
    return 0;
}
