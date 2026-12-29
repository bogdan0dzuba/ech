// Своя картинка карточки у каждой статьи (Issue #1771): размер, предмет по теме, заголовок помещается, отказ не роняет сборку.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { COVER, coverLines, coverPng, coverScene } from '../lib/cover.mjs';
import { postCovers } from '../lib/post-covers.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const size = (png) => [png.subarray(1, 4).toString(), png.readUInt32BE(16), png.readUInt32BE(20)];

test('в сборке у статьи своя картинка 16:9 не уже 1200, у остальных страниц прежняя', () => {
  const out = mkdtempSync(join(tmpdir(), 'echo-cover-'));
  execFileSync('node', [join(root, 'build.mjs')], { stdio: 'pipe', env: { PATH: process.env.PATH, SITE_OUT: out, BUILD_DATE: '2026-12-08',
    BLOG_DIR: join(root, 'test', 'fixtures', 'blog'), UPDATES_DIR: join(root, 'test', 'fixtures', 'updates') } });
  const page = readFileSync(join(out, 'blog/primer-stati/index.html'), 'utf8');
  const url = page.match(/<meta property="og:image" content="([^"]+)">/)[1];
  assert.match(url, /^https:\/\/echo-ai\.tech\/blog\/primer-stati\/cover\.png\?v=[0-9a-f]{8}$/);
  assert.ok(page.includes('<meta property="og:image:width" content="1200">') && page.includes('<meta property="og:image:height" content="675">'));
  const ld = JSON.parse(page.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)[1])['@graph'];
  assert.equal(ld.find((x) => x['@type'] === 'BlogPosting').image, url);
  assert.deepEqual(size(readFileSync(join(out, 'blog/primer-stati/cover.png'))), ['PNG', COVER.width, COVER.height]);
  assert.match(readFileSync(join(out, 'index.html'), 'utf8'), /og:image" content="https:\/\/echo-ai\.tech\/og\.png\?v=3"/);
});

test('предмет подходит к теме, картинка у статьи всегда одна и та же', () => {
  for (const [title, scenes] of [
    ['Как перенести сайт на новый домен без потери страниц', ['truck']],
    ['Как найти дубли адресов экспертных материалов сайта', ['twins']],
    ['Свое SEO или агентство для малого бизнеса: как выбрать', ['team', 'scales']],
    ['Заголовок без единого знакомого слова в нашем словаре', ['steps', 'lens', 'checklist', 'signpost']],
  ]) assert.ok(scenes.includes(coverScene(title, 'a')), title);
  const post = { title: 'Как перенести сайт на новый домен без потери страниц', slug: 'perenos' };
  assert.deepEqual(coverPng(post), coverPng(post));
});

test('заголовок помещается целиком и крупно, вторая часть выделена, разметка в нем не ломает картинку', () => {
  for (const title of ['Как провести технический аудит небольшого сайта: чек-лист', 'Автоматизированное многоканальное микрофинансирование юрлиц']) {
    const { size: px, lines } = coverLines(title);
    assert.equal(lines.map((l) => l.text).join(' '), title);
    assert.ok(px >= 40 && lines.length <= 7, `${title}: ${px}, строк ${lines.length}`);
    assert.equal(lines.at(-1).bright, title.includes(': '));
  }
  assert.throws(() => coverLines('а'.repeat(60)), /не помещается/);
  assert.throws(() => coverLines('Скидки 🙂 на сайт'), /нет знаков «🙂»/); // иначе вместо знака прямоугольник
  assert.equal(size(coverPng({ title: 'Скидки <b> & "кавычки" в заголовке: что значит {a}', slug: 'x' }))[0], 'PNG');
});

test('нет модуля рисования или заголовок не помещается: статья с общей картинкой, соседние со своей', async () => {
  const posts = () => [{ slug: 'plohaya', title: 'а'.repeat(60) }, { slug: 'horoshaya', title: 'Как перенести сайт на новый домен' }];
  const both = posts();
  assert.deepEqual([...(await postCovers(both)).keys()], ['/blog/plohaya/scene.png', '/blog/horoshaya/scene.png', '/blog/horoshaya/cover.png']);
  assert.deepEqual(both.map((p) => p.image?.path), [undefined, both[1].image.path]);
  assert.match(both[1].image.path, /^\/blog\/horoshaya\/cover\.png\?v=/);
  const lib = await import('../lib/cover.mjs');
  const half = [posts()[1]];
  await postCovers(half, async () => ({ ...lib, coverPng: (p, o) => { if (o?.bare) throw new Error('нет предмета'); return lib.coverPng(p); } }));
  assert.ok(half[0].image && !half[0].scene, 'сбой картинки для Дзена не отнимает обложку у страницы');
  const none = posts();
  assert.equal((await postCovers(none, () => Promise.reject(new Error('нет модуля')))).size, 0);
  assert.ok(none.every((p) => !p.image));
});
