// Страница отрасли это посадочная страница, а не статья: свой первый экран (lib/industry/<ключ>.mjs), блоки из текста
// site/pages/<имя>.md, призыв посередине и форма проверки сайта в начале и в конце. Вид блока выбирает содержание раздела:
// таблица (последний столбец «Состояние»: план месяца), цитата (вопрос к нейросети), список с выделенными названиями (в
// заголовке слово «страниц»: карточки страниц), шаги по номерам, перечень, вопросы (### внутри раздела) или обычный текст.
import { SITE } from '../../config.mjs';
import { auditForm, leadDialog } from '../audit-form.mjs';
import { esc, html, raw } from '../html.mjs';
import { safeMarked, slugify } from '../blog.mjs';
import { abs } from '../layout.mjs';
import { INDUSTRIES_PATH, neighbours, tile } from '../industries.mjs';
import { LOOKS } from './looks.mjs';

const solid = (tokens) => tokens.filter((t) => t.type !== 'space');
// Название в начале строки кончается точкой, двоеточием или вопросом; «**Если у вас продукт,** ищут…» это просто выделение
const named = (inline = []) => inline[0]?.type === 'strong' && /[.:?!]$/.test(inline[0].text.trim());
// Пункт из одной строки. С вложенным списком, вторым абзацем или кодом пункт в блок не ложится: раздел остается обычным текстом
const itemInline = (item) => { const [t, more] = solid(item.tokens); return !more && ['text', 'paragraph'].includes(t?.type) ? t.tokens : undefined; };

const asText = (body) => ({ kind: 'text', before: [], main: body, after: [] });

// Главный блок раздела и то, что стоит до него и после
function arrange(body) {
  const at = (f) => body.findIndex(f);
  const cut = (i, n = 1) => ({ before: body.slice(0, i), main: body.slice(i, i + n), after: body.slice(i + n) });
  const table = at((t) => t.type === 'table');
  if (table >= 0) return { kind: body[table].header.at(-1).text === 'Состояние' ? 'plan' : 'table', ...cut(table) };
  const quote = at((t) => t.type === 'blockquote');
  if (quote >= 0) return solid(body[quote].tokens).every((t) => t.type === 'paragraph') ? { kind: 'chat', ...cut(quote) } : asText(body);
  const ask = at((t) => t.type === 'heading' && t.depth === 3);
  if (ask >= 0) return { kind: 'faq', before: body.slice(0, ask), main: body.slice(ask), after: [] };
  const list = at((t) => t.type === 'list');
  if (list >= 0 && !body[list].items.every(itemInline)) return asText(body);
  if (list >= 0) return { kind: body[list].ordered ? 'steps' : body[list].items.every((x) => named(itemInline(x))) ? 'rows' : 'check', ...cut(list) };
  const first = at((t) => t.type === 'paragraph' && named(t.tokens));
  let n = 0;
  while (first >= 0 && body[first + n]?.type === 'paragraph' && named(body[first + n].tokens)) n += 1;
  if (n > 1) return { kind: 'rows', ...cut(first, n) };
  return asText(body);
}

