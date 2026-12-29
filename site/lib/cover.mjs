// Картинка карточки статьи (og:image): заголовок крупно и предмет по теме. Рисуется при сборке сайта, без сети и моделей.
// Предметы, цвета и шрифт те же, что у обложек постов (app/echo_api/publishing/covers.py): site/covers/ это копия
// app/echo_api/assets/covers/, потому что сборка в CI видит только каталог site. Равенство копий держит app/tests/test_covers.py.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Resvg } from '@resvg/resvg-js';
import { esc } from './html.mjs';

const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'covers');
const BOOK = JSON.parse(readFileSync(join(dir, 'scenes.json'), 'utf8'));
const FONT = { loadSystemFonts: false, fontFiles: [join(dir, 'Manrope-ExtraBold.ttf')], defaultFontFamily: 'Manrope' };
export const COVER = { width: 1200, height: 675 }; // 16:9 и не уже 1200: такую картинку поиск показывает крупно
const VIEW = { width: 1280, height: 720 };
const BOX = { width: 560, height: 600 };
const LINE = 1.14;
const KNOWN = /[0-9A-Za-zА-Яа-я ,.:;?!%&<>{}"'«»()+\-–—№/…]/g; // знаки, которые есть в шрифте

// Предмет по словам заголовка: первое подошедшее правило. Ничего не подошло: один из общих предметов по адресу статьи.
const RULES = [
  [/подрядчик|агентств|своими силами|копирайтер/, ['team', 'scales']],
  [/перенес|переезд|переход на/, ['truck']],
  [/дубл|копи[ияй]/, ['twins']],
  [/цена|стоимост|бюджет|расчет|сколько стоит/, ['money']],
  [/чек-лист|перечень|матриц|шаблон/, ['checklist']],
  [/срок|когда|устаревш|обновлять/, ['clock', 'calendar']],
  [/ссылк|источник|кейс|документ/, ['papers']],
  [/аудит|проверить|найти|отличить/, ['lens']],
  [/настро|подготовить|микроразметк/, ['repair']],
  [/нейросет| ии\b|geo/, ['robot']],
  [/заявк|клиент|звонк/, ['phone']],
  [/вопрос|запрос/, ['question']],
  [/доступ|безопасност|пароль/, ['lock']],
  [/регион|город|карт[аыу]/, ['map']],
  [/ или |выбрать|отличаются/, ['signpost', 'scales']],
  [/план|шаг|порядок/, ['steps']],
];
const COMMON = ['steps', 'lens', 'checklist', 'signpost'];

const number = (key) => parseInt(createHash('sha256').update(key).digest('hex').slice(0, 12), 16);

export function coverScene(title, slug) {
  const text = ` ${title.toLowerCase()} `;
  const fit = (RULES.find(([re]) => re.test(text)) || [null, COMMON])[1];
  return fit[number(slug) % fit.length];
}

const svg = (inner, { width, height } = VIEW) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}">${inner}</svg>`;
const widths = new Map(); // ширина слова при размере 100
function measure(word) {
  if (!widths.has(word)) {
    const box = new Resvg(svg(`<text x="0" y="200" font-family="Manrope" font-size="100">${esc(word)}</text>`), { font: FONT }).getBBox();
    if (!box?.width) throw new Error('шрифт картинки не загружен'); // иначе вышла бы картинка без заголовка
    widths.set(word, box.width);
  }
  return widths.get(word);
}

// Заголовок самым крупным шрифтом, при котором он входит в поле. После двоеточия текст выделен цветом.
export function coverLines(title) {
  const odd = title.replace(KNOWN, '');
  if (odd) throw new Error(`картинка статьи: в шрифте нет знаков «${odd}»`);
  const cut = title.indexOf(': ');
  const parts = cut > 0 ? [title.slice(0, cut + 1), title.slice(cut + 2)] : [title];
  for (let size = 92; size >= 40; size -= 2) {
    const lines = [];
    const long = (s) => s.split(' ').reduce((sum, w) => sum + measure(w) + 30, -30) * size / 100;
    parts.forEach((part, bright) => {
      let line = '';
      for (const word of part.split(/\s+/).filter(Boolean)) {
        const next = line ? `${line} ${word}` : word;
        if (line && long(next) > BOX.width) { lines.push({ text: line, bright: bright === 1 }); line = word; } else line = next;
      }
      lines.push({ text: line, bright: bright === 1 });
    });
    if (lines.length * size * LINE <= BOX.height && lines.every((l) => long(l.text) <= BOX.width)) return { size, lines };
  }
  throw new Error(`картинка статьи: заголовок «${title}» не помещается`);
}

// bare: только предмет посередине, без заголовка. Такая картинка стоит в тексте статьи в Дзене, где заголовок уже над ней.
export function coverPng({ title, slug }, { bare = false } = {}) {
  const n = number(slug);
  const names = Object.keys(BOOK.palettes).sort();
  const colors = { ...BOOK.common, ...BOOK.palettes[names[n % names.length]] };
  const right = Math.floor(n / 7) % 2 === 1;
  const back = [
    `<circle cx="${right ? 935 : 345}" cy="380" r="400" fill="${colors.bg2}"/>`,
    `<path d="${right ? 'M690 0H1280V720H590Z' : 'M0 0H690L590 720H0Z'}" fill="${colors.bg2}"/>`,
    `<rect y="470" width="1280" height="250" fill="${colors.bg2}"/>`,
  ][Math.floor(n / 31) % 3];
  const scene = BOOK.scenes[coverScene(title, slug)].svg.join('').replace(/\{(\w+)\}/g, (_, c) => colors[c]);
  const { size, lines } = bare ? { size: 0, lines: [] } : coverLines(title);
  const top = (VIEW.height - lines.length * size * LINE) / 2;
  const text = lines.map((l, i) => `<text x="${right ? 56 : 676}" y="${(top + (i + 0.5) * size * LINE + size * 0.35).toFixed(1)}" font-family="Manrope" font-size="${size}" fill="${l.bright ? colors.accent : colors.ink}">${esc(l.text)}</text>`).join('');
  const image = svg(`<rect width="1280" height="720" fill="${colors.bg}"/>${back}<g transform="translate(${bare ? 345 : right ? 650 : 40} 70)" stroke-linecap="round" stroke-linejoin="round">${scene}</g>${text}`);
  return new Resvg(image, { font: FONT, fitTo: { mode: 'width', value: COVER.width } }).render().asPng();
}
