// Блог клиента на его поддомене (Issue #105).
// node client-blog.mjs --config client.json --articles content/<клиент> --out /var/lib/echo-blogs [--today ГГГГ-ММ-ДД]
// Пишет файлы в <out>/sites/<client_id>/ и привязывает host через <out>/hosts/<host>. Повторный запуск безопасен.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseClientConfig, loadClientPosts, publishClientBlog } from './lib/client-blog.mjs';
import { moscowToday, validDate } from './lib/blog.mjs';

// Каталоги и файлы должны читаться Caddy (другой пользователь): права не зависят от umask запускающего.
process.umask(0o022);

const root = dirname(fileURLToPath(import.meta.url));

function args(argv) {
  const a = {};
  for (let i = 0; i < argv.length; i += 2) {
    const k = argv[i];
    if (!/^--(config|articles|out|today)$/.test(k) || argv[i + 1] == null) throw new Error(`неизвестный или неполный параметр «${k}»`);
    a[k.slice(2)] = argv[i + 1];
  }
  for (const k of ['config', 'articles', 'out']) if (!a[k]) throw new Error(`не задан --${k}`);
  return a;
}

try {
  const a = args(process.argv.slice(2));
  const today = a.today || moscowToday();
  if (!validDate(today)) throw new Error(`--today «${today}» не дата ГГГГ-ММ-ДД`);
  let json;
  try { json = JSON.parse(readFileSync(a.config, 'utf8')); } catch (e) { throw new Error(`настройки клиента не прочитаны: ${e.message}`); }
  const cfg = parseClientConfig(json);
  const { posts, skipped } = loadClientPosts(a.articles, cfg, today);
  const cssBase = readFileSync(join(root, 'client-assets', 'blog.css'), 'utf8');
  const r = publishClientBlog(cfg, posts, { root: a.out, today, cssBase });
  for (const s of skipped) console.log(`пропущена ${s.slug}: ${s.reason}`);
  console.log(`Блог ${cfg.host} (клиент ${cfg.clientId}): статей ${posts.length}, записано файлов ${r.written}, без изменений ${r.unchanged}, удалено ${r.removed}`);
} catch (e) {
  console.error(`Ошибка: ${e.message}`);
  process.exit(1);
}
