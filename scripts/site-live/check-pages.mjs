// Собирается ли сайт с этими текстовыми страницами (site/pages) кодом, под который идет сборка: node check-pages.mjs SITE PAGES.
// Код 0: да; 2: этот код сайта текстовых страниц еще не знает; 1: разбор или пробная сборка не прошли (причина в журнале).
// Пробная сборка без статей: адрес страницы может быть занят страницей, которую прежний код собирал сам.
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [site, pages] = process.argv.slice(2).map((p) => resolve(p));
const lib = join(site, 'lib', 'text-pages.mjs');
if (!existsSync(lib)) process.exit(2);
const tmp = mkdtempSync(join(tmpdir(), 'pages-'));
try {
  const { loadTextPages } = await import(pathToFileURL(lib).href);
  console.log(`текстовых страниц: ${loadTextPages(pages).length}`);
  mkdirSync(join(tmp, 'blog'));
  const r = spawnSync(process.execPath, ['build.mjs'], {
    cwd: site, encoding: 'utf8', env: { ...process.env, BLOG_DIR: join(tmp, 'blog'), PAGES_DIR: pages, SITE_OUT: join(tmp, 'site') },
  });
  if (r.status !== 0) throw new Error((r.stderr.match(/^\w*Error: .*$/m) || ['пробная сборка сайта не прошла'])[0]);
} catch (e) {
  console.error(`::error::${String(e.message).replace(/[\r\n]+/g, ' ').slice(0, 500)}`);
  process.exitCode = 1;
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
