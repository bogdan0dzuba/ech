// Граница текста статьи (исследование article-pilot-20261218, раздел 4): текст статьи в одном блоке
// id="echo_article", BlogPosting.@id и url указывают на этот блок, canonical и mainEntityOfPage без фрагмента.
// Заголовок «Article» или «echo_article» в тексте не отнимает имя блока и сохраняет свой якорь.
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseClientConfig, renderClientBlog } from '../lib/client-blog.mjs';
import { ARTICLE_BODY_ID, postPage, renderMarkdown } from '../lib/blog.mjs';
import { layout } from '../lib/layout.mjs';

const today = '2026-12-18';
const cfg = parseClientConfig({ client_id: 'c-demo1234', approved: {}, name: 'Демо', host: 'blog.example.test',
  site_url: 'https://example.test', metrika_id: '12345678' });
const TAIL = {
  none: '',
  article: '\n\n## Article\n\nТекст раздела.\n\n|A|B|\n|---|---|\n|1|2|\n\n[к разделу](#article)',
  reserved: '\n\n## echo_article\n\nТекст раздела.',
};
const count = (s, part) => s.split(part).length - 1;

function graphOf(page) {
  return JSON.parse(page.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1])['@graph'];
}

function checkPost(page, content) {
  const canonical = page.match(/rel="canonical" href="([^"]+)"/)[1];
  assert.ok(!canonical.includes('#'), 'canonical без фрагмента');
  const nodes = graphOf(page).filter((x) => x['@type'] === 'BlogPosting');
  assert.equal(nodes.length, 1, 'одна статья в разметке');
  assert.equal(nodes[0].mainEntityOfPage, canonical);
  assert.equal(nodes[0].url, `${canonical}#${ARTICLE_BODY_ID}`);
  assert.equal(nodes[0]['@id'], nodes[0].url);
  assert.equal(count(page, ` id="${ARTICLE_BODY_ID}"`), 1, 'один блок текста');
  const wrapped = `<div id="${ARTICLE_BODY_ID}">${content}</div>`;
  assert.equal(count(page, wrapped), 1, 'блок содержит ровно текст статьи');
  const [before, after] = page.split(wrapped);
  assert.match(before, /<h1>/, 'заголовок страницы до блока');
  assert.match(before, /<time datetime=/, 'дата до блока');
  assert.match(after, /^\s*(?:<aside [\s\S]*?<\/aside>\s*)?<hr>/, 'после блока следующий шаг и подвал');
  assert.match(after, /<\/article>/);
}

for (const size of [499, 500, 501, 1500]) {
  for (const [kind, tail] of Object.entries(TAIL)) {
    test(`граница статьи: текст ${size} символов, заголовок в тексте: ${kind}`, () => {
      const content = renderMarkdown('я'.repeat(size) + tail);
      const post = { slug: 'demo', title: 'Пример', description: 'Тест', date: today, updated: today,
        dateRu: today, updatedRu: today, content, words: 1 };
      const files = renderClientBlog(cfg, [post], { today, cssBase: '' });
      const page = files.get('demo/index.html');
      assert.equal(count(page, 'mc.yandex.ru/metrika/tag.js'), 1, 'один счетчик');
      assert.doesNotMatch(renderClientBlog({ ...cfg, metrikaId: '' }, [post], { today, cssBase: '' }).get('demo/index.html'),
        /metrika\/tag\.js/);
      for (const path of ['index.html', '404.html']) assert.doesNotMatch(files.get(path), / id="echo_article"/);
      for (const html of [page, layout(postPage(post))]) {
        checkPost(html, content);
        if (kind === 'article') {
          assert.equal(count(html, '<h2 id="article">Article</h2>'), 1, 'заголовок Article сохранил якорь');
          assert.match(html, /<a href="#article">к разделу<\/a>/);
        }
        if (kind === 'reserved') assert.equal(count(html, '<h2 id="echo-article">echo_article</h2>'), 1);
      }
    });
  }
}

test('граница статьи: имя блока одно и то же при правке текста', () => {
  const page = (md) => layout(postPage({ slug: 'demo', title: 'Пример', description: 'Тест', date: today,
    updated: today, dateRu: today, updatedRu: today, content: renderMarkdown(md), words: 1 }));
  const ids = ['Текст.', 'Текст.\n\n## Article\n\nЕще.'].map((md) =>
    graphOf(page(md)).find((x) => x['@type'] === 'BlogPosting')['@id']);
  assert.equal(ids[0], ids[1]);
});
