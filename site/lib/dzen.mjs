import { Marked } from 'marked';
import { SITE } from '../config.mjs';
import { safeUrl } from './blog.mjs';
import { esc } from './html.mjs';
import { abs } from './layout.mjs';

// Лента /dzen.xml: полные статьи блога для канала Дзена, отдельно от постов Telegram (docs/research/dzen-rss.md).
// Дзен показывает в тексте только p, a, b, i, u, s, h1-h4, blockquote, ul, ol, li, img, figure, figcaption: остальное переводим
// сами, иначе таблица пропала бы. Статья в Дзене закрыта от поиска (noindex): в выдаче остается страница сайта.
export const DZEN_ITEMS = 50;
const UTM = 'utm_source=dzen&utm_medium=social&utm_campaign=echo';

// Приглашение к себе («закажите аудит у Echo AI») в соцсети могут счесть рекламой без пометки (решение 1875, п. 4): на сайте
// предложение остается, в Дзен не идет. Ссылка на форму аудита это приглашение при любых словах. Рассказ об услуге и совет
// читателю («закажите выгрузку у хостинга») не трогаем.
// Рядом с призывом безопасна только ссылка на пользу: «начните с целей, порядок в [статье](https://echo-ai.tech/blog/...)» это
// совет. Любая другая наша страница (главная, контакты, услуга под отрасль) это уже приглашение.
const FORM = /href="https?:\/\/(?:[\w-]+\.)*echo-ai\.tech\/?(?:\?[^"#]*)?#audit(?![\w-])/i;
const OUR_DOOR = /href="https?:\/\/(?:[\w-]+\.)*echo-ai\.tech(?!\/(?:blog|podklyuchenie|obnovleniya)\/)/i;
const CALL = /(?<![а-я])(?:закажите|заказывайте|запишитесь|зарегистрируйтесь|оставьте|отправьте|получите|обратитесь|обращайтесь|напишите|пишите|позвоните|звоните|свяжитесь|попробуйте|подключите|подключитесь|начните|воспользуйтесь|приходите|сообщите|уточните)(?![а-я])|скидк|промокод|распродаж/i;
const OURS = /echo[ -]?ai/i;
const TO_US = /(?<![а-я«])(?:напишите|пишите|позвоните|звоните|обратитесь|обращайтесь|приходите)\s+(?:к\s+)?нам(?![а-я])|(?<![а-я«])свяжитесь\s+с\s+нами|(?<![а-я«])(?:по)?звоните(?:\s+по\s+(?:номеру|телефону))?[\s:,]*\+?[78][\s(-]*\d{3}/i;
const isPitch = (h) => FORM.test(h) || TO_US.test(h) || (CALL.test(h) && (OURS.test(plain(h)) || OUR_DOOR.test(h)));
const balanced = (h) => ['a', 'b', 'i', 's'].every((t) => h.split(`<${t}>`).length + h.split(`<${t} `).length - 1 === h.split(`</${t}>`).length);
export function withoutPitch(h) {
  const said = h.split(/(?<=[.!?])\s+(?=(?:<[^>]+>)?[«А-ЯA-Z])/);
  const kept = said.filter((x) => !isPitch(x));
  if (kept.length === said.length) return h;
  // абзац начинался с приглашения или выделение тянется на несколько предложений: остаток без него непонятен, убираем целиком
  return kept[0] === said[0] && kept.every(balanced) ? kept.join(' ') : '';
}

const plain = (h) => h.replace(/<[^>]+>/g, '').trim();
const unbold = (h) => h.replace(/<\/?b>/g, '');
const FIGURE = /<figure><img [^>]*>(?:<figcaption>([^<]*)<\/figcaption>)?<\/figure>/g;
const inText = (h) => h.replace(FIGURE, (_, alt) => alt || ''); // внутри строки, пункта и ячейки картинку заменяет ее подпись

// Строка таблицы это пункт: первый столбец жирным, дальше «подпись столбца: значение». Столбцы шаблона, пустые во всех строках,
// называем под списком: на них ссылается текст статьи.
function tableList(head, rows) {
  const cols = head.map((label, i) => ({ label: unbold(label), i })).slice(1);
  const blank = cols.filter(({ label, i }) => plain(label) && rows.every((r) => !plain(r[i])));
  const used = cols.filter((c) => !blank.includes(c));
  const items = rows.map((r) => {
    // подпись единственного столбца у каждой строки только мешает
    const text = used.filter(({ i }) => plain(r[i])).map(({ label, i }) => (used.length > 1 && plain(label) ? `${label}: ${r[i]}` : r[i])).join('; ');
    if (!plain(r[0])) return text;
    const end = !text || /[.?!:…]$/.test(plain(r[0])) ? '' : used.length > 1 ? '.' : ':';
    return `<b>${unbold(r[0])}</b>${end}${text ? ` ${text}` : ''}`;
  }).filter((x) => x && !isPitch(x));
  if (!items.length) return '';
  return `<ul>${items.map((x) => `<li>${x}</li>`).join('')}</ul>\n${blank.length ? `<p>Заполните сами: ${blank.map((c) => c.label).join(', ')}.</p>\n` : ''}`;
}

const marked = new Marked({
  gfm: true,
  renderer: {
    html({ text }) { return esc(text); },
    hr() { return ''; },
    br() { return ' '; },
    checkbox() { return ''; },
    strong({ tokens }) { return `<b>${this.parser.parseInline(tokens)}</b>`; },
    em({ tokens }) { return `<i>${this.parser.parseInline(tokens)}</i>`; },
    del({ tokens }) { return `<s>${this.parser.parseInline(tokens)}</s>`; },
    codespan({ text }) { return esc(text); },
    code({ text }) { return `<blockquote>${text.split('\n').filter((l) => l.trim()).map((l) => `<p>${esc(l)}</p>`).join('')}</blockquote>\n`; },
    link({ href, tokens }) {
      const text = inText(this.parser.parseInline(tokens));
      // якорь этой же страницы, почта и телефон в Дзене никуда не ведут
      if (!safeUrl(href) || !/^(https?:\/\/|\/)/i.test(href)) return text;
      return `<a href="${esc(href.startsWith('/') ? abs(href) : href)}">${text}</a>`;
    },
    image({ href, text }) {
      if (!safeUrl(href) || !/^(https?:\/\/|\/)/i.test(href)) return esc(text);
      return `<figure><img src="${esc(href.startsWith('/') ? abs(href) : href)}">${text ? `<figcaption>${esc(text)}</figcaption>` : ''}</figure>`;
    },
    heading({ tokens, depth }) {
      const text = unbold(inText(this.parser.parseInline(tokens)));
      const d = Math.min(depth, 4);
      return isPitch(text) ? '' : `<h${d}>${text}</h${d}>\n`;
    },
    paragraph({ tokens }) {
      const inner = this.parser.parseInline(tokens);
      const figures = [...inner.matchAll(FIGURE)].map((m) => `${m[0]}\n`);
      const text = withoutPitch(inner.replace(FIGURE, ' ').replace(/ {2,}/g, ' ').trim()); // картинка стоит своим блоком после абзаца
      return `${text ? `<p>${text}</p>\n` : ''}${figures.join('')}`;
    },
    listitem(item) {
      const nested = item.tokens.filter((t) => t.type === 'list');
      const own = inText(item.tokens.filter((t) => t.type !== 'list').map((t) => this.parser.parse([t], false)).join(' '))
        .replace(/<\/?blockquote>/g, '').replace(/<\/p>\s*/g, ' ').replace(/<p>/g, '').replace(/ {2,}/g, ' ').trim();
      const inner = `${withoutPitch(own)}${this.parser.parse(nested)}`.trim();
      return inner ? `<li>${inner}</li>\n` : '';
    },
    table({ header, rows }) {
      const cell = (c) => inText(this.parser.parseInline(c.tokens));
      return tableList(header.map(cell), rows.map((r) => r.map(cell)));
    },
  },
});

// Что осталось пустым без приглашений: список, цитата, раздел (заголовок, за которым сразу заголовок не ниже или конец)
export function dzenHtml(body) {
  let h = marked.parse(body);
  for (let was = ''; was !== h;) {
    was = h;
    h = h.replace(/<(ul|ol|li|blockquote)>\s*<\/\1>\s*/g, '')
      .replace(/<h([1-4])>(?:(?!<\/h\1>).)*<\/h\1>\s*(?=<h([1-4])>|$)/gs, (all, d, next) => (next > d ? all : ''));
  }
  return h;
}

// знаки, которых в XML быть не может, и конец CDATA внутри текста
const clean = (s) => s.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ufffe\uffff]/g, '');
const cdata = (s) => `<![CDATA[${clean(s).replaceAll(']]>', ']]]]><![CDATA[>')}]]>`;