export function parseSections(md) {
  const kit = safeMarked();
  const block = (tokens) => raw(kit.parser(tokens));
  const inline = (tokens) => raw(kit.Parser.parseInline(tokens, kit.defaults));
  const bare = (h) => String(h).replace(/<\/(p|li|td|th|tr|pre)>/g, ' ').replace(/<[^>]+>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
  const plain = (tokens) => bare(inline(tokens));
  // «**Направление.** Одна страница…»: название без точки и текст
  const row = (tokens) => ({ title: raw(String(inline(tokens[0].tokens)).replace(/[.:]$/, '')), text: inline(tokens.slice(1)) });
  const lead = [], parts = [];
  const used = new Set(['main', 'audit', 'audit-url', 'audit-2', 'audit-2-url', 'lead', 'lead-h', 'lead-contact', 'lead-mail', 'voprosy']); // заняты формой и окном заявки
  for (const t of kit.lexer(md)) {
    if (t.type === 'space') continue;
    if (t.type === 'heading' && t.depth === 2) parts.push({ head: t.tokens, body: [] });
    else (parts.at(-1)?.body ?? lead).push(t);
  }
  const sections = parts.map(({ head, body }) => {
    const { kind, before, main, after } = arrange(body);
    let id = slugify(plain(head)) || 'razdel';
    while (used.has(id)) id += '-2';
    used.add(id);
    const s = { id, kind, title: inline(head), before: block(before), after: block(after) };
    if (kind === 'table' || kind === 'plan') s.table = { head: main[0].header.map((c) => inline(c.tokens)), names: main[0].header.map((c) => plain(c.tokens)), rows: main[0].rows.map((r) => r.map((c) => inline(c.tokens))) };
    else if (kind === 'chat') s.ask = raw(solid(main[0].tokens).map((t) => inline(t.tokens)).join(' '));
    else if (kind === 'rows') s.rows = main[0].type === 'list' ? main[0].items.map((x) => row(itemInline(x))) : main.map((p) => row(p.tokens));
    else if (kind === 'steps' || kind === 'check') s.items = main[0].items.map((x) => inline(itemInline(x) ?? []));
    else if (kind === 'faq') {
      s.asks = [];
      for (const t of main) if (t.type === 'heading' && t.depth === 3) s.asks.push({ q: inline(t.tokens), plainQ: plain(t.tokens), tokens: [] }); else s.asks.at(-1).tokens.push(t);
      s.asks = s.asks.map((x) => ({ ...x, a: block(x.tokens), plainA: bare(block(x.tokens)) }));
    } else s.text = block(main);
    return s;
  });
  return { lead: block(lead), sections };
}

const head = (s) => html`<header class="is-h"><h2 id="${s.id}">${s.title}</h2>${s.before}</header>`;
const after = (s) => (String(s.after).trim() ? html`<div class="is-after">${s.after}</div>` : '');
// «на проверке у врача» и «на проверке» одного цвета: важно первое слово
const STATE = [[/^вышла/, 'ok'], [/^на /, 'wait']];
const state = (text) => html`<span class="i-state${STATE.filter(([re]) => re.test(String(text))).map(([, c]) => ` i-state-${c}`).join('')}">${text}</span>`;
const BLOCK = {
  table: (s) => html`${head(s)}<div class="i-sheet"><table><thead><tr>${s.table.head.map((h) => html`<th scope="col">${h}</th>`)}</tr></thead><tbody>${s.table.rows.map((r) => html`<tr>${r.map((c, i) => html`<td data-h="${s.table.names[i]}">${c}</td>`)}</tr>`)}</tbody></table></div>${after(s)}`,
  plan: (s) => html`${head(s)}<div class="is-main"><div class="i-plan"><p class="i-plan-h"><b>${s.table.names[0]}</b><span>${s.table.names.at(-1)}</span></p><ul>${s.table.rows.map((r) => html`<li><b>${r[0]}</b>${r.slice(1, -1).map((c, i) => html`<small>${s.table.names[i + 1]}: ${c}</small>`)}${state(r.at(-1))}</li>`)}</ul></div><p class="i-cap">Пример, данные условные</p>${after(s)}</div>`,
  chat: (s, look) => html`${head(s)}<figure class="is-main i-chat"><p class="i-chat-q">${s.ask}</p><div class="i-chat-a"><i></i><i></i><i></i><p>Источники: <b>${look.site}</b><span>справочник</span><span>карты</span></p></div><figcaption class="i-cap">Иллюстрация. Цель работы: чтобы ваш сайт был среди источников ответа</figcaption></figure>${after(s)}`,
  rows: (s, look) => {
    const pages = /страниц/i.test(String(s.title)); // карточки страниц сайта, у каждой свой адрес
    return html`${head(s)}<div class="is-main"><ul class="${pages ? 'i-pages' : 'i-rows'}">${s.rows.map((r) => html`<li>${pages ? html`<span class="i-url">${look.site}/${slugify(String(r.title).replace(/<[^>]+>/g, ''))}</span>` : ''}<h3>${r.title}</h3><p>${r.text}</p></li>`)}</ul>${after(s)}</div>`;
  },
  steps: (s) => html`${head(s)}<div class="is-main"><ol class="i-steps">${s.items.map((x) => html`<li><p>${x}</p></li>`)}</ol>${after(s)}</div>`,
  check: (s) => html`${head(s)}<div class="is-main"><ul class="i-check">${s.items.map((x) => html`<li>${x}</li>`)}</ul>${after(s)}</div>`,
  text: (s) => html`${head(s)}<div class="is-main i-text">${s.text}</div>`,
  faq: (s) => html`${head(s)}<div class="is-main faq">${s.asks.map((x) => html`<details><summary>${x.q}</summary>${x.a}</details>`)}</div>`,
};

// «IT-компания» не рвется по дефису; длинное «интернет-магазина» рвать можно, иначе не войдет в телефон
const heading = (text) => raw(esc(text).replace(/\S+-\S+/g, (w) => (w.length > 12 ? w : `<span class="nb">${w}</span>`)));

export function landing(page, pages) {
  const look = LOOKS.get(page.industry);
  const { lead, sections } = parseSections(page.md);
  const form = (id) => auditForm(id, { button: look.button, hint: look.hint });
  const crumbs = html`<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / <a href="${INDUSTRIES_PATH}">Отрасли</a> / ${page.short}</nav>`;
  const strip = html`<section class="i-strip"><div class="wrap"><div><h2>${look.strip[0]}</h2><p>${look.strip[1]}</p></div><a class="btn btn-accent btn-lg" href="#audit">${look.button}</a></div></section>`;
  const blocks = sections.map((s, i) => html`<section class="is is-${s.kind}${i % 2 ? ' is-tint' : ''}"><div class="wrap">${BLOCK[s.kind](s, look)}</div></section>`);
  blocks.splice(sections.length > 3 ? 2 : 1, 0, strip); // призыв после второго раздела: к этому месту понятно, зачем проверка
  const near = neighbours(page, pages);
  const asks = sections.flatMap((s) => s.asks ?? []);
  return {
    body: html`<div class="ind ind-${look.key}">
${look.hero({ crumbs, h1: html`<h1>${heading(page.heading)}</h1>`, lead: html`<div class="lead">${raw(String(lead).replaceAll('Echo AI', 'Echo&nbsp;AI'))}</div>`, form: form('audit') })}
${blocks}
<section class="sec cta-final i-final"><div class="wrap narrow center">
<h2>${look.final[0]}</h2>
<p class="lead">${look.final[1]}</p>
${form('audit-2')}
</div></section>
${near.length ? html`<section class="is i-near"><div class="wrap"><h2>Другие отрасли</h2><ul class="i-tiles">${near.map(tile)}</ul><p><a href="${INDUSTRIES_PATH}">Все отрасли</a></p></div></section>` : ''}
${leadDialog()}
</div>`,
    audit: true,
    scripts: ['/site.js'],
    styles: ['industry/base.css', `industry/${look.key}.css`],
    fonts: look.font ? [look.font] : [],
    ld: [...(page.ld ?? []), ...(asks.length ? [{ '@type': 'FAQPage', '@id': abs(`${page.path}#voprosy`), mainEntity: asks.map((x) => ({ '@type': 'Question', name: x.plainQ, acceptedAnswer: { '@type': 'Answer', text: x.plainA } })) }] : [])],
  };
}
