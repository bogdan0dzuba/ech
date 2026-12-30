import { readdirSync, readFileSync, existsSync, statSync } from 'node:fs';
import { join, basename } from 'node:path';
import { Marked } from 'marked';
import { SITE } from '../config.mjs';
import { esc, html, raw } from './html.mjs';
import { abs } from './layout.mjs';

const MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
export function dateRu(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

// Значение в двойных кавычках как в YAML: \\ \" \n \t \/ снимаются (так пишет файлы публикатор Echo AI, решение 895),
// другая последовательность и кавычка без косой внутри - ошибка, а не молча другой заголовок.
const DQ_ESCAPES = { '\\': '\\', '"': '"', n: '\n', t: '\t', '/': '/' };
function unquoteDouble(inner, file, line) {
  let out = '';
  for (let i = 0; i < inner.length; i++) {
    const c = inner[i];
    if (c === '"') throw new Error(`${file}: кавычка внутри значения без \\: ${line}`);
    if (c !== '\\') { out += c; continue; }
    const e = DQ_ESCAPES[inner[i + 1]];
    if (e === undefined) throw new Error(`${file}: неизвестная последовательность \\${inner[i + 1] ?? ''} в front matter: ${line}`);
    out += e;
    i++;
  }
  return out;
}

// Простейший разбор front matter: строки «ключ: значение», значение может быть в кавычках.
export function parseFrontMatter(text, file = '') {
  const m = text.replace(/^﻿/, '').match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/);
  if (!m) throw new Error(`${file}: нет front matter (--- в начале файла)`);
  const meta = {};
  for (const line of m[1].split(/\r?\n/)) {
    if (!line.trim() || line.trim().startsWith('#')) continue;
    const kv = line.match(/^([a-z_]+):\s*(.*)$/);
    if (!kv) throw new Error(`${file}: не разобрана строка front matter: ${line}`);
    let v = kv[2].trim();
    if (v.length >= 2 && v.startsWith('"') && v.endsWith('"')) v = unquoteDouble(v.slice(1, -1), file, line);
    else if (v.length >= 2 && v.startsWith("'") && v.endsWith("'")) v = v.slice(1, -1).replaceAll("''", "'");
    meta[kv[1]] = v;
  }
  return { meta, body: m[2] };
}

// Те же правила, что safe_url в app/echo_api/publishing/mdrender.py (Issue #620, A10-03; общие пробы test/fixtures/url-probes.json):
// белый список схем, без адреса от корня с двумя косыми, без табуляции, переводов строк, пробелов и обратной косой черты (и их %-кодов).
// Края обрезаются только от пробелов ASCII, как в Python: trim() и str.strip() режут разные наборы (U+FEFF, U+0085, U+001F).
export function safeUrl(u) {
  const t = u.replace(/^[ \t\n\r\f\v]+|[ \t\n\r\f\v]+$/g, '');
  return /^(https?:\/\/|mailto:|tel:|\/|#)/i.test(t) && !/^\/[\/\\]/.test(t) && !/%0[9ad]|%5c|[\\\u0000-\u0020\u007f]/i.test(t);
}

export function validDate(iso) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return false;
  const d = new Date(iso + 'T00:00:00Z');
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === iso;
}

