// Разбираются ли текстовые страницы (site/pages) кодом сайта, под который идет сборка: node check-pages.mjs SITE PAGES.
// Код 0: да; 2: этот код сайта текстовых страниц еще не знает; 1: разбор не прошел (причина в журнале).
import { existsSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [site, pages] = process.argv.slice(2).map((p) => resolve(p));
const lib = join(site, 'lib', 'text-pages.mjs');
if (!existsSync(lib)) process.exit(2);
try {
  const { loadTextPages } = await import(pathToFileURL(lib).href);
  console.log(`текстовых страниц: ${loadTextPages(pages).length}`);
} catch (e) {
  console.error(`::error::${String(e.message).replace(/[\r\n]+/g, ' ').slice(0, 500)}`);
  process.exit(1);
}
