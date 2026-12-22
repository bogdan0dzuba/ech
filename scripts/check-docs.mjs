#!/usr/bin/env node
// Проверка документов (Issue #218): ссылки, буква «ё», размер AGENTS.md, номера решений. Без сети и нейросети.
// Запуск: node scripts/check-docs.mjs [--base-decisions <файл DECISIONS.md базы>] [корень репозитория]
// --base-decisions: docs/DECISIONS.md базы (в CI вершина main для PR, прежний коммит для push в main): номер решения,
// который есть в базе и пропал здесь, ошибка (решение потеряно при разрешении конфликта слияния, PR 727).
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

export const AGENTS_MAX_BYTES = 24 * 1024;
// Номера, пропущенные в docs/DECISIONS.md: 40 не занимали; 162 был заявлен PR 718, закрытым без слияния (заменен
// PR 1228 с файлом решения).
export const KNOWN_GAPS = new Set([40, 162]);
// Правило о букве «ё» само называет букву в кавычках-«ёлочках»: такое упоминание допустимо.
const YO_MENTION = /«[ёЁ]»/g;

function walk(dir, out) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (name.endsWith('.md')) out.push(p);
  }
  return out;
}

export function docFiles(root) {
  const files = [];
  for (const f of ['AGENTS.md', 'CLAUDE.md']) if (existsSync(join(root, f))) files.push(join(root, f));
  if (existsSync(join(root, 'docs'))) walk(join(root, 'docs'), files);
  return files;
}

