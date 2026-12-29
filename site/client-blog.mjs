// Блог клиента на его поддомене (Issue #105).
// node client-blog.mjs --config client.json --posts posts.json --out /var/lib/echo-blogs [--today ГГГГ-ММ-ДД]
// client.json: элемент выгрузки `echo-ctl blog-export`; posts.json: выгрузка `echo-ctl blog-articles <клиент>` (html статей из
// базы, Issue #620). Пишет файлы в <out>/sites/<client_id>/ и привязывает host через <out>/hosts/<host>. Повторный запуск безопасен.
// Вывод: строки «пропущена <slug>: ...» (не согласована), «неисправна <slug>: ...» (запись выгрузки не прошла проверку, блог
// собран без нее) и итог «Блог ...: статей N, неисправных M, ...». Код 1 только когда блог не собран.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { clientCovers, parseClientConfig, loadClientPosts, publishClientBlog } from './lib/client-blog.mjs';
import { moscowToday, validDate } from './lib/blog.mjs';

// Каталоги и файлы должны читаться Caddy (другой пользователь): права не зависят от umask запускающего.
process.umask(0o022);

const root = dirname(fileURLToPath(import.meta.url));

function args(argv) {
  const a = {};
  for (let i = 0; i < argv.length; i += 2) {
    const k = argv[i];
    if (!/^--(config|posts|out|today)$/.test(k) || argv[i + 1] == null) throw new Error(`неизвестный или неполный параметр «${k}»`);
    a[k.slice(2)] = argv[i + 1];
  }
  for (const k of ['config', 'posts', 'out']) if (!a[k]) throw new Error(`не задан --${k}`);
  return a;
}

try {
  const a = args(process.argv.slice(2));
  const today = a.today || moscowToday();
  if (!validDate(today)) throw new Error(`--today «${today}» не дата ГГГГ-ММ-ДД`);
  let json;
  try { json = JSON.parse(readFileSync(a.config, 'utf8')); } catch (e) { throw new Error(`настройки клиента не прочитаны: ${e.message}`); }
  const cfg = parseClientConfig(json);
  let data;
  try { data = JSON.parse(readFileSync(a.posts, 'utf8')); } catch (e) { throw new Error(`статьи не прочитаны: ${e.message}`); }
  const { posts, skipped, broken } = loadClientPosts(data, cfg);
  const cssBase = readFileSync(join(root, 'client-assets', 'blog.css'), 'utf8');
  const r = publishClientBlog(cfg, posts, { root: a.out, today, cssBase, covers: await clientCovers(cfg, posts) });
  for (const s of skipped) console.log(`пропущена ${s.slug}: ${s.reason}`);
  for (const s of broken) console.log(`неисправна ${s.slug}: ${s.reason}`);
  console.log(`Блог ${cfg.host} (клиент ${cfg.clientId}): статей ${posts.length}, неисправных ${broken.length}, записано файлов ${r.written}, без изменений ${r.unchanged}, удалено ${r.removed}`);
} catch (e) {
  console.error(`Ошибка: ${e.message}`);
  process.exit(1);
}
