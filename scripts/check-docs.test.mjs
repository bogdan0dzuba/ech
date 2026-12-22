// Тесты проверки документов на подставных файлах: каждая проверка падает на нарушении (Issue #218).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { execFileSync, spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { checkAll, checkPrChanges, decisionGaps, lostDecisions, AGENTS_MAX_BYTES, LEGACY_MAX } from './check-docs.mjs';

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

test('пропуск номера старой нумерации и порядок не ошибки, пропуск предупреждение; известный пропуск 40 и номера открытых PR тихие', () => {
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' })), []);
  assert.deepEqual(decisionGaps(repo({ 'docs/DECISIONS.md': '1. a\n2. b\n5. d\n' })), [
    'docs/DECISIONS.md: пропущен номер решения 3',
    'docs/DECISIONS.md: пропущен номер решения 4',
  ]);
  // позднее влитое решение старой нумерации ложится в конец: порядок не проверяется
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': '1. a\n3. c\n2. b\n' })), []);
  const ok = Array.from({ length: 42 }, (_, i) => i + 1).filter((n) => n !== 40).map((n) => `${n}. x`).join('\n');
  assert.deepEqual(decisionGaps(repo({ 'docs/DECISIONS.md': ok + '\n' })), []);
  const w = decisionGaps(repo({ 'docs/DECISIONS.md': '1. a\n152. b\n153. c\n154. d\n157. e\n' })).join('\n');
  assert.doesNotMatch(w, /решения (40|155|156|158|160)$/m);
  assert.match(w, /решения 151$/m);
  assert.match(w, /решения 41$/m);
});

test('дубль и пропуск вместе: дубль ошибка, пропуск предупреждение', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n3. b\n3. c\n' });
  const e = checkAll(root);
  assert.equal(e.length, 1);
  assert.match(e[0], /номер решения 3 уже занят строкой 2/);
  assert.deepEqual(decisionGaps(root), ['docs/DECISIONS.md: пропущен номер решения 2']);
});

const OLD = '1. a\n2. b\n3. c\n';
const file = (n, text = `${n}. 16.12.2026. Решение.\n`) => ({ [`docs/decisions/${n}.md`]: text });

test('новое решение: файл docs/decisions/<номер PR>.md проходит', () => {
  assert.deepEqual(checkAll(repo(file(745))), []);
  assert.deepEqual(checkAll(repo({ ...file(745), ...file(746) })), []);
});

test('файл решения: имя, номер, первая строка', () => {
  assert.match(checkAll(repo({ 'docs/decisions/x.md': '1. a\n' }))[0], /имя файла решения/);
  assert.match(checkAll(repo({ 'docs/decisions/0745.md': '745. a\n' }))[0], /имя файла решения/);
  // заглушка до номера PR: только с явным признаком своей проверки
  const draft = repo({ 'docs/decisions/__PR__.md': '__PR__. a\n' });
  assert.match(checkAll(draft)[0], /имя файла решения/);
  process.env.ECHO_DRAFT_DECISION = '1';
  try { assert.deepEqual(checkAll(draft), []); } finally { delete process.env.ECHO_DRAFT_DECISION; }
  assert.match(checkAll(repo(file(745, '746. не тот номер\n')))[0], /файл начинается строкой/);
  assert.match(checkAll(repo(file(745, '\n\nТекст без номера\n')))[0], /файл начинается строкой/);
  assert.match(checkAll(repo(file(LEGACY_MAX, `${LEGACY_MAX}. a\n`)))[0], /историческая нумерация/);
  assert.match(checkAll(repo(file(2)))[0], /историческая нумерация|уже занят/);
});

test('файл решения с номером из DECISIONS.md и решение выше 163 в общем файле падают', () => {
  const root = repo({ 'docs/DECISIONS.md': OLD + '800. a\n', ...file(800) });
  const e = checkAll(root).join('\n');
  assert.match(e, /решение 800 записано в общий файл/);
  assert.match(e, /номер решения 800 уже занят строкой 4/);
});

