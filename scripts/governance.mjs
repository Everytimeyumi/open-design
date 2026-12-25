// 从仓库根目录运行。生成与检查共用解析器，两个检查命令均只读。
import { existsSync, readFileSync, readdirSync, writeFileSync, renameSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';

const states = ['✅ 已完成', '⬜ 待开发', '🔄 开发中', '🧪 待测试', '🔍 测试中', '🔔 待验收', '⏸️ 已搁置', '💭 待评估'];
const read = file => readFileSync(file, 'utf8').replaceAll('\r\n', '\n');
const index = 'docs/FEATURES.md';
const checklist = 'docs/VERIFICATION-CHECKLIST.md';
const dir = 'docs/features';
const fail = message => { throw new Error(message); };

// 展开 F-01-01/02/03 形式的简写。
function references(text) {
  return (text.match(/F-\d{2}-\d{2,}(?:\/\d{2,})*(?:~\d{2,})?/g) || []).flatMap(ref => {
    const [list, end] = ref.split('~');
    const [first, ...rest] = list.split('/');
    if (end) {
      const start = Number(first.slice(5));
      if (rest.length || Number(end) < start || Number(end) - start > 999) fail('编号范围异常 ' + ref);
      for (let n = start + 1; n <= Number(end); n++) rest.push(String(n).padStart(2, '0'));
    }
    return [first, ...rest.map(n => first.slice(0, 5) + n)];
  });
}

function parseModules() {
  const cards = new Map();
  const modules = new Map();
  for (const file of readdirSync(dir).filter(f => /^M-.*\.md$/.test(f)).sort()) {
    const body = read(join(dir, file));
    const [header, ...parts] = body.split(/^### (?=\[F-)/m);
    if ((body.match(/^- 状态：/gm) || []).length !== parts.length) fail(file + ' 状态行与卡片数量不一致');
    const [, id, name] = header.match(/^# (M-\d{2}) (.+?)（明细）$/m) || [];
    if (!id || !file.startsWith(id + '-') || modules.has(id)) fail(file + ' 模块编号错误或重复');
    if (!parts.length) fail(file + ' 无有效功能编号');
    const entries = [];
    modules.set(id, { id, file, name, entries });
    for (const part of parts) {
      const [, key, title] = part.match(/^\[(F-\d{2}-\d{2,})\] (.+)/) || [];
      if (!key) fail(file + ' 功能编号格式错误');
      if (key.slice(2, 4) !== id.slice(2)) fail(key + ' 模块不匹配');
      if (cards.has(key)) fail(key + ' 编号重复');
      if (!part.includes('<a id="' + key.toLowerCase() + '"></a>')) fail(key + ' 缺少对应功能锚点');
      const fields = {};
      for (const field of ['状态','优先级','需求描述','验收标准','所属目录','关联代码','关联测试','依赖','备注']) {
        const lines = part.split('\n').filter(line => line.startsWith('- ' + field + '：'));
        const value = lines[0]?.slice(field.length + 3).trim();
        if (lines.length !== 1 || (!value && field !== '验收标准')) fail(key + ' 检查字段 ' + field);
        fields[field] = value;
      }
      if (!states.includes(fields.状态)) fail(key + ' 状态或图标错误');
      if (!/^P[012]$/.test(fields.优先级)) fail(key + ' 优先级错误');
      if (fields.状态 === '⏸️ 已搁置' && fields.备注 === '无') fail(key + ' 缺搁置原因');
      const card = { key, title, state: fields.状态, deps: references(fields.依赖), priority: fields.优先级 };
      cards.set(key, card);
      entries.push(card);
    }
  }
  if (!cards.size) fail('未找到功能卡片');
  for (const card of cards.values()) {
    for (const dep of card.deps) if (!cards.has(dep)) fail(card.key + ' 未知依赖 ' + dep);
  }
  return { modules: [...modules.values()], cards };
}

function summary(label, entries) {
  const counts = states.map(state => entries.filter(c => c.state === state).length);
  const ratio = n => n ? (100 * counts[0] / n).toFixed(1) + '%' : '—';
  return '| ' + [label, entries.length, ...counts, ratio(entries.length),
    ratio(entries.length - counts[6] - counts[7])].join(' | ') + ' |';
}

function render({ modules, cards }) {
  const columns = ['模块', '总数', ...states, '全部完成度', '已排期完成度'];
  const lines = ['# 功能索引', '', '> 自动生成。编辑模块卡片后运行 `node scripts/governance.mjs generate-features`。', '',
    '## ① 图例', '', '状态与编号见 [治理规范 §3](GOVERNANCE.md)。P0 必须，P1 重要，P2 可延后。',
    '全部完成度以所有编号为分母。已排期完成度排除待评估和已搁置，分母为零时显示 —。跨分支工作在卡片备注注明。', '',
    '## ② 模块总览', '', '| ' + columns.join(' | ') + ' |', '|' + '---|'.repeat(columns.length)];
  for (const m of modules) lines.push(summary('[' + m.id + ' ' + m.name + '](features/' + m.file + ')', m.entries));
  lines.push(summary('**合计**', [...cards.values()]), '', '## ③ 功能速览', '');
  for (const m of modules) {
    lines.push('### ' + m.id + ' ' + m.name, '');
    for (const c of m.entries) {
      lines.push('- ' + c.state + ' · ' + c.priority + ' · [' + c.key + '](features/' + m.file + '#' + c.key.toLowerCase() + ') ' + c.title);
    }
    lines.push('');
  }
  lines.push('## ④ 明细', '', '点击编号查看验收任务、关联实现与测试。', '');
  return lines.join('\n');
}

function checkDocs(modules) {
  const errors = [];
  const files = ['AGENTS.md', 'CLAUDE.md', ...readdirSync('docs').filter(f => f.endsWith('.md')).map(f => 'docs/' + f),
    ...modules.map(m => join(dir, m.file))];
  for (const file of files.filter(existsSync)) {
    const body = read(file).replace(/^```[^\n]*\n[^]*?^```.*$/gm, '');
    for (const [, href] of body.matchAll(/\]\(([^\s)]+)\)/g)) {
      if (/^(?:[a-z]+:|#|\/\/)/i.test(href)) continue;
      const [path, anchor] = href.split('#');
      const dest = resolve(dirname(file), decodeURIComponent(path));
      if (!dest.startsWith(process.cwd() + sep) || !existsSync(dest)) errors.push(file + ' → ' + href);
      else if (/^f-\d+-\d+$/.test(anchor) && !read(dest).includes('id="' + anchor + '"')) errors.push(file + ' 缺少锚点 ' + href);
    }
  }
  // SCRIPTS 表只登记正式脚本。比较两侧路径，防止脚本移动后仍写着旧位置。
  if (existsSync('docs/SCRIPTS.md')) {
    const listed = new Set([...read('docs/SCRIPTS.md').matchAll(/^\| `(scripts\/[^`]+)` \|/gm)].map(m => m[1]));
    for (const name of listed) if (!existsSync(name)) errors.push('脚本不存在 ' + name);
    for (const dirName of ['scripts', 'scripts/installers']) {
      if (!existsSync(dirName)) continue;
      for (const entry of readdirSync(dirName, { withFileTypes: true })) {
        const path = dirName + '/' + entry.name;
        if (entry.isFile() && !entry.name.startsWith('.') && !listed.has(path)) errors.push('脚本未登记 ' + path);
      }
    }
  }
  const workflows = '.github/workflows';
  if (existsSync(workflows)) {
    for (const file of readdirSync(workflows).filter(f => /\.ya?ml$/.test(f))) {
      for (const [path] of read(join(workflows, file)).matchAll(/(?<![\w/-])scripts\/[\w.-]+\.(?:mjs|js|ps1|py|sh)\b/g)) {
        if (!existsSync(path)) errors.push(file + ' → ' + path);
      }
    }
  }
  if (errors.length) fail(errors.join('\n'));
}

function main(mode) {
  if (!['generate-features', 'check-feature-sync', 'check-docs'].includes(mode)) fail('请选择 generate-features / check-feature-sync / check-docs');
  const data = parseModules();
  const output = render(data);
  if (mode === 'generate-features') {
    if (!existsSync(index) || read(index) !== output) {
      const tmp = index + '.' + process.pid + '.tmp';
      writeFileSync(tmp, output, { flag: 'wx' });
      renameSync(tmp, index);
    }
  } else {
    if (!existsSync(index) || read(index) !== output) fail('索引过期，请运行 generate-features');
    for (const line of read(checklist).split('\n').filter(s => /^\|\s*\d+\s*\|/.test(s))) {
      const refs = references(line);
      if (!refs.length) fail('验收项未关联功能 ' + line.split('|')[1]);
      for (const key of refs) {
        if (!data.cards.has(key)) fail('验收引用不存在 ' + key);
        if (data.cards.get(key).state === '⏸️ 已搁置') fail('验收引用已搁置 ' + key);
      }
    }
    if (mode === 'check-docs') checkDocs(data.modules);
  }
  console.log(mode, data.modules.length + ' 个模块，' + data.cards.size + ' 张卡片');
}

try { main(process.argv[2]); } catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