function stripCode(text) {
  // ссылки внутри блоков кода и встроенного кода не проверяются: это примеры
  return text.replace(/```[\s\S]*?```/g, (m) => m.replace(/[^\n]/g, ' ')).replace(/`[^`\n]*`/g, (m) => ' '.repeat(m.length));
}

export function checkLinks(root, file, text) {
  const errors = [];
  const body = stripCode(text);
  const re = /!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)[^)]*\)|^\s{0,3}\[[^\]\n]+\]:\s*<?(\S+)/gm;
  for (const m of body.matchAll(re)) {
    let target = m[1] ?? m[2];
    if (!target || target.startsWith('#') || /^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith('//')) continue;
    target = target.split('#')[0].split('?')[0];
    if (!target) continue;
    try { target = decodeURIComponent(target); } catch { /* оставляем как есть */ }
    const abs = target.startsWith('/') ? join(root, target) : resolve(dirname(file), target);
    const rel = relative(root, abs);
    const line = body.slice(0, m.index).split('\n').length;
    if (rel.startsWith('..') || resolve(abs).split(sep).includes('..')) {
      errors.push(`${relative(root, file)}:${line}: ссылка ${m[1] ?? m[2]} ведет за пределы репозитория`);
    } else if (!existsSync(abs)) {
      errors.push(`${relative(root, file)}:${line}: ссылка ${m[1] ?? m[2]} ведет на несуществующий файл`);
    }
  }
  return errors;
}

export function checkYo(root, file, text) {
  const errors = [];
  text.split('\n').forEach((l, i) => {
    if (/[ёЁ]/.test(l.replace(YO_MENTION, ''))) errors.push(`${relative(root, file)}:${i + 1}: буква «ё» не используется`);
  });
  return errors;
}

export function checkAgentsSize(root) {
  const p = join(root, 'AGENTS.md');
  if (!existsSync(p)) return [];
  const size = statSync(p).size;
  return size > AGENTS_MAX_BYTES
    ? [`AGENTS.md: ${size} байт, больше ${AGENTS_MAX_BYTES} (24 КБ): вынести тематический раздел в docs/`]
    : [];
}

// Нумерация решений (Issue #635, docs/COORDINATION.md, раздел 6).
// До LEGACY_MAX включительно решения идут по порядку в docs/DECISIONS.md (историческая нумерация, не меняется).
// Новое решение лежит отдельным файлом docs/decisions/<номер PR>.md: номер PR уникален в GitHub, очереди номеров нет,
// два PR не правят один файл, поэтому не конфликтуют и не перенумеровываются.
export const LEGACY_MAX = 165;
// Номера старой нумерации, заявленные на 16.12.2026 открытыми PR: номер -> номера PR, которым он разрешен (до слияния).
// Чужому PR номер из списка не годится. Влитый номер из списка не убирают (дубль ловит проверка уникальности);
// закрытый без слияния PR убирают. Спор за номер (163 у PR 726 (влит) и PR 732, 734) проигрывает сливаемый позже: он переносит строку в файл.
export const LEGACY_PENDING = new Map([
  [155, [697]], [156, [698]], [158, [700]], [160, [714]],
  [163, [726]], [164, [727]], [165, [735]],
]);
const DECISION_DIR = join('docs', 'decisions');

function numbersOf(text) {
  const nums = [];
  text.split('\n').forEach((l, i) => {
    const m = /^(\d+)\.\s/.exec(l);
    if (m) nums.push([Number(m[1]), i + 1]);
  });
  return nums;
}

function legacyNumbers(root) {
  const p = join(root, 'docs', 'DECISIONS.md');
  if (!existsSync(p)) return [];
  const nums = [];
  readFileSync(p, 'utf8').split('\n').forEach((l, i) => {
    const m = /^(\d+)\.\s/.exec(l);
    if (m) nums.push([Number(m[1]), i + 1]);
  });
  return nums;
}

function decisionFiles(root) {
  const dir = join(root, DECISION_DIR);
  return existsSync(dir) ? readdirSync(dir).sort() : [];
}

// Номера решений базы, которых нет в этой версии DECISIONS.md: ошибка (пропуск номера допустим, пропажа влитого нет).
export function lostDecisions(root, baseText) {
  const have = new Set(legacyNumbers(root).map(([n]) => n));
  const lost = [...new Set(numbersOf(baseText).map(([n]) => n))].filter((n) => !have.has(n)).sort((a, b) => a - b);
  return lost.map((n) => `docs/DECISIONS.md: решение ${n} есть в базе (main), а здесь пропало: потеряно при слиянии? Верните строку`);
}

export function checkDecisions(root) {
  const errors = [];
  const seen = new Map();
  for (const [n, line] of legacyNumbers(root)) {
    if (seen.has(n)) errors.push(`docs/DECISIONS.md:${line}: номер решения ${n} уже занят строкой ${seen.get(n)}`);
    else seen.set(n, line);
    if (n > LEGACY_MAX) {
      errors.push(`docs/DECISIONS.md:${line}: решение ${n} записано в общий файл; после ${LEGACY_MAX} новое решение это файл docs/decisions/<номер PR>.md`);
    }
  }
  for (const name of decisionFiles(root)) {
    const file = `docs/decisions/${name}`;
    // номера PR еще нет (scripts/open_pr.py подставит его): только для своей проверки до PR, в CI это нарушение
    if (name === '__PR__.md' && process.env.ECHO_DRAFT_DECISION === '1') continue;
    const m = /^([1-9]\d*)\.md$/.exec(name);
    if (!m) {
      errors.push(`${file}: имя файла решения должно быть <номер PR>.md`);
      continue;
    }
    const n = Number(m[1]);
    if (n <= LEGACY_MAX) errors.push(`${file}: номера до ${LEGACY_MAX} занимает историческая нумерация DECISIONS.md, номер файла это номер PR`);
    if (seen.has(n)) errors.push(`${file}: номер решения ${n} уже занят строкой ${seen.get(n)} в docs/DECISIONS.md`);
    const lines = readFileSync(join(root, DECISION_DIR, name), 'utf8').split('\n');
    if (!new RegExp(`^${n}\\.\\s`).test(lines[0] ?? '')) errors.push(`${file}:1: файл начинается строкой «${n}. » (дата, текст решения), как строка DECISIONS.md, без пустых строк перед ней`);
    lines.forEach((l, i) => {
      if (i > 0 && /^\d+\.\s/.test(l)) errors.push(`${file}:${i + 1}: строка начинается с номера и точки: номера решений ищут по таким строкам, в тексте решения пишите (1), (2)`);
    });
  }
  const docs = join(root, 'docs');
  if (existsSync(docs)) {
    for (const d of readdirSync(docs)) {
      if (d.toLowerCase() === 'decisions' && d !== 'decisions') errors.push(`docs/${d}: каталог решений называется docs/decisions (регистр важен для проверок)`);
    }
  }
  return errors;
}

// Пропущенные номера старой нумерации (кроме KNOWN_GAPS и номеров открытых PR): предупреждения, код выхода не меняют.
export function decisionGaps(root) {
  const nums = legacyNumbers(root).filter(([n]) => n <= LEGACY_MAX);
  const have = new Set(nums.map(([n]) => n));
  const warnings = [];
  const top = Math.max(0, ...have);
  for (let k = 1; k < top; k++) {
    if (!have.has(k) && !KNOWN_GAPS.has(k) && !LEGACY_PENDING.has(k)) warnings.push(`docs/DECISIONS.md: пропущен номер решения ${k}`);
  }
  return warnings;
}

// Проверка изменений PR по git (только в CI на pull_request; база это первый родитель слияния PR с main):
// новое решение это ровно один новый файл docs/decisions/<номер этого PR>.md (или, пока номер заявлен, одна строка
// DECISIONS.md с номером из LEGACY_PENDING для этого PR); влитые решения не удаляются и не меняют номер (правка текста
// допустима). Номера сравниваются по содержимому файла в базе и в HEAD (git show), а не по разбору патча: атрибуты
// `-diff`, `binary` и NUL в файле патч скрывают.
export function checkPrChanges(root, { base, pr, git = (args) => execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }) }) {
  const errors = [];
  let status;
  let before;
  let after;
  const show = (rev) => git(['show', `${rev}:docs/DECISIONS.md`]);
  try {
    status = git(['diff', '--name-status', '--no-renames', base, 'HEAD', '--', 'docs']);
    // сбой чтения файла в базе или в HEAD это ошибка, а не пустой набор: иначе пропажа решений не ловилась бы
    before = new Set(numbersOf(show(base)).map(([n]) => n));
    after = new Set(numbersOf(show('HEAD')).map(([n]) => n));
  } catch (e) {
    return [`не удалось сравнить с базой ${base}: ${String(e.message ?? e).split('\n')[0]} (в CI нужен fetch-depth: 2)`];
  }
  const added = [];
  for (const l of status.split('\n').filter(Boolean)) {
    const [st, path] = l.split('\t');
    if (!/^docs\/decisions\//i.test(path)) continue;
    if (st === 'D') errors.push(`${path}: решение не удаляется; отмена и замена это новое решение со ссылкой на старое`);
    if (st === 'A') added.push(path);
  }
  for (const path of added) {
    const m = /^docs\/decisions\/(\d+)\.md$/i.exec(path);
    if (m && Number(m[1]) !== Number(pr)) errors.push(`${path}: номер решения ${m[1]}, а номер этого PR ${pr}: файл называется по номеру PR`);
  }
  const fresh = [...after].filter((n) => !before.has(n)).sort((a, b) => a - b);
  const lost = [...before].filter((n) => !after.has(n)).sort((a, b) => a - b);
  for (const n of lost) errors.push(`docs/DECISIONS.md: решение ${n} удалено или перенумеровано: влитые решения не меняют номер`);
  for (const n of fresh) {
    const owners = LEGACY_PENDING.get(n);
    if (!owners) errors.push(`docs/DECISIONS.md: новая строка с номером ${n}: новое решение это файл docs/decisions/${pr}.md`);
    else if (!owners.includes(Number(pr))) errors.push(`docs/DECISIONS.md: номер ${n} заявлен PR ${owners.join(', ')}, а не этим PR ${pr}`);
  }
  if (added.length + fresh.length > 1) {
    errors.push(`PR вводит ${added.length + fresh.length} решений (${[...added, ...fresh.map((n) => `строка ${n}`)].join(', ')}): одно решение на PR, остальное пунктами того же решения`);
  }
  return errors;
}

export function checkAll(root) {
  const errors = [];
  for (const f of docFiles(root)) {
    const text = readFileSync(f, 'utf8');
    errors.push(...checkLinks(root, f, text), ...checkYo(root, f, text));
  }
  errors.push(...checkAgentsSize(root), ...checkDecisions(root));
  return errors;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  // Неизвестный аргумент и корень без AGENTS.md и docs/ это ошибка запуска (код 2): пустой набор файлов не должен давать «нарушений нет».
  const args = process.argv.slice(2);
  let baseFile = null;
  const bi = args.indexOf('--base-decisions');
  if (bi !== -1) {
    baseFile = args[bi + 1];
    if (!baseFile || baseFile.startsWith('-')) { console.error('--base-decisions: нужен путь к файлу'); process.exit(2); }
    args.splice(bi, 2);
  }
  if (args.length > 1 || args.some((a) => a.startsWith('-'))) {
    console.error(`Неизвестные аргументы: ${args.join(' ')}. Запуск: node scripts/check-docs.mjs [--base-decisions <файл>] [корень репозитория]`);
    process.exit(2);
  }
  const root = resolve(args[0] ?? join(dirname(fileURLToPath(import.meta.url)), '..'));
  if (!existsSync(join(root, 'AGENTS.md')) || !existsSync(join(root, 'docs'))) {
    console.error(`${root}: не корень репозитория (нет AGENTS.md или docs/): проверять нечего`);
    process.exit(2);
  }
  const errors = checkAll(root);
  // файл базы обязан читаться: без него пропажа решения не ловится, молча не пропускаем
  if (baseFile !== null) errors.push(...lostDecisions(root, readFileSync(baseFile, 'utf8')));
  // В CI на pull_request заданы ECHO_PR_NUMBER и ECHO_DOCS_BASE (первый родитель слияния): проверяется номер решения PR.
  const pr = process.env.ECHO_PR_NUMBER;
  const base = process.env.ECHO_DOCS_BASE;
  if (pr && base) errors.push(...checkPrChanges(root, { base, pr }));
  else console.log('Номер решения PR не сверен: нет ECHO_PR_NUMBER и ECHO_DOCS_BASE (проверяет CI на pull_request).');
  // предупреждения в журнал и аннотацией GitHub, без ошибки
  for (const w of decisionGaps(root)) console.log(`::warning::${w}`);
  if (errors.length) {
    console.error(errors.join('\n'));
    console.error(`Нарушений: ${errors.length}`);
    process.exit(1);
  }
  console.log('Документы: нарушений нет.');
}
