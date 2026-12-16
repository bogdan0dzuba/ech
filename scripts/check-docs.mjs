#!/usr/bin/env node
// Проверка документов (Issue #218): ссылки, буква «ё», размер AGENTS.md, номера решений. Без сети и нейросети.
// Запуск: node scripts/check-docs.mjs [--base-decisions <файл DECISIONS.md базы>] [корень репозитория]
// --base-decisions: docs/DECISIONS.md базы (в CI вершина main для PR, прежний коммит для push в main): номер решения,
// который есть в базе и пропал здесь, ошибка (решение потеряно при разрешении конфликта слияния).
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const AGENTS_MAX_BYTES = 24 * 1024;
// Номера, пропущенные в docs/DECISIONS.md исторически (номер 40 не занимали): о них не предупреждаем.
export const KNOWN_GAPS = new Set([40]);
// Пропуск номера решения не ошибка (docs/REVIEW-TIERS.md, У2: назначенный номер не меняется, пропуск из-за
// задержанного PR допустим), а предупреждение: номер может ждать еще не влитый PR. Ошибки только дубль и порядок.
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

function numbersOf(text) {
  const nums = [];
  text.split('\n').forEach((l, i) => {
    const m = /^(\d+)\.\s/.exec(l);
    if (m) nums.push([Number(m[1]), i + 1]);
  });
  return nums;
}

function decisionNumbers(root) {
  const p = join(root, 'docs', 'DECISIONS.md');
  if (!existsSync(p)) return [];
  return numbersOf(readFileSync(p, 'utf8'));
}

// Номера решений базы, которых нет в этой версии: ошибка. Пропуск номера допустим (У2), а пропажа уже влитого нет.
export function lostDecisions(root, baseText) {
  const have = new Set(decisionNumbers(root).map(([n]) => n));
  const lost = [...new Set(numbersOf(baseText).map(([n]) => n))].filter((n) => !have.has(n)).sort((a, b) => a - b);
  return lost.map((n) => `docs/DECISIONS.md: решение ${n} есть в базе (main), а здесь пропало: потеряно при слиянии? Верните строку`);
}

export function checkDecisions(root) {
  const nums = decisionNumbers(root);
  const errors = [];
  const seen = new Map();
  for (const [n, line] of nums) {
    if (seen.has(n)) errors.push(`docs/DECISIONS.md:${line}: номер решения ${n} уже занят строкой ${seen.get(n)}`);
    else seen.set(n, line);
  }
  let prev = 0;
  for (const [n, line] of nums) {
    if (seen.get(n) !== line) continue;
    if (n < prev) errors.push(`docs/DECISIONS.md:${line}: номер ${n} идет после ${prev}: нарушен порядок`);
    prev = Math.max(prev, n);
  }
  return errors;
}

// Пропущенные номера (кроме KNOWN_GAPS): предупреждения, код выхода не меняют.
export function decisionGaps(root) {
  const nums = decisionNumbers(root);
  const first = new Map();
  for (const [n, line] of nums) if (!first.has(n)) first.set(n, line);
  const warnings = [];
  let prev = 0;
  for (const [n, line] of nums) {
    if (first.get(n) !== line) continue;
    for (let k = prev + 1; k < n; k++) {
      if (!KNOWN_GAPS.has(k)) warnings.push(`docs/DECISIONS.md:${line}: пропущен номер решения ${k} (перед ${n}), ждет PR или освобожден`);
    }
    prev = Math.max(prev, n);
  }
  return warnings;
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
  const args = process.argv.slice(2);
  let baseFile = null;
  const i = args.indexOf('--base-decisions');
  if (i !== -1) {
    baseFile = args[i + 1];
    if (!baseFile) { console.error('--base-decisions: нужен путь к файлу'); process.exit(2); }
    args.splice(i, 2);
  }
  const root = resolve(args[0] ?? join(dirname(fileURLToPath(import.meta.url)), '..'));
  const errors = checkAll(root);
  // файл базы обязан читаться: без него пропажа решения не ловится, молча не пропускаем
  if (baseFile !== null) errors.push(...lostDecisions(root, readFileSync(baseFile, 'utf8')));
  // предупреждения в журнал и аннотацией GitHub (GitHub показывает не больше 10 на шаг, полный список в журнале), без ошибки
  for (const w of decisionGaps(root)) console.log(`::warning::${w}`);
  if (errors.length) {
    console.error(errors.join('\n'));
    console.error(`Нарушений: ${errors.length}`);
    process.exit(1);
  }
  console.log('Документы: нарушений нет.');
}
