// Инструкции клиенту «Как подключить сайт» (lib/connect-guide.mjs). Названия кнопок сверяет app/tests/test_connect_guide.py.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { connectGuidePages, GUIDES } from '../lib/connect-guide.mjs';
import { layout } from '../lib/layout.mjs';

const dir = new URL('../assets/podklyuchenie/', import.meta.url);
const pages = connectGuidePages();

test('по одной странице на тип сайта, в поиск не идут, ссылки на соседние работают', () => {
  assert.deepEqual(pages.map((p) => p.path), ['/podklyuchenie/wordpress/', '/podklyuchenie/tilda/', '/podklyuchenie/drugoy/']);
  for (const p of pages) {
    assert.match(layout(p), /<meta name="robots" content="noindex/);
    for (const [, to] of String(p.body).matchAll(/href="(\/podklyuchenie\/[^"]+)"/g)) assert.ok(pages.some((x) => x.path === to), to);
  }
});

test('снимки есть, размеры в разметке верные, лишних файлов нет', () => {
  const used = new Set();
  for (const p of pages) {
    for (const [, name, w, h, alt] of String(p.body).matchAll(/<img src="\/podklyuchenie\/([^"]+)" width="([\d.]+)" height="([\d.]+)" alt="([^"]*)"/g)) {
      const png = readFileSync(new URL(name, dir));
      assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [w * 2, h * 2], name);
      assert.ok(alt.length > 10, name);
      used.add(name);
    }
  }
  assert.deepEqual([...used].sort(), readdirSync(dir).sort());
});

test('первые шаги у всех одни, дальше свое: плагин только у WordPress, код только у остальных', () => {
  const titles = Object.fromEntries(GUIDES.map((g) => [g.kind, g.steps.map((s) => s.title)]));
  for (const t of Object.values(titles)) assert.deepEqual(t.slice(0, 3), ['Яндекс', 'Google', 'Telegram']);
  assert.ok(titles.wordpress.includes('Плагин') && !titles.wordpress.includes('Код на сайт'));
  assert.deepEqual(GUIDES.filter((g) => titles[g.kind].includes('Сайт на GitHub')).map((g) => g.kind), ['drugoy']); // у WordPress и Тильды такого шага на странице нет
  for (const k of ['tilda', 'drugoy']) assert.ok(!titles[k].includes('Плагин') && titles[k].includes('Код на сайт'));
});
