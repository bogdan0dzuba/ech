import { createHash } from 'node:crypto';

// Своя картинка карточки у каждой статьи блога: post.image и байты по адресу файла. Модуль рисования двоичный, поэтому
// грузится здесь: не загрузился или не нарисовал, статья выходит с общей картинкой сайта, а сборка не падает.
const line = (e) => String(e.message).split('\n')[0]; // предупреждение журнала Actions это одна строка

export async function postCovers(posts, load = () => import('./cover.mjs'), dir = (slug) => `/blog/${slug}`) {
  const files = new Map();
  let cover;
  try {
    cover = await load();
  } catch (e) {
    console.log(`::warning::картинки статей не рисуются, у статей общая картинка сайта: ${line(e)}`);
    return files;
  }
  for (const post of posts) {
    const path = `${dir(post.slug)}/cover.png`;
    // картинка без заголовка для ленты Дзена: ей не нужен шрифт, поэтому она есть и там, где заголовок не нарисовать («10 м²»)
    const scene = `${dir(post.slug)}/scene.png`;
    try {
      files.set(scene, cover.coverPng(post, { bare: true }));
      post.scene = scene;
    } catch (e) {
      console.log(`::warning::статья ${post.slug} без картинки в тексте для Дзена: ${line(e)}`);
    }
    try {
      const png = cover.coverPng(post);
      files.set(path, png);
      // отпечаток в адресе: соцсети держат картинку по адресу, после смены заголовка возьмут новую
      post.image = { path: `${path}?v=${createHash('sha256').update(png).digest('hex').slice(0, 8)}`, ...cover.COVER };
    } catch (e) {
      console.log(`::warning::статья ${post.slug} без своей картинки: ${line(e)}`);
    }
  }
  return files;
}
