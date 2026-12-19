// G1 机密扫描单测：只验证 scanText / scanFileText 纯函数，不跑 git、不碰仓库。
// 敏感样本一律用拼接构造，避免测试文件自身以"真实凭据形态"落盘被扫描器命中。
import test from "node:test";
import assert from "node:assert/strict";
import { scanFileText, scanText } from "./audit-secrets.mjs";

// 24 位字母+数字混合、不含假值子串的"高熵"样例值。
const A24 = "Zk9m" + "P3qL" + "7wR2" + "tY8u" + "B5nV" + "1cX4";
const AKIA_SAMPLE = "AKIA" + "ABCDEF0123456789";
const SK_SAMPLE = "sk-" + "a1b2c3d4e5f6g7h8i9";
const PEM_SAMPLE = "-----BEGIN " + "RSA " + "PRIVATE KEY-----";
const BEARER_SAMPLE = "Bearer " + "eyJhbGci" + "OiJIUzI1" + "NiIsInR5cC" + "I6IkpXVCJ9" + "aeiou123";

test("pem-private-key：命中私钥头，放过证书与残缺头", () => {
  const hits = scanText(PEM_SAMPLE + "\n", "a.txt");
  assert.equal(hits.length, 1);
  assert.equal(hits[0].rule, "pem-private-key");
  assert.equal(hits[0].line, 1);
  // 脱敏：只留前 6 字符 + 长度。
  assert.ok(hits[0].snippet.startsWith("-----B"));
  assert.ok(hits[0].snippet.includes(`…(len=${PEM_SAMPLE.length})`));
  assert.equal(scanText("-----BEGIN CERTIFICATE-----\n", "a.txt").length, 0);
  assert.equal(scanText("BEGIN PRIVATE KEY (缺破折号头)\n", "a.txt").length, 0);
});

test("openai-style-key：命中长 Key，放过短串与假值", () => {
  assert.equal(scanText(`const k = "${SK_SAMPLE}";`, "a.js").length, 1);
  const shortSk = "sk-" + "a1b2c3d4e5f6"; // 仅 12 位，不足 16
  assert.equal(scanText(`const k = "${shortSk}";`, "a.js").length, 0);
  // 含 test 子串 → 假值豁免。
  const fakeSk = "sk-" + "test1234567890ab";
  assert.equal(scanText(`const k = "${fakeSk}";`, "a.js").length, 0);
});

test("aws-access-key：命中标准 AKIA ID，放过小写与短前缀", () => {
  const hits = scanText(`AWS_ACCESS_KEY_ID=${AKIA_SAMPLE}\n`, "a.env");
  assert.equal(hits.length, 1);
  assert.equal(hits[0].rule, "aws-access-key");
  assert.equal(scanText("AKIA" + "abcdef0123456789", "a.env").length, 0);
  assert.equal(scanText("AKIA" + "ABCDEF012345678", "a.env").length, 0); // 只有 15 位
});

test("hardcoded-credential：命中高熵长字面量，放过短值/纯字母/假值", () => {
  const hits = scanText(`const apiKey = "${A24}";\n`, "a.js");
  assert.equal(hits.length, 1);
  assert.equal(hits[0].rule, "hardcoded-credential");
  // snippet 取捕获值而非整行，且已脱敏。
  assert.ok(hits[0].snippet.startsWith(A24.slice(0, 6)));
  assert.ok(hits[0].snippet.includes(`…(len=${A24.length})`));
  assert.equal(scanText(`const token = "${A24.slice(0, 20)}";`, "a.js").length, 0); // <24
  assert.equal(scanText(`password = "${"a".repeat(26)}"`, "a.js").length, 0); // 无数字，熵初筛不过
  assert.equal(scanText(`secret: "${"example" + "Key1234567890abcd"}"`, "a.js").length, 0); // 假值
});

test("bearer-literal：命中长字面 token，放过短 token 与变量引用", () => {
  const hits = scanText(`Authorization: ${BEARER_SAMPLE}\n`, "a.http");
  assert.equal(hits.length, 1);
  assert.equal(hits[0].rule, "bearer-literal");
  assert.equal(scanText("Bearer abcdef123456", "a.http").length, 0); // <32
  assert.equal(scanText("Bearer ${authToken}", "a.js").length, 0); // 非字面量
});

test("行号与多规则：跨行定位 1-based，同行多命中分别上报", () => {
  const text = "clean line\n" + PEM_SAMPLE + "\nkey = \"" + SK_SAMPLE + "\"\n";
  const hits = scanText(text, "a.txt");
  assert.equal(hits.length, 2);
  assert.deepEqual(hits.map((h) => h.line), [2, 3]);
});

test("豁免：有效指令剔除命中并记入 suppressions", () => {
  const text = `// OPENDESIGN-GATE: allow G1 reason="演示用样例密钥"\nconst apiKey = "${A24}";\n`;
  const r = scanFileText(text, "demo.js");
  assert.equal(r.violations.length, 0);
  assert.equal(r.suppressions.length, 1);
  assert.equal(r.suppressions[0].gate, "G1");
  assert.equal(r.suppressions[0].file, "demo.js");
  assert.equal(r.suppressions[0].line, 2);
  assert.equal(r.suppressions[0].reason, "演示用样例密钥");
});

test("豁免：reason 为空的指令无效", () => {
  const text = `// OPENDESIGN-GATE: allow G1 reason=""\nconst apiKey = "${A24}";\n`;
  const r = scanFileText(text, "demo.js");
  assert.equal(r.suppressions.length, 0);
  assert.equal(r.violations.length, 1);
});

test("豁免：编号写成 G2 的指令对 G1 无效", () => {
  const text = `// OPENDESIGN-GATE: allow G2 reason="这是别的门禁的豁免"\nconst apiKey = "${A24}";\n`;
  const r = scanFileText(text, "demo.js");
  assert.equal(r.suppressions.length, 0);
  assert.equal(r.violations.length, 1);
  assert.match(r.violations[0], /^demo\.js:2 \[hardcoded-credential\] /);
});
