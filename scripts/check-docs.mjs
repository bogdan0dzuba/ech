#!/usr/bin/env node
// Проверка документов (Issue #218): ссылки, буква «ё», размер AGENTS.md, номера решений. Без сети и нейросети.
// Запуск: node scripts/check-docs.mjs [корень репозитория]
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const AGENTS_MAX_BYTES = 24 * 1024;
// Номера, пропущенные в docs/DECISIONS.md исторически (номер 40 не занимали).
export const KNOWN_GAPS = new Set([40]);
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

export function checkDecisions(root) {
  const p = join(root, 'docs', 'DECISIONS.md');
  if (!existsSync(p)) return [];
  const errors = [];
  const nums = [];
  readFileSync(p, 'utf8').split('\n').forEach((l, i) => {
    const m = /^(\d+)\.\s/.exec(l);
    if (m) nums.push([Number(m[1]), i + 1]);
  });
  const seen = new Map();
  for (const [n, line] of nums) {
    if (seen.has(n)) errors.push(`docs/DECISIONS.md:${line}: номер решения ${n} уже занят строкой ${seen.get(n)}`);
    else seen.set(n, line);
  }
  let prev = 0;
  for (const [n, line] of nums) {
    if (seen.get(n) !== line) continue;
    for (let k = prev + 1; k < n; k++) {
      if (!KNOWN_GAPS.has(k)) errors.push(`docs/DECISIONS.md:${line}: пропущен номер решения ${k} (перед ${n})`);
    }
    if (n < prev) errors.push(`docs/DECISIONS.md:${line}: номер ${n} идет после ${prev}: нарушен порядок`);
    prev = Math.max(prev, n);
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
  const root = resolve(process.argv[2] ?? join(dirname(fileURLToPath(import.meta.url)), '..'));
  const errors = checkAll(root);
  if (errors.length) {
    console.error(errors.join('\n'));
    console.error(`Нарушений: ${errors.length}`);
    process.exit(1);
  }
  console.log('Документы: нарушений нет.');
}