// Проверка по git: настоящий репозиторий, база это коммит до PR.
function gitRepo(baseFiles, prFiles, removed = []) {
  const root = repo(baseFiles);
  const run = (...a) => execFileSync('git', a, { cwd: root, encoding: 'utf8' });
  run('init', '-q'); run('config', 'user.email', 'a@b.c'); run('config', 'user.name', 'a');
  run('add', '-A'); run('commit', '-qm', 'base');
  const base = run('rev-parse', 'HEAD').trim();
  for (const r of removed) rmSync(join(root, r));
  for (const [name, text] of Object.entries(prFiles)) {
    const p = join(root, name);
    mkdirSync(join(p, '..'), { recursive: true });
    writeFileSync(p, text);
  }
  run('add', '-A'); run('commit', '-qm', 'pr', '--allow-empty');
  return { root, base };
}

test('PR: файл решения с номером PR проходит, с чужим номером падает', () => {
  const ok = gitRepo({}, file(745));
  assert.deepEqual(checkPrChanges(ok.root, { base: ok.base, pr: 745 }), []);
  const bad = gitRepo({}, file(745));
  assert.match(checkPrChanges(bad.root, { base: bad.base, pr: '746' })[0], /номер решения 745, а номер этого PR 746/);
});

test('PR: два новых решения, удаление решения, правка влитого', () => {
  const two = gitRepo({}, { ...file(745), ...file(746) });
  assert.match(checkPrChanges(two.root, { base: two.base, pr: 745 }).join('\n'), /вводит 2 решений/);
  const del = gitRepo(file(700), {}, ['docs/decisions/700.md']);
  assert.match(checkPrChanges(del.root, { base: del.base, pr: 745 })[0], /решение не удаляется/);
  const edit = gitRepo(file(700), file(700, '700. 16.12.2026. Решение, правка.\n'));
  assert.deepEqual(checkPrChanges(edit.root, { base: edit.base, pr: 745 }), []);
});

test('PR: DECISIONS.md, новый номер только из ожидающих PR, правка и удаление строки', () => {
  const add = gitRepo({}, { 'docs/DECISIONS.md': OLD + '4. d\n' });
  assert.match(checkPrChanges(add.root, { base: add.base, pr: 745 })[0], /новая строка с номером 4/);
  const pending = gitRepo({}, { 'docs/DECISIONS.md': OLD + '160. d\n' });
  assert.deepEqual(checkPrChanges(pending.root, { base: pending.base, pr: 714 }), []);
  // номер из списка годится только PR, которому он назначен
  assert.match(checkPrChanges(pending.root, { base: pending.base, pr: 745 })[0], /номер 160 заявлен PR 714, а не этим PR 745/);
  const high = gitRepo({}, { 'docs/DECISIONS.md': OLD + '164. d\n' });
  assert.deepEqual(checkPrChanges(high.root, { base: high.base, pr: 727 }), []);
  assert.match(checkPrChanges(high.root, { base: high.base, pr: 735 })[0], /заявлен PR 727/);
  const edit = gitRepo({}, { 'docs/DECISIONS.md': '1. a\n2. b правка\n3. c\n' });
  assert.deepEqual(checkPrChanges(edit.root, { base: edit.base, pr: 745 }), []);
  const del = gitRepo({}, { 'docs/DECISIONS.md': '1. a\n3. c\n' });
  assert.match(checkPrChanges(del.root, { base: del.base, pr: 745 })[0], /решение 2 удалено или перенумеровано/);
  const renum = gitRepo({}, { 'docs/DECISIONS.md': '1. a\n2. b\n163. c\n' });
  assert.match(checkPrChanges(renum.root, { base: renum.base, pr: 745 }).join('\n'), /решение 3 удалено/);
});

