import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';

const card = `# M-01 示例（明细）
### [F-01-01] 示例
<a id="f-01-01"></a>
- 状态：🔍 测试中
- 优先级：P1
- 需求描述：示例
- 验收标准：
  - [ ] 示例
- 所属目录：scripts/
- 关联代码：示例
- 关联测试：示例
- 依赖：无
- 备注：无
`;

// 每个测试仅操作自己创建的临时工作区。
function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'docs-test-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, 'docs/features'), { recursive: true });
  const write = (file, data) => writeFileSync(join(root, 'docs', file), data);
  const set = data => write('features/M-01-demo.md', data);
  set(card);
  write('GOVERNANCE.md', '# 规范');
  write('VERIFICATION-CHECKLIST.md', '| 1 | F-01-01 |');
  const run = mode => execFileSync(process.execPath, [join(import.meta.dirname, 'governance.mjs'), mode],
    { cwd: root, stdio: 'pipe' });
  const read = () => readFileSync(join(root, 'docs/FEATURES.md'), 'utf8');
  return { root, write, set, run, read };
}

test('生成可重复，检查只读，测试中纳入统计', t => {
  const { run, read, set } = fixture(t);
  run('generate-features');
  const before = read();
  assert.match(before, /🔍 测试中/);
  run('generate-features');
  assert.equal(read(), before);
  run('check-docs');
  set(card.replace('🔍 测试中', '🔔 待验收'));
  assert.throws(() => run('check-feature-sync'), /过期/);
  assert.equal(read(), before);
});

for (const [error, data] of [
  ['重复', card + card], ['状态', card.replace('测试中', '未知')],
  ['模块', card.replace('F-01', 'F-02')], ['关联测试', card.replace('关联测试', '其他')],
  ['依赖', card.replace('依赖：无', '依赖：F-01-99')],
  ['编号', card.replace('F-01-01', 'F-01-X')],
]) test('拒绝异常卡片 ' + error, t => {
  const { set, run } = fixture(t);
  set(data);
  assert.throws(() => run('generate-features'), new RegExp(error));
});

test('拒绝悬空和已搁置的验收引用', t => {
  const { write, run, set, read } = fixture(t);
  run('generate-features');
  write('VERIFICATION-CHECKLIST.md', '| 1 | F-01-01/02 |');
  assert.throws(() => run('check-feature-sync'), /F-01-02/);
  set(card.replace('🔍 测试中', '⏸️ 已搁置').replace('备注：无', '备注：取消'));
  run('generate-features');
  assert.match(read(), /—/);
  assert.throws(() => run('check-feature-sync'), /搁置/);
});

test('检查文档和入口的相对链接', t => {
  const { write, run } = fixture(t);
  run('generate-features');
  write('PROGRESS.md', '[失效](missing.md)');
  assert.throws(() => run('check-docs'), /missing.md/);
  write('PROGRESS.md', '');
  write('../AGENTS.md', '[脚本](scripts/missing.mjs)');
  assert.throws(() => run('check-docs'), /missing.mjs/);
});

test('范围内有未登记编号时拒绝验收', t => {
  const { write, run } = fixture(t);
  run('generate-features');
  write('VERIFICATION-CHECKLIST.md', '| 1 | F-01-01~03 |');
  assert.throws(() => run('check-feature-sync'), /F-01-02/);
  write('VERIFICATION-CHECKLIST.md', '| 1 | 无 |');
  assert.throws(() => run('check-feature-sync'), /未关联/);
});

test('检查脚本清单与 CI 静态引用', t => {
  const { root, write, run } = fixture(t);
  run('generate-features');
  write('SCRIPTS.md', '| `scripts/lost.sh` |');
  assert.throws(() => run('check-docs'), /lost.sh/);
  write('SCRIPTS.md', '');
  mkdirSync(join(root, '.github/workflows'), { recursive: true });
  writeFileSync(join(root, '.github/workflows/quality.yml'), 'run: node scripts/lost.mjs');
  assert.throws(() => run('check-docs'), /lost.mjs/);
});
