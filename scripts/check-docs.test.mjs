// Тесты проверки документов на подставных файлах: каждая проверка падает на нарушении (Issue #218).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { checkAll, AGENTS_MAX_BYTES } from './check-docs.mjs';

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

test('пропуск номера и нарушение порядка падают, известный пропуск 40 допустим', () => {
  assert.match(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' }))[0], /пропущен номер решения 3/);
  assert.match(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n3. c\n2. b\n' })).join('\n'), /порядок|пропущен/);
  const ok = Array.from({ length: 42 }, (_, i) => i + 1).filter((n) => n !== 40).map((n) => `${n}. x`).join('\n');
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': ok + '\n' })), []);
});