test('PR: нет базы в git это ошибка, а не тихий пропуск', () => {
  const r = gitRepo({}, {});
  assert.match(checkPrChanges(r.root, { base: 'HEAD^^^', pr: 745 })[0], /не удалось сравнить с базой/);
});

// Запуск как команда: неизвестные аргументы и не корень репозитория это код 2, а не «нарушений нет».
const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), 'check-docs.mjs');
// Окружение без переменных CI (ECHO_PR_NUMBER, ECHO_DOCS_BASE): в CI на pull_request они заданы и включили бы сверку по git в каталоге без git.
const cleanEnv = () => {
  const env = { ...process.env };
  delete env.ECHO_PR_NUMBER;
  delete env.ECHO_DOCS_BASE;
  return env;
};
const run = (...args) => spawnSync('node', [SCRIPT, ...args], { encoding: 'utf8', env: cleanEnv() });

test('запуск: чистый корень код 0, неизвестный аргумент и не корень код 2', () => {
  const root = repo({});
  assert.equal(run(root).status, 0);
  const flag = run('--unknown', join(root, 'docs', 'DECISIONS.md'));
  assert.equal(flag.status, 2);
  assert.match(flag.stderr, /Неизвестные аргументы/);
  assert.equal(run(root, root).status, 2);
  const nothing = mkdtempSync(join(tmpdir(), 'docs-empty-'));
  const r = run(nothing);
  assert.equal(r.status, 2);
  assert.match(r.stderr, /не корень репозитория/);
});

test('запуск с ECHO_PR_NUMBER и ECHO_DOCS_BASE: чужой номер PR падает, свой проходит', () => {
  const g = gitRepo({}, file(745));
  const env = { ...cleanEnv(), ECHO_PR_NUMBER: '746', ECHO_DOCS_BASE: g.base };
  const r = spawnSync('node', [SCRIPT, g.root], { encoding: 'utf8', env });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /номер решения 745, а номер этого PR 746/);
  const ok = spawnSync('node', [SCRIPT, g.root], { encoding: 'utf8', env: { ...env, ECHO_PR_NUMBER: '745' } });
  assert.equal(ok.status, 0);
});

test('PR: строка списка вместе с файлом решения и несколько строк списка: больше одного решения', () => {
  const both = gitRepo({}, { 'docs/DECISIONS.md': OLD + '155. d\n', ...file(697) });
  assert.match(checkPrChanges(both.root, { base: both.base, pr: 697 }).join('\n'), /вводит 2 решений/);
  const three = gitRepo({}, { 'docs/DECISIONS.md': OLD + '155. d\n156. e\n158. f\n' });
  const e = checkPrChanges(three.root, { base: three.base, pr: 697 }).join('\n');
  assert.match(e, /номер 156 заявлен PR 698/);
  assert.match(e, /номер 158 заявлен PR 700/);
  assert.match(e, /вводит 3 решений/);
});

test('PR: удаление решений не скрывается атрибутом -diff и NUL в файле', () => {
  const many = Array.from({ length: 30 }, (_, i) => `${i + 1}. решение ${i + 1}`).join('\n') + '\n';
  const cut = '1. решение 1\n';
  for (const extra of [{ '.gitattributes': 'docs/DECISIONS.md -diff\n' }, { '.gitattributes': 'docs/DECISIONS.md binary\n' }]) {
    const g = gitRepo({ 'docs/DECISIONS.md': many }, { 'docs/DECISIONS.md': cut, ...extra });
    const e = checkPrChanges(g.root, { base: g.base, pr: 745 });
    assert.equal(e.length, 29);
    assert.match(e[0], /решение 2 удалено/);
  }
  const nul = gitRepo({ 'docs/DECISIONS.md': many }, { 'docs/DECISIONS.md': cut + '\u0000' });
  assert.equal(checkPrChanges(nul.root, { base: nul.base, pr: 745 }).length, 29);
});

