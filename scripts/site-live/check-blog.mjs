// Проверка дерева статей блога echo-ai.tech перед сборкой site-live (решение 895, часть 5б), задание без секретов.
// Использование: node check-blog.mjs <каталог site выкатываемого кода> <каталог blog>
// Каждый файл разбирается тем же site/lib/blog.mjs, что соберет сайт (того же SHA кода); slug статьи равен имени файла
// (иначе адрес страницы не совпал бы с путем, который решал сервер, и чужой файл мог бы занять адрес нашей статьи).
// Код 0: все годно; 1: отказ (в выводе только имена файлов и правила, без текста статей).
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [siteDir, blogDir] = process.argv.slice(2);
if (!siteDir || !blogDir) { console.error('использование: check-blog.mjs <site> <blog>'); process.exit(2); }
const { parsePostFile, loadPosts } = await import(pathToFileURL(resolve(siteDir, 'lib', 'blog.mjs')).href);
const NAME = /^[a-z0-9]+(-[a-z0-9]+)*\.md$/;
let bad = 0;
let files = [];
try { files = readdirSync(blogDir).sort(); } catch { files = []; }
for (const f of files) {
  if (!NAME.test(f)) { console.error(`${f}: имя не blog/<slug>.md`); bad++; continue; }
  try {
    // дата «сегодня» далеко впереди: будущая дата статьи не ошибка, она просто скрыта до своего дня
    const { slug } = parsePostFile(f, readFileSync(join(blogDir, f), 'utf8'), '9999-12-31');
    if (slug !== f.slice(0, -3)) { console.error(`${f}: slug в шапке не равен имени файла`); bad++; }
  } catch (e) {
    console.error(String(e.message || e).split('\n')[0].slice(0, 300));
    bad++;
  }
}
if (!bad) {
  try { loadPosts(blogDir); } catch (e) { console.error(String(e.message || e).split('\n')[0].slice(0, 300)); bad++; }
}
if (bad) { console.error(`отказ: ${bad} файл(ов) не прошли проверку`); process.exit(1); }
console.log(`статей проверено: ${files.length}`);