export function slugify(s) {
  const map = { а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya' };
  return s.toLowerCase().split('').map((c) => map[c] ?? c).join('').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
}

// Разбор Markdown с нашими запретами: им же пользуются страницы отраслей, когда раскладывают текст по блокам.
export function safeMarked() {
  const used = new Set();
  return new Marked({
    gfm: true,
    renderer: {
      // Сырой HTML из статей не пропускаем: один текст для людей и роботов, без скрытого.
      html({ text }) { return esc(text); },
      link({ href, title, tokens }) {
        const text = this.parser.parseInline(tokens);
        if (!safeUrl(href)) return text;
        return `<a href="${esc(href)}"${title ? ` title="${esc(title)}"` : ''}>${text}</a>`;
      },
      image({ href, title, text }) {
        if (!safeUrl(href)) return esc(text);
        return `<img src="${esc(href)}" alt="${esc(text)}"${title ? ` title="${esc(title)}"` : ''} loading="lazy">`;
      },
      heading({ tokens, depth }) {
        const text = this.parser.parseInline(tokens);
        const plain = text.replace(/<[^>]+>/g, '');
        let id = slugify(plain) || 'razdel';
        while (used.has(id)) id += '-2';
        used.add(id);
        // h1 в теле запрещен проверкой, поэтому заголовки тела начинаются с h2
        return `<h${depth} id="${id}">${text}</h${depth}>\n`;
      },
      table({ header, rows }) {
        const cell = (c, tag) => `<${tag}${c.align ? ` style="text-align:${c.align}"` : ''}>${this.parser.parseInline(c.tokens)}</${tag}>`;
        const head = `<tr>${header.map((c) => cell(c, 'th')).join('')}</tr>`;
        const body = rows.map((r) => `<tr>${r.map((c) => cell(c, 'td')).join('')}</tr>`).join('');
        return `<div class="tablewrap"><table><thead>${head}</thead><tbody>${body}</tbody></table></div>\n`;
      },
    },
  });
}

export function renderMarkdown(src) {
  return safeMarked().parse(src);
}

// Дата публикации считается по Москве (UTC+3).
export const moscowToday = () => new Date(Date.now() + 3 * 3600 * 1000).toISOString().slice(0, 10);

// Разбор и проверка одного файла статьи. Возвращает null для черновика и статьи с будущей датой.
// Общая для блога echo-ai.tech и блогов клиентов: правила формата одни (title 50-60, без «ё», front matter).
export function parsePostFile(name, text, today) {
  const { meta, body } = parseFrontMatter(text, name);
  const errors = [];
  const slug = meta.slug || basename(name, '.md').replace(/^\d+-/, '');
  if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(slug)) errors.push(`slug «${slug}» должен быть латиницей, цифрами и дефисами`);
  if (!meta.title) errors.push('нет title');
  if (!meta.description) errors.push('нет description');
  if (!validDate(meta.date)) errors.push('date: существующая дата в формате ГГГГ-ММ-ДД');
  if (meta.updated && !validDate(meta.updated)) errors.push('updated: существующая дата в формате ГГГГ-ММ-ДД');
  if (validDate(meta.date) && validDate(meta.updated) && meta.updated < meta.date) errors.push('updated раньше date');
  if (!['published', 'draft'].includes(meta.status || '')) errors.push('status: published или draft');
  if (/^#\s/m.test(body)) errors.push('в тексте не должно быть заголовка первого уровня: title берется из front matter');
  if (/ё/i.test(name + meta.title + meta.description + body)) errors.push('буква «ё» не используется');
  if (meta.title && (meta.title.length < 50 || meta.title.length > 60)) errors.push(`title ${meta.title.length} символов, нужно 50-60`);
  if (meta.description && meta.description.length > 160) errors.push(`description ${meta.description.length} символов, не больше 160`);
  if (errors.length) throw new Error(`${name}: ${errors.join('; ')}`);
  const hidden = meta.status !== 'published' || meta.date > today; // черновики и будущие даты не публикуем
  return {
    slug, hidden,
    post: hidden ? null : {
      slug, title: meta.title, description: meta.description, date: meta.date, updated: meta.updated || meta.date,
      offer: Boolean(meta.segment || meta.service), // страница под отрасль или услугу: в ленту Дзена не идет
      dateRu: dateRu(meta.date), updatedRu: dateRu(meta.updated || meta.date), content: renderMarkdown(body), body, file: name,
      words: body.replace(/[#>*_|`\-]|\n---+/g, ' ').split(/\s+/).filter(Boolean).length,
    },
  };
}

export function sortPosts(posts) {
  return posts.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : a.slug.localeCompare(b.slug)));
}

export function loadPosts(dir, { today } = {}) {
  today = today || moscowToday();
  if (!validDate(today)) throw new Error(`BUILD_DATE «${today}» не дата ГГГГ-ММ-ДД`);
  if (!existsSync(dir)) return [];
  const files = readdirSync(dir).filter((f) => f.endsWith('.md') && statSync(join(dir, f)).isFile()).sort();
  const posts = [];
  const slugs = new Map();
  for (const f of files) {
    const { slug, post } = parsePostFile(f, readFileSync(join(dir, f), 'utf8'), today);
    if (slugs.has(slug)) throw new Error(`${f}: slug «${slug}» уже занят файлом ${slugs.get(slug)}`);
    slugs.set(slug, f);
    if (post) posts.push(post);
  }
  return sortPosts(posts);
}

export function blogIndexPage(posts) {
  const list = posts.length
    ? html`<ul class="cards">${posts.map((p) => html`<li class="card"><a class="card-t" href="/blog/${p.slug}/">${p.title}</a><p class="muted">${p.description}</p><p class="small faint"><time datetime="${p.date}">${p.dateRu}</time></p></li>`)}</ul>`
    : html`<p class="notice">Первые статьи готовим. Здесь появятся разборы с таблицами, расчетами и шаблонами. У каждого факта будут источник и дата.</p>`;
  const body = html`<section class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / Блог</nav>
<h1>Блог Echo AI о SEO и GEO</h1>
<p class="lead">Разборы для владельцев малого бизнеса и маркетологов: как устроено продвижение в поиске и в ответах нейросетей. Без обещаний позиций и трафика.</p>
${list}
</section>`;
  return {
    path: '/blog/',
    title: 'Блог Echo AI: SEO и GEO для малого бизнеса, разборы',
    description: 'Статьи Echo AI о SEO и GEO для малого бизнеса: таблицы, расчеты и шаблоны. У каждого факта источник и дата, без обещаний позиций.',
    body,
    nav: '/blog/',
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Блог', path: '/blog/' }],
    ld: [{
      '@type': 'Blog', '@id': abs('/blog/#blog'), url: abs('/blog/'), name: 'Блог Echo AI', inLanguage: 'ru', publisher: { '@id': abs('/#org') },
      blogPost: posts.map((p) => ({ '@type': 'BlogPosting', headline: p.title, url: abs(`/blog/${p.slug}/`), datePublished: p.date })),
    }],
  };
}

// Граница текста статьи для контентной аналитики Метрики и разметки BlogPosting: @id и url указывают на этот блок,
// mainEntityOfPage и canonical остаются адресом страницы. Имя с подчеркиванием не совпадает ни с одним якорем
// заголовка (slugify здесь и _slugify в app/echo_api/publishing/mdrender.py дают только a-z, 0-9 и дефис), поэтому
// «## Article» сохраняет свою ссылку #article, а имя блока одно у всех статей и не меняется при правках текста.
export const ARTICLE_BODY_ID = 'echo_article';
// Версия разметки границы статьи: 1 до блока echo_article (@id ...#article без элемента), 2 с ним. Смена версии
// начинает новую серию чтения Метрики (дочтения, прокрутка): данные разных версий не смешивать.
export const ARTICLE_MARKUP_VERSION = 2;

// «Читайте также»: близкие по теме статьи, и при этом на каждую ведет поровну ссылок (Issue #1880): старые не остаются с одной
// ссылкой из списка блога, такие страницы Google долго не читает (Issue #355). Начинаем с круга «следующие по списку», где
// поровну уже есть, и меняем две ссылки местами, пока статьи становятся ближе: число ссылок на каждую от обмена не меняется.
export const READ_ALSO = 4;
const stemSet = (p) => new Set(`${p.title} ${p.description}`.toLowerCase().split(/[^a-zа-я0-9]+/).filter((w) => w.length > 2).map((w) => w.slice(0, 5)));
export function readAlso(posts) {
  const n = posts.length;
  const words = posts.map(stemSet);
  const seen = new Map();
  for (const set of words) for (const w of set) seen.set(w, (seen.get(w) || 0) + 1);
  // общее слово весит тем больше, чем реже оно в блоге: «сайт» есть почти везде и о близости не говорит
  const near = words.map((a, i) => words.map((b, j) => (i === j ? 0 : [...a].reduce((s, w) => s + (b.has(w) ? Math.log(n / seen.get(w)) : 0), 0))));
  const size = Math.max(0, Math.min(READ_ALSO, n - 1));
  const links = posts.map((_, i) => Array.from({ length: size }, (_, k) => (i + k + 1) % n));
  for (let pass = 0, moved = true; moved && pass < 20; pass += 1) {
    moved = false;
    for (let i = 0; i < n; i += 1) for (let j = i + 1; j < n; j += 1) for (let k = 0; k < size; k += 1) for (let l = 0; l < size; l += 1) {
      const a = links[i][k], b = links[j][l];
      if (b === i || a === j || links[i].includes(b) || links[j].includes(a)) continue;
      if (near[i][b] + near[j][a] - near[i][a] - near[j][b] < 1e-9) continue;
      links[i][k] = b;
      links[j][l] = a;
      moved = true;
    }
  }
  return links.map((to, i) => to.sort((a, b) => near[i][b] - near[i][a] || a - b).map((x) => posts[x]));
}

// Следующий шаг после статьи: аудит и кейс. Стоит вне блока echo_article, поэтому чтение текста по Метрике не меняется.
// Статья уже ведет туда сама: второй раз не повторяем.
const AUDIT_LINK = /href="(?:https:\/\/echo-ai\.tech)?\/#audit"/;
// services: услуги, которые назвали статью своей (поле posts страницы услуги)
function nextStep(content, services = []) {
  const audit = !AUDIT_LINK.test(content), kase = !content.includes('/kejs/lida/"');
  if (!audit && !kase && !services.length) return '';
  return html`<aside aria-labelledby="echo_next_step"><h2 id="echo_next_step">${audit ? 'Проверьте свой сайт' : kase ? 'Как мы измеряем результат' : 'Можем сделать за вас'}</h2>
${audit ? html`<p>Бесплатный аудит покажет, что мешает вашему сайту попасть в ответы поиска и нейросетей.</p>
<p><a class="btn btn-accent" href="/#audit">Получить бесплатный аудит</a></p>` : ''}
${kase ? html`<p>Как мы измеряем результат на собственном проекте: <a href="/kejs/lida/">кейс lida-ai.ru с числами и источниками</a>.</p>` : ''}
${services.length ? html`<p>${services.length > 1 ? 'Услуги' : 'Услуга'} Echo AI по этой теме: ${services.map((x, i) => html`${i ? ', ' : ''}<a href="${x.page.path}">${x.name}</a>`)}.</p>` : ''}</aside>`;
}

// Статьи блога с этой даты проходят перед выходом две проверки: по более ранним (21.12) это не подтверждено.
const CHECKED_SINCE = '2026-12-22';

export function postPage(p, also = [], services = []) {
  const url = abs(`/blog/${p.slug}/`);
  const bodyUrl = `${url}#${ARTICLE_BODY_ID}`;
  const body = html`<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / <a href="/blog/">Блог</a></nav>
<h1>${p.title}</h1>
<p class="small muted"><time datetime="${p.date}">${p.dateRu}</time>${p.updated !== p.date ? html` · обновлено <time datetime="${p.updated}">${p.updatedRu}</time>` : ''} · Echo AI</p>
<div id="${ARTICLE_BODY_ID}">${raw(p.content)}</div>
${nextStep(p.content, services)}
${also.length ? html`<nav aria-labelledby="echo_read_also"><h2 id="echo_read_also">Читайте также</h2>
<ul>${also.map((x) => html`<li><a href="/blog/${x.slug}/">${x.title}</a></li>`)}</ul></nav>` : ''}
<hr>
<p class="small muted">Статью подготовил сервис Echo AI: черновик пишет нейросеть${p.date >= CHECKED_SINCE ? ', перед выходом его проверяют программа и еще раз, независимо, нейросеть' : ''}. Так мы готовим и <a href="/#kak-rabotaet">статьи для клиентов</a>.</p>
<p class="small muted">Echo AI не обещает позиции, трафик и упоминания в нейросетях. Нашли ошибку: <a href="/kontakty/">напишите нам</a>.</p>
</article>`;
  return {
    path: `/blog/${p.slug}/`, title: p.title, description: p.description, body, nav: '/blog/', ogType: 'article', ...(p.image ? { image: p.image } : {}),
    breadcrumbs: [{ name: 'Главная', path: '/' }, { name: 'Блог', path: '/blog/' }, { name: p.title, path: `/blog/${p.slug}/` }],
    ld: [{
      '@type': 'BlogPosting', '@id': bodyUrl, mainEntityOfPage: url, url: bodyUrl, headline: p.title, description: p.description,
      datePublished: p.date, dateModified: p.updated, inLanguage: 'ru', wordCount: p.words,
      ...(p.image ? { image: abs(p.image.path) } : {}),
      author: { '@id': abs('/#org') }, publisher: { '@id': abs('/#org') }, isPartOf: { '@id': abs('/blog/#blog') },
    }],
  };
}