test('PR: переименование файла решения это удаление и добавление, а не тихая замена', () => {
  // Текст длинный, чтобы git опознал переименование (сходство выше половины), только первая строка отличается номером.
  const text = '700. 16.12.2026. Решение.\n' + 'Почему: длинное объяснение причины решения, которое одинаково в обоих файлах.\n'.repeat(10);
  const g = gitRepo(file(700, text), { 'docs/decisions/745.md': text.replace('700.', '745.') }, ['docs/decisions/700.md']);
  assert.match(checkPrChanges(g.root, { base: g.base, pr: 745 }).join('\n'), /решение не удаляется/);
});

test('PR: каталог решений другого регистра не обходит проверку', () => {
  const g = gitRepo({}, { 'docs/Decisions/745.md': '745. a\n' });
  assert.match(checkAll(g.root).join('\n'), /каталог решений называется docs\/decisions/);
  assert.match(checkPrChanges(g.root, { base: g.base, pr: 746 }).join('\n'), /номер решения 745, а номер этого PR 746/);
});

test('файл решения: пустые строки перед номером и вторая строка с номером падают, пустые строки в конце допустимы', () => {
  assert.match(checkAll(repo(file(745, '\n745. a\n')))[0], /без пустых строк перед ней/);
  assert.match(checkAll(repo(file(745, '745. a\n746. b\n')))[0], /строка начинается с номера и точки/);
  assert.deepEqual(checkAll(repo(file(745, '745. a\n\nвторой абзац (1) и (2)\n\n'))), []);
});

test('решение из базы пропало: ошибка; новый номер и пропуск: нет (PR 727)', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' });
  assert.deepEqual(lostDecisions(root, '1. a\n2. b\n3. c\n'), [
    'docs/DECISIONS.md: решение 3 есть в базе (main), а здесь пропало: потеряно при слиянии? Верните строку',
  ]);
  assert.deepEqual(lostDecisions(root, '1. a\n2. b\n'), []);
  assert.deepEqual(lostDecisions(root, ''), []);
});

test('запуск: --base-decisions проверяет пропажу, без файла и без пути код 2', () => {
  const root = repo({ 'docs/DECISIONS.md': '1. a\n2. b\n4. d\n' });
  const baseOk = join(root, 'base-ok.md');
  writeFileSync(baseOk, '1. a\n2. b\n');
  assert.equal(run('--base-decisions', baseOk, root).status, 0);
  const baseLost = join(root, 'base-lost.md');
  writeFileSync(baseLost, '1. a\n2. b\n3. c\n');
  const lost = run('--base-decisions', baseLost, root);
  assert.equal(lost.status, 1);
  assert.match(lost.stderr, /решение 3 есть в базе \(main\), а здесь пропало/);
  assert.notEqual(run('--base-decisions', join(root, 'нет-файла.md'), root).status, 0);
  assert.equal(run('--base-decisions').status, 2);
});

test('граница старой нумерации 165: 164 и 165 в DECISIONS.md допустимы (PR 727 и 735), 166 нет', () => {
  assert.equal(LEGACY_MAX, 165);
  assert.deepEqual(checkAll(repo({ 'docs/DECISIONS.md': OLD + '164. a\n165. b\n' })), []);
  assert.match(checkAll(repo({ 'docs/DECISIONS.md': OLD + '164. a\n165. b\n166. c\n' })).join('\n'), /решение 166 записано в общий файл/);
  assert.match(checkAll(repo(file(165, '165. a\n'))).join('\n'), /историческая нумерация/);
  assert.deepEqual(checkAll(repo(file(166, '166. a\n'))), []);
});

test('PR: сбой чтения DECISIONS.md в базе или в HEAD это ошибка, а не пустой набор', () => {
  const g = gitRepo({}, {});
  const git = (args) => {
    if (args[0] === 'show') throw new Error('fatal: path does not exist');
    return execFileSync('git', args, { cwd: g.root, encoding: 'utf8' });
  };
  assert.match(checkPrChanges(g.root, { base: g.base, pr: 745, git })[0], /не удалось сравнить с базой.*path does not exist/);
});
