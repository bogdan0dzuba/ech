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
    try {
      const png = cover.coverPng(post);
      files.set(path, png);
      // отпечаток в адресе: соцсети держат картинку по адресу, после смены заголовка возьмут новую
      post.image = { path: `${path}?v=${createHash('sha256').update(png).digest('hex').slice(0, 8)}`, ...cover.COVER };
      const scene = `${dir(post.slug)}/scene.png`; // та же картинка без заголовка, в текст статьи для Дзена
      files.set(scene, cover.coverPng(post, { bare: true }));
      post.scene = scene;
    } catch (e) {
      console.log(`::warning::статья ${post.slug} без ${post.image ? 'картинки в тексте для Дзена' : 'своей картинки'}: ${line(e)}`);
    }
  }
  return files;
}
