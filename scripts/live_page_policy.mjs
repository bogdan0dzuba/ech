// Живая проверка политики содержимого страниц (scripts/live_checks_public.sh, docs/PAGE-POLICY.md): заголовок сервера
// разрешает встроенный код той самой страницы, которую сервер отдал. Запуск: node live_page_policy.mjs ЗАГОЛОВКИ СТРАНИЦА
// Печатает «результат|подробности».
import { readFileSync } from 'node:fs';
import { scriptHashes } from '../site/lib/csp.mjs';

function verdict(headers, page) {
  const status = [...headers.matchAll(/^HTTP\/\S+ (\d{3})/gm)].pop()?.[1];
  if (status !== '200') return `не прошло|страница не открылась, код ${status ?? 'нет ответа'}`;
  const found = [...headers.matchAll(/^(content-security-policy(?:-report-only)?): *(\S.*)$/gim)];
  if (!found.length) return 'не прошло|заголовка нет или он пустой: защиты страниц нет';
  if (found.length > 1) return 'не прошло|заголовков политики больше одного';
  const [, name, policy] = found[0];
  if (/report-only/i.test(name)) return 'не прошло|режим отчета: политика ничего не запрещает';
  const allowed = /(?:^|; )script-src ([^;]*)/.exec(policy)?.[1].split(' ') ?? [];
  if (allowed.some((v) => /unsafe|\*/.test(v))) return 'не прошло|разрешен любой код';
  const hashes = scriptHashes(page);
  if (!hashes.length || hashes.some((h) => !allowed.includes(h))) return 'не прошло|встроенный код страницы не разрешен';
  return `прошло|действует, встроенный код страницы разрешен (${hashes.length})`;
}
let line;
try { line = verdict(readFileSync(process.argv[2], 'utf8').replaceAll('\r', ''), readFileSync(process.argv[3], 'utf8')); } catch (e) { line = `не прошло|${e.message.replace(/[|\n]/g, ' ').slice(0, 200)}`; }
console.log(line);
