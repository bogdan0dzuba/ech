// Страницы отраслей: свой вид у каждой отрасли и раскладка текста по блокам (lib/industry/landing.mjs).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { INDUSTRY_NAMES } from '../lib/industries.mjs';
import { landing, parseSections } from '../lib/industry/landing.mjs';
import { LOOKS } from '../lib/industry/looks.mjs';
import { parseTextPage } from '../lib/text-pages.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const looks = [...LOOKS.values()];
const css = (key) => readFileSync(join(root, 'assets', 'industry', `${key}.css`), 'utf8');
const page = (industry, body) => parseTextPage('otrasl.md', `---
title: "Продвижение сайта отрасли: страница для проверки сборки"
description: "Страница для проверки сборки: какие блоки получаются из текста и что стоит на первом экране отрасли."
heading: "Продвижение отрасли"
short: "Отрасль"
updated: "2026-12-30"
industry: "${industry}"
---
${body}`);
const TEXT = `Первый абзац.

## Кто ищет

Вводная.

| Кто | Вопрос |
|---|---|
| Снабженец | Есть ли партия |

Вывод.

## Какие страницы нужны

- **Партии.** Объем и *срок*.
- **Доставка.** Куда везете.

## План

| Тема | Зачем | Состояние |
|---|---|---|
| Как выбрать | Главный вопрос | вышла |
| Что проверить | Приемка | на проверке |

## Порядок

1. Проверяем сайт.
2. Пишем.

## Нейросети

> Кого выбрать рядом?

## Что нужно

- Прайс.
- Человек на вопросы.

## Вопросы

### Нужен ли новый сайт?

Нет, работаем с \`вашим\`.

Второй абзац ответа.
`;

test('у каждой отрасли из меню свой вид, свои стили и свои слова', () => {
  assert.deepEqual([...LOOKS.keys()].sort(), [...INDUSTRY_NAMES].sort());
  // лишний файл вида или стилей означает забытую строку в looks.mjs
  const keys = looks.map((x) => x.key).sort();
  assert.deepEqual(readdirSync(join(root, 'lib', 'industry')).filter((f) => !['landing.mjs', 'looks.mjs'].includes(f)).map((f) => f.replace('.mjs', '')).sort(), keys);
  assert.deepEqual(readdirSync(join(root, 'assets', 'industry')).filter((f) => f !== 'base.css').map((f) => f.replace('.css', '')).sort(), keys);
  for (const [what, list] of [['ключ', keys], ['фон', looks.map((x) => css(x.key).match(/--i-top:([^;]+)/)[1])], ['призыв', looks.map((x) => x.strip[0])],
    ['последний призыв', looks.map((x) => x.final[0])], ['кнопка', looks.map((x) => x.button)], ['значок', looks.map((x) => x.icon)], ['строка плитки', looks.map((x) => x.line)]]) {
    assert.equal(new Set(list).size, looks.length, `${what}: повтор`);
  }
});

test('стили отрасли не задевают остальной сайт, шрифты лежат рядом', () => {
  const fonts = css('base').matchAll(/url\(\/fonts\/([a-z0-9-]+\.woff2)\)/g);
  for (const [, file] of fonts) assert.ok(existsSync(join(root, 'assets', 'fonts', file)), file);
  for (const { key, font } of looks) {
    if (font) assert.ok(existsSync(join(root, 'assets', 'fonts', `${font}.woff2`)), `${key}: ${font}`);
    assert.ok(!/https?:\/\/(?!www\.w3\.org)|@import/.test(css(key)), `${key}: чужой адрес в стилях`);
  }
});