// Начало дня по Москве: в статье есть только дата, а время в будущем Дзен понял бы как отложенный выход.
const pubDate = (iso) => `${new Date(`${iso}T00:00:00Z`).toUTCString().slice(0, 16)} 00:00:00 +0300`;

function item(p) {
  const url = abs(`/blog/${p.slug}/`);
  const cover = abs(p.image.path.split('?')[0]); // с заголовком, для карточки в ленте; в тексте та же картинка без него
  const body = `<figure><img src="${p.scene ? abs(p.scene) : cover}"></figure>\n${dzenHtml(p.body)}<p>Источник: <a href="${url}?${esc(UTM)}">блог ${esc(SITE.name)}</a></p>`;
  return `<item>
<title>${esc(clean(p.title))}</title>
<link>${url}</link>
<guid isPermaLink="true">${url}</guid>
<pubDate>${pubDate(p.date)}</pubDate>
<description>${esc(clean(p.description))}</description>
<category>format-article</category>
<category>noindex</category>
<enclosure url="${cover}" type="image/png"/>
<content:encoded>${cdata(body)}</content:encoded>
</item>`;
}

// Статья без своей картинки ждет следующей сборки: вышедшую в Дзене без обложки потом пришлось бы править руками.
export function dzenFeed(posts) {
  const items = posts.filter((p) => p.image);
  if (items.length < posts.length) console.log(`::warning::в ленте Дзена нет статей без картинки: ${posts.length - items.length}`);
  return `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
<title>Блог ${esc(SITE.name)}</title>
<link>${abs('/blog/')}</link>
<description>Статьи о продвижении бизнеса в поиске и в ответах нейросетей</description>
<language>ru</language>
${items.slice(0, DZEN_ITEMS).map(item).join('\n')}
</channel>
</rss>
`;
}

// Сбой ленты не держит выход статей на сайте: вместо текста пустая строка и предупреждение в журнале
export function dzenFile(posts, make = dzenFeed) {
  try {
    return make(posts);
  } catch (e) {
    console.log(`::warning::лента Дзена не собрана: ${String(e.message).split('\n')[0]}`);
    return '';
  }
}
