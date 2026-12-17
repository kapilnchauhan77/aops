const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { mkdtempSync, readFileSync, rmSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = join(__dirname, '..');
const read = path => readFileSync(join(root, 'docs', path), 'utf8');

// Simulate the DOM and file picker. The page scripts handle all report data and events.
class Element {
  constructor(text = '', value = '') {
    this.textContent = text;
    this.value = value;
    this.listeners = new Map();
    this.attributes = new Map();
    this.dataset = {};
  }

  get textContent() { return this.parts.map(part => part.textContent ?? part).join(''); }
  set textContent(text) { this.parts = text ? [text] : []; }
  get children() { return this.parts.filter(part => part instanceof Element); }
  append(...parts) { this.parts.push(...parts); }
  replaceChildren(...parts) { this.parts = parts; this.value = parts[0]?.value ?? ''; }
  add(option) {
    if (!this.parts.length) this.value = option.value;
    this.append(option);
  }
  setAttribute(name, value) { this.attributes.set(name, value); }
  removeAttribute(name) { this.attributes.delete(name); }
  addEventListener(type, handler) { this.listeners.set(type, handler); }
  dispatch(type, target = this) { return this.listeners.get(type)?.({ target }); }
  click() { if (!this.disabled) return this.dispatch('click'); }
  focus() {}
  getBoundingClientRect() { return { top: 0 }; }
}

test('local report export, import and recovery (simulated DOM)', async t => {
  const html = read('friction.html');
  const nodes = new Map();
  for (const [, attrs, id, text] of html.matchAll(/<[a-z][\w-]*\s+([^<>]*\bid="([^"]+)"[^<>]*)>([^<]*)/gi)) {
    const node = new Element(text.replaceAll('&gt;', '>').trim());
    node.hidden = /(?:^|\s)hidden(?:\s|$)/.test(attrs);
    nodes.set(id, node);
  }
  const el = id => nodes.get(id);
  const shown = id => el(id).textContent;
  let copied;
  const context = vm.createContext({
    TextEncoder,
    document: { getElementById: el, createElement: () => new Element() },
    Option: Element,
    window: { matchMedia: () => ({ matches: false, addEventListener() {} }) },
    location: { hash: '' },
    navigator: { clipboard: { writeText: async text => { copied = text; } } },
  });
  for (const [, src] of html.matchAll(/<script src="([\w-]+\.js)" defer><\/script>/g)) {
    vm.runInContext(read(src), context, { filename: src });
  }

  const command = 'aops usage --report --days 2 --json > aops-report.json';
  assert.equal(shown('command'), command);
  await el('copy').click();
  assert.equal(copied, command);

  const home = mkdtempSync(join(root, '.friction-test-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  // All attempts are outside the default two-day period and inside the four-day export.
  const start = Date.now() - 3 * 86_400_000;
  const attempts = [
    ['main', 'fixture-task', 1, 'timeout', 1200.1],
    ['main', 'fixture-task', 2, 'timeout', 1199.9],
    ['main', 'fixture-task', 3, 'timeout', 75],
    ['main', 'fixture-task', 4, 'ok', 1],
    ['other', 'other-task', 1, 'timeout', 30],
    [undefined, 'other-task', 1, 'timeout', 15],
  ];
  writeFileSync(join(home, 'ledger.jsonl'), attempts.map(([run_id, task_type, attempt, outcome, duration_s], index) =>
    JSON.stringify({ ts: new Date(start + index * 1000).toISOString(), operator: 'fixture', role: 'build',
      run_id, task_type, attempt, outcome, duration_s, timeout_with_output: index === 0,
      reason: 'private-answer' })).join('\n') + '\n');
  const report = execFileSync('python3', ['-B', 'bin/aops', 'usage', '--report', '--days', '4', '--json'], {
    cwd: root, encoding: 'utf8',
    env: { PATH: process.env.PATH, HOME: home, AOPS_HOME: home, AOPS_NO_DISCOVER: '1' },
  });

  const file = el('file');
  file.addEventListener('click', () => file.dispatch('change'));
  const open = text => {
    file.files = [{ size: Buffer.byteLength(text), text: async () => text }];
    return el('open').click();
  };
  const tasks = el('retry-task');
  const limits = el('retry-rows');
  const limitRow = label => limits.children.find(row => row.children[0].textContent === label);
  const radio = label => limitRow(label).children[0].children[0].children[0];
  const cells = label => limitRow(label).children.slice(1).map(cell => cell.textContent);

  await open(report);
  assert.doesNotMatch(report, /private-answer/);
  assert.equal(shown('source'), 'Local report');
  assert.equal(shown('retry-source'), 'Local report.');
  assert.equal(el('retry').hidden, false);
  assert.match(shown('totals'), /42m across 5 failed attempts/);
  assert.equal(shown('later'), '1 of 1');
  assert.match(shown('totals'), /List cost unknown .*0 of 5 priced/);
  assert.equal(limits.children.length, 9);
  assert.equal(shown('retry-period'), 'Replay the last 4 days');
  assert.equal(el('retry-exclusions').hidden, false);
  assert.match(shown('retry-exclusions'), /excludes 1 run\b/);
  assert.equal(radio('40m').checked, true);
  assert.match(shown('retry-summary'), /At 40m, 1 of 2 runs/);

  assert.ok(tasks.children.some(option => option.value === 'fixture-task'));
  tasks.value = 'fixture-task';
  tasks.dispatch('change');
  assert.deepEqual(cells('40m'), ['1m 15s', '1']);
  assert.match(shown('retry-summary'), /At 40m, this run would stop earlier.*1 reply would be skipped/);
  radio('40m').checked = false;
  radio('60m').checked = true;
  limits.dispatch('change', radio('60m'));
  assert.deepEqual(cells('60m'), ['0s', '0']);
  assert.match(shown('retry-summary'), /At 60m, this run would keep all its attempts/);
  await el('retry-copy').click();
  assert.equal(copied, 'aops usage --days 4 --retry-budget 60m');
  assert.equal(shown('retry-command'), copied);

  const outputRow = el('groups').children.find(row => row.textContent.includes('Timeout with output'));
  assert.ok(outputRow, 'Missing Timeout with output group');
  outputRow.click();
  assert.equal(shown('reason'), 'Timeout with output');
  assert.match(shown('tip'), /Captured text does not establish completion/);
  assert.match(shown('tip'), /files, checkpoints and external actions/);
  const timeoutRow = el('groups').children.find(row =>
    row.textContent.includes('Timeout') && !row.textContent.includes('Timeout with output'));
  assert.ok(timeoutRow, 'Missing plain Timeout group');
  timeoutRow.click();
  assert.equal(shown('reason'), 'Timeout');
  assert.equal(shown('task'), 'fixture / fixture-task');
  assert.match(shown('tip'), /already taken an external action/);
  assert.doesNotMatch(shown('tip'), /Captured text does not establish completion/);
  el('groups').children.find(row => row.textContent.includes('other-task')).click();
  assert.equal(shown('task'), 'fixture / other-task');
  const view = () => ['source', 'totals', 'task', 'elapsed', 'retry-period', 'retry-summary',
    'retry-command', 'retry-exclusions'].map(shown);
  const prior = view();
  const combined = JSON.parse(report);
  await open(JSON.stringify({ ...combined, replays: [] }));
  assert.match(shown('problem'), /previous report is still open/i);
  assert.deepEqual(view(), prior);
  assert.equal(tasks.value, 'fixture-task');
  assert.equal(radio('60m').checked, true);
  assert.deepEqual(cells('40m'), ['1m 15s', '1']);

  // An empty ledger must not show a table with nine identical empty rows.
  await open(JSON.stringify({ ...combined, groups: [],
    replays: combined.replays.map(r => ({ ...r, groups: [], excluded_runs: 0 })) }));
  assert.match(shown('totals'), /No failed attempts/);
  assert.equal(limits.children.length, 0);
  assert.equal(el('retry').hidden, true);
  assert.equal(shown('task'), '');

  await open(JSON.stringify(combined.groups));
  assert.equal(shown('problem'), '');
  assert.match(shown('totals'), /42m across 5 failed attempts/);
  assert.equal(el('retry').hidden, true);
  assert.equal(el('retry-jump').hidden, true);

  await open(report);
  assert.equal(el('retry-exclusions').hidden, false);
  el('reset').click();
  assert.equal(shown('source'), 'Sample data');
  assert.equal(shown('retry-source'), '48 hours of sample data.');
  assert.equal(shown('retry-period'), 'Replay the last 2 days');
  assert.equal(shown('retry-command'), 'aops usage --days 2 --retry-budget 40m');
  assert.equal(el('retry').hidden, false);
  assert.equal(el('retry-exclusions').hidden, true);
  assert.equal(shown('retry-exclusions'), '');
  assert.match(shown('task'), /claude \/ video-recording/);
  assert.ok(tasks.children.every(option => !['fixture-task', 'other-task'].includes(option.value)));
});
