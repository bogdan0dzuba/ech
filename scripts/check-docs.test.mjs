// Тесты проверки документов на подставных файлах: каждая проверка падает на нарушении (Issue #218).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { checkAll, decisionGaps, lostDecisions, AGENTS_MAX_BYTES } from './check-docs.mjs';

const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), 'check-docs.mjs');
const cli = (...args) => spawnSync(process.execPath, [SCRIPT, ...args], { encoding: 'utf8' });

const DECISIONS = '# Принятые решения\n\n1. a\n2. b\n3. c\n';

function repo(files) {
  const root = mkdtempSync(join(tmpdir(), 'docs-'));
  const base = { 'AGENTS.md': 'Правила.\n', 'CLAUDE.md': 'Claude.\n', 'docs/DECISIONS.md': DECISIONS, 'docs/a.md': 'Текст.\n' };
  for (const [name, text] of Object.entries({ ...base, ...files })) {
    const p = join(root, name);
    mkdirSync(join(p, '..'), { recursive: true });
    writeFileSync(p, text);
  }
  return root;
}

test('чистый набор документов проходит', () => {
  assert.deepEqual(checkAll(repo({ 'docs/b.md': 'См. [a](a.md#x), [сайт](https://x.example), [якорь](#h).\n' })), []);
});

test('ссылка на несуществующий файл падает', () => {
  const e = checkAll(repo({ 'docs/b.md': 'См. [нет](missing.md).\n' }));
  assert.equal(e.length, 1);
  assert.match(e[0], /docs\/b\.md:1.*несуществующий/);
});

test('ссылка из AGENTS.md и ссылка от корня проверяются', () => {
  assert.equal(checkAll(repo({ 'AGENTS.md': '[x](docs/nope.md)\n' })).length, 1);
  assert.equal(checkAll(repo({ 'docs/b.md': '[x](/docs/a.md)\n' })).length, 0);
});

test('ссылка за пределы репозитория падает', () => {
  const e = checkAll(repo({ 'docs/b.md': '[x](../../etc/passwd)\n' }));
  assert.match(e[0], /за пределы|несуществующий/);
});

test('ссылки в блоках кода не проверяются', () => {
  assert.deepEqual(checkAll(repo({ 'docs/b.md': '`[x](nope.md)`\n\n```\n[y](nope2.md)\n```\n' })), []);
});

test('буква ё падает, упоминание «ё» в кавычках допустимо', () => {
  const e = checkAll(repo({ 'docs/b.md': 'Он даёт.\n' }));
  assert.equal(e.length, 1);
  assert.match(e[0], /docs\/b\.md:1.*ё/);
  assert.deepEqual(checkAll(repo({ 'docs/b.md': 'Без буквы «ё».\n' })), []);
  assert.equal(checkAll(repo({ 'docs/b.md': 'Без «ё» но Ёж.\n' })).length, 1);
});

test('AGENTS.md больше 24 КБ падает с подсказкой', () => {
  const e = checkAll(repo({ 'AGENTS.md': 'x'.repeat(AGENTS_MAX_BYTES + 1) }));
  assert.equal(e.length, 1);
  assert.match(e[0], /вынести тематический раздел в docs\//);
  assert.deepEqual(checkAll(repo({ 'AGENTS.md': 'x'.repeat(AGENTS_MAX_BYTES) })), []);
});

test('дубль номера решения падает', () => {
  const e = checkAll(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n2. c\n3. d\n' }));
  assert.equal(e.length, 1);
  assert.match(e[0], /номер решения 2 уже занят/);
});

test('пропуск номера не ошибка, а предупреждение; нарушение порядка падает', () => {
  // У2 docs/REVIEW-TIERS.md: назначенный номер ждет свой PR, пропуск допустим
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' })), []);
  assert.deepEqual(decisionGaps(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n5. d\n' })), [
    'docs/DECISIONS.md:3: пропущен номер решения 3 (перед 5), ждет PR или освобожден',
    'docs/DECISIONS.md:3: пропущен номер решения 4 (перед 5), ждет PR или освобожден',
  ]);
  assert.match(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n3. c\n2. b\n' })).join('\n'), /3: номер 2 идет после 3: нарушен порядок/);
  assert.match(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n5. c\n4. b\n' })).join('\n'), /нарушен порядок/);
  const ok = Array.from({ length: 42 }, (_, i) => i + 1).filter((n) => n !== 40).map((n) => `${n}. x`).join('\n');
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': ok + '\n' })), []);
  assert.deepEqual(decisionGaps(repo({ 'docs/DECISIONS.md': ok + '\n' })), []);
});

test('дубль и пропуск вместе: дубль ошибка, пропуск предупреждение', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n3. b\n3. c\n' });
  const e = checkAll(root);
  assert.equal(e.length, 1);
  assert.match(e[0], /номер решения 3 уже занят строкой 2/);
  assert.deepEqual(decisionGaps(root), ['docs/DECISIONS.md:2: пропущен номер решения 2 (перед 3), ждет PR или освобожден']);
});

test('решение из базы пропало: ошибка; новый номер и пропуск: нет', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' });
  assert.deepEqual(lostDecisions(root, '1. a\n2. b\n3. c\n'), [
    'docs/DECISIONS.md: решение 3 есть в базе (main), а здесь пропало: потеряно при слиянии? Верните строку',
  ]);
  assert.deepEqual(lostDecisions(root, '1. a\n2. b\n'), []);
  assert.deepEqual(lostDecisions(root, ''), []);
});

test('командная строка: пропуск номера дает код 0 и ::warning::, пропажа решения из базы код 1', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' });
  const gap = cli(root);
  assert.equal(gap.status, 0, gap.stderr);
  assert.match(gap.stdout, /::warning::docs\/DECISIONS\.md:3: пропущен номер решения 3 \(перед 4\)/);
  const baseOk = join(root, 'base-ok.md');
  writeFileSync(baseOk, '1. a\n2. b\n');
  assert.equal(cli('--base-decisions', baseOk, root).status, 0);
  const baseLost = join(root, 'base-lost.md');
  writeFileSync(baseLost, '1. a\n2. b\n3. c\n');
  const lost = cli('--base-decisions', baseLost, root);
  assert.equal(lost.status, 1);
  assert.match(lost.stderr, /решение 3 есть в базе \(main\), а здесь пропало/);
  assert.notEqual(cli('--base-decisions', join(root, 'нет-файла.md'), root).status, 0);
  assert.equal(cli('--base-decisions').status, 2);
});