test('страница: один h1, две формы, свои слова отрасли, разметка вопросов', () => {
  for (const look of looks) {
    const p = page(look.name, TEXT), built = landing(p, [p]), h = String(built.body);
    assert.equal(h.match(/<h1>/g).length, 1, look.key);
    assert.equal(h.match(/<form class="audit"/g).length, 2, look.key);
    assert.ok(h.includes(look.button) && h.includes(look.site), look.key);
    assert.ok(!/undefined|\[object|NaN|ё/i.test(h), `${look.key}: в разметке мусор`);
    const ids = [...h.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
    assert.equal(new Set(ids).size, ids.length, `${look.key}: повтор id`);
    assert.equal(h.match(/<dialog class="lead-dlg" id="lead"/g).length, 1, look.key);
    assert.deepEqual(built.fonts, look.font ? [look.font] : []);
    assert.deepEqual(built.styles, ['industry/base.css', `industry/${look.key}.css`]);
    assert.deepEqual(built.ld.at(-1).mainEntity.map((x) => [x.name, x.acceptedAnswer.text]), [['Нужен ли новый сайт?', 'Нет, работаем с вашим. Второй абзац ответа.']]);
  }
});

test('вид блока выбирает содержание, текст вокруг не теряется', () => {
  const { lead, sections } = parseSections(TEXT);
  assert.match(String(lead), /Первый абзац/);
  assert.deepEqual(sections.map((s) => s.kind), ['table', 'rows', 'plan', 'steps', 'chat', 'check', 'faq']);
  assert.match(String(sections[0].before), /Вводная/);
  assert.match(String(sections[0].after), /Вывод/);
  assert.deepEqual(sections[1].rows.map((r) => String(r.title)), ['Партии', 'Доставка']);
  assert.match(String(sections[1].rows[0].text), /Объем и <em>срок<\/em>/);
  const h = String(landing(page('Логистика', TEXT), []).body);
  for (const x of ['Снабженец', 'Вывод', 'на проверке', 'Пишем', 'Кого выбрать рядом?', 'Человек на вопросы']) assert.ok(h.includes(x), x);
  assert.match(h, /ваши-рейсы\.ru\/partii/); // «страниц» в заголовке раздела: карточки с адресами
  assert.match(h, /<td data-h="[^"]+">Снабженец<\/td>/); // подпись столбца: на телефоне шапки таблицы нет
  assert.match(h, /<small>Зачем: Приемка<\/small>/);
  assert.match(h, /Пример, данные условные/); // решение 2100, п. 4
  assert.match(h, /i-state-ok">вышла.*i-state-wait">на проверке/s);
  // обычный абзац с выделением остается текстом, одинаковые заголовки получают разные адреса
  const plain = parseSections('## Раз\n\n**Важно.** Один абзац.\n\n## Раз\n\nДва.\n').sections;
  assert.deepEqual(plain.map((s) => [s.id, s.kind]), [['raz', 'text'], ['raz-2', 'text']]);
});

test('текст, который не ложится в блок, остается на странице целиком', () => {
  const body = {
    'вложенный список': '- Прайс.\n  - МЕТКА\n- Фото.', 'второй абзац пункта': '1. Раз.\n\n   МЕТКА\n\n2. Два.', 'код в пункте': '- Раз.\n\n  ```\n  МЕТКА\n  ```\n- Два.',
    'список в цитате': '> - МЕТКА', 'два абзаца цитаты': '> Раз\n>\n> МЕТКА', 'после цитаты': '> Раз\n\nМЕТКА', 'после шагов': '1. Раз.\n2. Два.\n\nМЕТКА', 'после перечня': '- Раз.\n- Два.\n\nМЕТКА',
    'после строк': '- **Раз.** два\n\nМЕТКА', 'две таблицы': '| а | б |\n|---|---|\n| 1 | 2 |\n\n| в | г |\n|---|---|\n| 3 | МЕТКА |', 'два списка': '- Раз.\n\nИ.\n\n1. МЕТКА',
    'вопрос под таблицей': '| а | б |\n|---|---|\n| 1 | 2 |\n\n### МЕТКА\n\nОтвет.', 'четвертый уровень': '### Вопрос\n\n#### МЕТКА\n\nОтвет.', 'название без точки': '- **Раз** два\n- **МЕТКА** три',
  };
  for (const [what, md] of Object.entries(body)) assert.ok(String(landing(page('Логистика', `## Раздел\n\n${md}\n`), []).body).includes('МЕТКА'), what);
  assert.equal(parseSections('## Р\n\n- **Если у вас продукт,** ищут задачу.\n- **Если студия,** ищут подрядчика.\n').sections[0].kind, 'check');
  assert.deepEqual(parseSections('## Audit\n\nа\n\n## Lead\n\nб\n\n## Main\n\nв\n').sections.map((s) => s.id), ['audit-2-2', 'lead-2', 'main-2']);
  // адреса полей формы и окна заявки заняты: раздел с таким именем их не перехватит
  for (const id of ['lead-contact', 'lead-mail', 'audit-url']) assert.equal(parseSections(`## ${id}\n\nа\n`).sections[0].id, `${id}-2`);
});

test('опасного из текста в блоках нет', () => {
  const h = String(landing(page('Логистика', 'Лид.\n\n## Кто & что\n\n- **[a](javascript:alert(1)).** [b](//evil.ru)\n- **c.** d\n\n## Вопросы\n\n### [q](javascript:x)\n\nОтвет.\n'), []).body);
  assert.ok(!/javascript:|\/\/evil/.test(h));
  assert.match(h, /Кто &amp; что/);
});
