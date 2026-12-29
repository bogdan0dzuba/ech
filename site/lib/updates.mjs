// Справочник обновлений площадок (поиск, нейросети, соцсети): /obnovleniya/.
// Данные только в content/echo-ai/updates/ (формат: README.md там же, решение 63). Код и дизайн не зависят
// от числа площадок: новая площадка, категория или статус добавляются в taxonomy.json, запись это один JSON-файл.
import { readdirSync, readFileSync, existsSync, statSync } from 'node:fs';
import { join, basename } from 'node:path';
import { html, raw } from './html.mjs';
import { abs } from './layout.mjs';
import { parseFrontMatter, renderMarkdown, validDate, dateRu, moscowToday } from './blog.mjs';

export const BASE = '/obnovleniya/';
const ID_RE = /^[a-z0-9]+(?:[-_][a-z0-9]+)*$/;

const REQUIRED = ['id', 'platform', 'category', 'event_date', 'end_date', 'status', 'scope', 'importance', 'title', 'summary',
  'echo_advice', 'what_to_measure', 'interpretation_limit', 'audience', 'guide_id', 'source_url', 'date_basis', 'checked_at', 'editorial_status'];
const OPTIONAL = ['specialist_note', 'source_locator', 'duration_reported', 'published_at', 'article_advice', 'engine_change'];
// Что изменение значит для текста статьи: это поле читает генератор статей (scripts/generate_articles.py, решение 1327), на
// странице справочника его нет. null = изменение разобрано, нового правила для текста нет. У событий Google и Яндекса с этой
// даты поле обязательно: иначе новое изменение поиска молча не дошло бы до автора статей.
const ARTICLE_ADVICE_SINCE = '2026-01-01';
const ARTICLE_ADVICE_PLATFORMS = ['google', 'yandex'];
// Что изменение значит для кода движка: номер задачи GitHub на правку или строка, почему правка не нужна; на странице
// справочника поля нет. Без него изменение, которое требует правки движка, молча не становилось задачей (Issue #2068).
const ENGINE_CHANGE_SINCE = '2026-11-01';
const ENGINE_CHANGE_LENGTH = [20, 250];
const NULLABLE = ['end_date', 'article_advice'];
// Предельные длины текстовых полей: карточка это справка, а не статья.
const TEXT = {
  title: [10, 120], summary: [20, 400], echo_advice: [20, 400], what_to_measure: [10, 300], interpretation_limit: [10, 300],
  audience: [5, 150], date_basis: [10, 250], specialist_note: [20, 400], source_locator: [2, 120], duration_reported: [2, 40], scope: [2, 120],
  article_advice: [20, 250],
};

function readJson(file) {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch (e) { throw new Error(`${file}: не разобран JSON: ${e.message}`); }
}

// Невидимые и управляющие символы: перевод строки, удаление, нулевая ширина, смена направления текста, BOM.
const INVISIBLE = /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/;
// Адрес сайта без протокола в тексте (example.com/promo): ссылки и адреса только в source_url.
const BARE_DOMAIN = /(^|[^a-z0-9@.-])[a-z0-9][a-z0-9-]*(\.[a-z0-9-]+)*\.(ru|com|net|org|io|tech|info|biz|me|su|pro|online|site|shop|xyz|top|ai|app|dev|рф)(?![a-z0-9-])/i;

function textErrors(v, [min, max]) {
  const out = [];
  if (typeof v !== 'string' || !v.trim()) return ['пустое или не строка'];
  if (v !== v.trim()) out.push('пробелы в начале или конце');
  if (v.length < min || v.length > max) out.push(`длина ${v.length}, нужно ${min}-${max}`);
  if (/ё/i.test(v)) out.push('буква «ё» не используется');
  if (/[<>]/.test(v)) out.push('HTML не допускается');
  if (/https?:\/\/|www\./i.test(v) || BARE_DOMAIN.test(v)) out.push('ссылки и адреса сайтов только в source_url');
  if (INVISIBLE.test(v)) out.push('невидимые или управляющие символы');
  return out;
}

// Адрес разрешен, если начинается с одного из префиксов первоисточника площадки: тот же домен (точно, без поддоменов)
// и путь внутри раздела. Домен целиком не разрешаем: на официальных доменах есть форумы и пользовательские страницы.
export function prefixAllowed(url, prefixes) {
  let u;
  try { u = new URL(url); } catch { return false; }
  if (u.protocol !== 'https:' || u.username || u.password || u.port) return false;
  return prefixes.some((p) => {
    const q = new URL(p);
    if (u.hostname !== q.hostname) return false;
    const base = q.pathname.endsWith('/') ? q.pathname : q.pathname + '/';
    return u.pathname === q.pathname || u.pathname.startsWith(base);
  });
}

function prefixErrors(prefixes) {
  if (!Array.isArray(prefixes) || !prefixes.length) return ['source_prefixes: непустой список адресов разделов первоисточников'];
  const out = [];
  for (const p of prefixes) {
    let q = null;
    try { q = new URL(p); } catch { /* ниже */ }
    if (typeof p !== 'string' || !q || q.protocol !== 'https:' || q.username || q.password || q.port || q.search || q.hash || q.href !== p) {
      out.push(`source_prefixes: «${p}» нужен https-адрес без параметров, в нормальной записи`);
    }
  }
  return out;
}

// Ссылки внутри markdown руководств и текстов раздела: внутренние (/...) или на разделы первоисточников площадок.
function linkErrors(body, prefixes) {
  const out = [];
  for (const m of body.matchAll(/\]\(\s*<?([^)\s>]+)/g)) {
    const href = m[1];
    if (href.startsWith('/') && !href.startsWith('//')) continue;
    if (href.startsWith('#')) continue;
    if (!prefixAllowed(href, prefixes)) out.push(`ссылка ${href} не на раздел первоисточника из source_prefixes`);
  }
  if (/<https?:|(^|\s)https?:\/\//m.test(body.replace(/\]\([^)]*\)/g, ''))) out.push('адрес без оформления ссылкой [текст](адрес)');
  return out;
}

// Вторая линия, закрытая по умолчанию: проверяем адреса в готовом HTML. Ловит то, что разбор исходника не видит:
// ссылки-сноски «[1]:адрес» без пробела, автоссылки www.… и адреса почты.
function renderedLinkErrors(htmlText, prefixes) {
  const out = [];
  for (const m of htmlText.matchAll(/\s(?:href|src)="([^"]*)"/g)) {
    const href = m[1].replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
    if ((href.startsWith('/') && !/^\/[\/\\]/.test(href)) || href.startsWith('#')) continue;
    if (!prefixAllowed(href, prefixes)) out.push(`ссылка ${href} не на раздел первоисточника из source_prefixes`);
  }
  return out;
}

export function checkTaxonomy(t, file = 'taxonomy.json') {
  const errors = [];
  for (const key of ['groups', 'platforms', 'categories', 'statuses', 'importance', 'scopes']) {
    if (!Array.isArray(t[key]) || !t[key].length) { errors.push(`${key}: нужен непустой список`); continue; }
    const seen = new Set();
    for (const x of t[key]) {
      if (!x || !ID_RE.test(x.id || '')) errors.push(`${key}: id «${x && x.id}» латиницей, цифрами, - и _`);
      if (seen.has(x.id)) errors.push(`${key}: повтор id «${x.id}»`);
      seen.add(x.id);
      if (key !== 'platforms' && (typeof x.label !== 'string' || !x.label.trim() || /ё/i.test(x.label))) errors.push(`${key}.${x.id}: нужна подпись label без «ё»`);
      if (key === 'statuses' && typeof x.final !== 'boolean') errors.push(`statuses.${x.id}: final true или false`);
    }
  }
  const groups = new Set((t.groups || []).map((g) => g.id));
  for (const p of t.platforms || []) {
    const pe = (m) => errors.push(`platforms.${p.id}: ${m}`);
    if (!groups.has(p.group)) pe(`группа «${p.group}» не описана в groups`);
    for (const f of ['name', 'heading', 'lead']) if (typeof p[f] !== 'string' || !p[f].trim() || /ё/i.test(p[f])) pe(`${f}: нужен текст без «ё»`);
    if (typeof p.title !== 'string' || p.title.length < 50 || p.title.length > 60 || /ё/i.test(p.title)) pe(`title ${p.title ? p.title.length : 0} символов, нужно 50-60, без «ё»`);
    if (typeof p.description !== 'string' || p.description.length < 70 || p.description.length > 160 || /ё/i.test(p.description)) pe('description 70-160 символов, без «ё»');
    if (!Number.isInteger(p.order)) pe('order: целое число (порядок в списке)');
    for (const m of prefixErrors(p.source_prefixes)) pe(m);
    if (!Array.isArray(p.sources)) pe('sources: список {label, url}');
    for (const s of Array.isArray(p.sources) ? p.sources : []) {
      if (!s || typeof s.label !== 'string' || !s.label.trim() || /ё/i.test(s.label) || !prefixAllowed(s.url, Array.isArray(p.source_prefixes) ? p.source_prefixes : [])) {
        pe(`sources: «${s && s.label}» нужен label и https-адрес из source_prefixes`);
      }
    }
  }
  if (errors.length) throw new Error(`${file}: ${errors.join('; ')}`);
}

// Проверка одной записи. Возвращает список ошибок (пустой = запись в порядке).
export function recordErrors(r, ctx) {
  const { taxonomy: t, guides, today } = ctx;
  const errors = [];
  const e = (m) => errors.push(m);
  if (!r || typeof r !== 'object' || Array.isArray(r)) return ['запись должна быть объектом JSON'];
  for (const k of Object.keys(r)) if (!REQUIRED.includes(k) && !OPTIONAL.includes(k)) e(`неизвестное поле «${k}»`);
  for (const k of REQUIRED) if (!(k in r)) e(`нет поля «${k}»`);
  for (const k of [...REQUIRED, ...OPTIONAL]) {
    if (k !== 'engine_change' && k in r && typeof r[k] !== 'string' && !(NULLABLE.includes(k) && r[k] === null)) e(`${k}: нужна строка${NULLABLE.includes(k) ? ' или null' : ''}`);
  }
  if (errors.length) return errors;

  const platform = t.platforms.find((p) => p.id === r.platform);
  if (!ID_RE.test(r.id)) e('id: латиница, цифры, - и _');
  if (!platform) e(`platform «${r.platform}» не описана в taxonomy.json`);
  else if (!r.id.startsWith(r.platform + '-')) e(`id начинается с «${r.platform}-»`);
  if (!t.categories.some((c) => c.id === r.category)) e(`category «${r.category}» не описана в taxonomy.json`);
  const status = t.statuses.find((s) => s.id === r.status);
  if (!status) e(`status «${r.status}» не описан в taxonomy.json`);
  if (!t.importance.some((x) => x.id === r.importance)) e(`importance «${r.importance}» не описано в taxonomy.json`);
  if (!guides.has(r.guide_id)) e(`guide_id «${r.guide_id}»: нет файла guides/${r.guide_id}.md`);
  if (!['draft', 'published'].includes(r.editorial_status)) e('editorial_status: draft или published');

  for (const [k, lim] of Object.entries(TEXT)) {
    if (!(k in r) || r[k] === null) continue;
    if (k === 'scope' && t.scopes.some((s) => s.id === r.scope)) continue;
    for (const m of textErrors(r[k], lim)) e(`${k}: ${m}`);
  }
  if (typeof r.scope === 'string' && !t.scopes.some((s) => s.id === r.scope) && !/[а-я]/i.test(r.scope)) e('scope: код из taxonomy.json или текст по-русски');

  if (ARTICLE_ADVICE_PLATFORMS.includes(r.platform) && r.event_date >= ARTICLE_ADVICE_SINCE && !('article_advice' in r)) {
    e('нет поля «article_advice»: что изменение значит для текста статьи, или null, если ничего');
  }

  if (ARTICLE_ADVICE_PLATFORMS.includes(r.platform) && r.event_date >= ENGINE_CHANGE_SINCE && !('engine_change' in r)) {
    e('нет поля «engine_change»: номер задачи на правку движка или строка, почему правка не нужна');
  }
  if ('engine_change' in r) {
    const v = r.engine_change;
    if (typeof v === 'string') {
      for (const m of textErrors(v, ENGINE_CHANGE_LENGTH)) e(`engine_change: ${m}`);
    } else if (!Number.isInteger(v) || v < 1) e('engine_change: номер задачи числом или строка с причиной');
  }

  if (!validDate(r.event_date)) e('event_date: существующая дата ГГГГ-ММ-ДД');
  if (!validDate(r.checked_at)) e('checked_at: существующая дата ГГГГ-ММ-ДД');
  else if (r.checked_at > today) e(`checked_at ${r.checked_at} позже даты сборки ${today}`);
  if (r.end_date !== null) {
    if (!validDate(r.end_date)) e('end_date: дата ГГГГ-ММ-ДД или null');
    else {
      if (validDate(r.event_date) && r.end_date < r.event_date) e('end_date раньше event_date');
      if (validDate(r.checked_at) && r.end_date > r.checked_at) e('end_date позже checked_at: будущее окончание не указываем');
      if (status && !status.final) e(`end_date только у завершенных статусов (final), а «${r.status}» не завершен`);
    }
  }
  if (validDate(r.event_date) && validDate(r.checked_at) && r.event_date > r.checked_at && r.status !== 'announced') e('event_date в будущем допустима только у status announced');
  if (r.editorial_status === 'published' && !validDate(r.published_at)) e('published_at: дата ГГГГ-ММ-ДД обязательна у published');
  if ('published_at' in r && !validDate(r.published_at)) e('published_at: существующая дата ГГГГ-ММ-ДД');

  let u = null;
  try { u = new URL(r.source_url); } catch { e('source_url: не адрес'); }
  if (u) {
    if (u.protocol !== 'https:') e('source_url: только https');
    if (u.username || u.password || u.port) e('source_url: без логина, пароля и порта');
    if (INVISIBLE.test(r.source_url) || /\s/.test(r.source_url)) e('source_url: пробелы и невидимые символы');
    if (platform && !prefixAllowed(r.source_url, platform.source_prefixes)) e(`source_url: адрес не из source_prefixes площадки (раздел первоисточника)`);
  }
  return errors;
}

function loadGuides(dir, prefixes) {
  const gdir = join(dir, 'guides');
  const guides = new Map();
  if (!existsSync(gdir)) throw new Error(`${gdir}: нет каталога руководств`);
  for (const f of readdirSync(gdir).filter((x) => x.endsWith('.md')).sort()) {
    const id = basename(f, '.md');
    if (!ID_RE.test(id)) throw new Error(`guides/${f}: имя файла латиницей, цифрами, - и _`);
    const { meta, body } = parseFrontMatter(readFileSync(join(gdir, f), 'utf8'), `guides/${f}`);
    const errors = [];
    if (!meta.title || /ё/i.test(meta.title)) errors.push('title без «ё» обязателен');
    if (!/^\d+$/.test(meta.order || '')) errors.push('order: целое число');
    if (/ё/i.test(body)) errors.push('буква «ё» не используется');
    if (/^#{1,2}\s/m.test(body)) errors.push('заголовки # и ## в тексте руководства не используются (заголовок это title)');
    if (body.trim().length < 100) errors.push('текст короче 100 символов');
    errors.push(...linkErrors(body, prefixes));
    const rendered = renderMarkdown(body);
    if (!errors.length) errors.push(...renderedLinkErrors(rendered, prefixes));
    if (errors.length) throw new Error(`guides/${f}: ${errors.join('; ')}`);
    guides.set(id, { id, title: meta.title, order: Number(meta.order), html: rendered });
  }
  return guides;
}

function loadPage(dir, name, prefixes) {
  const file = join(dir, name);
  const { meta, body } = parseFrontMatter(readFileSync(file, 'utf8'), name);
  const errors = [];
  for (const k of ['title', 'description', 'heading', 'lead']) if (!meta[k]) errors.push(`нет ${k}`);
  if (meta.title && (meta.title.length < 50 || meta.title.length > 60)) errors.push(`title ${meta.title.length} символов, нужно 50-60`);
  if (meta.description && (meta.description.length < 70 || meta.description.length > 160)) errors.push(`description ${meta.description.length} символов, нужно 70-160`);
  if (/ё/i.test(JSON.stringify(meta) + body)) errors.push('буква «ё» не используется');
  if (/^#\s/m.test(body)) errors.push('заголовок первого уровня в тексте не используется');
  errors.push(...linkErrors(body, prefixes));
  const rendered = body.trim() ? renderMarkdown(body) : '';
  if (!errors.length) errors.push(...renderedLinkErrors(rendered, prefixes));
  if (errors.length) throw new Error(`${name}: ${errors.join('; ')}`);
  return { ...meta, html: rendered };
}

// Загружает и проверяет весь раздел. Любая ошибка формата роняет сборку со списком всех ошибок.
export function loadUpdates(dir, { today } = {}) {
  today = today || moscowToday();
  if (!existsSync(dir)) return null;
  const taxonomy = readJson(join(dir, 'taxonomy.json'));
  checkTaxonomy(taxonomy);
  const prefixes = taxonomy.platforms.flatMap((p) => p.source_prefixes);
  const guides = loadGuides(dir, prefixes);
  const section = loadPage(dir, 'section.md', prefixes);
  const method = loadPage(dir, 'method.md', prefixes);
  const rdir = join(dir, 'records');
  const all = [];
  const errors = [];
  const ids = new Map();
  for (const pdir of existsSync(rdir) ? readdirSync(rdir).sort() : []) {
    const full = join(rdir, pdir);
    if (!statSync(full).isDirectory()) { errors.push(`records/${pdir}: записи лежат в records/<площадка>/<id>.json`); continue; }
    for (const f of readdirSync(full).sort()) {
      const rel = `records/${pdir}/${f}`;
      if (!f.endsWith('.json')) { errors.push(`${rel}: только файлы .json`); continue; }
      let r;
      try { r = readJson(join(full, f)); } catch (err) { errors.push(err.message.replace(full + '/', rel.replace(f, ''))); continue; }
      const errs = recordErrors(r, { taxonomy, guides, today });
      if (r && r.id && f !== `${r.id}.json`) errs.push(`имя файла должно быть ${r.id}.json`);
      if (r && r.platform && r.platform !== pdir) errs.push(`лежит в records/${pdir}/, а platform «${r.platform}»`);
      if (r && r.id) {
        if (ids.has(r.id)) errs.push(`id «${r.id}» уже занят файлом ${ids.get(r.id)}`);
        ids.set(r.id, rel);
      }
      if (errs.length) errors.push(`${rel}: ${errs.join('; ')}`);
      else all.push(r);
    }
  }
  if (errors.length) throw new Error(`Справочник обновлений, ошибки формата (${errors.length}):\n- ${errors.join('\n- ')}`);
  // На сайт попадают только записи, принятые редакцией, с наступившей датой публикации.
  const records = all.filter((r) => r.editorial_status === 'published' && r.published_at <= today);
  records.sort((a, b) => (a.event_date < b.event_date ? 1 : a.event_date > b.event_date ? -1 : a.id.localeCompare(b.id)));
  return { taxonomy, guides, section, method, records, total: all.length };
}

// ---------- Страницы ----------

const byId = (list, id) => list.find((x) => x.id === id);
const platformPath = (p) => `${BASE}${p.id}/`;
const recordUrl = (r) => `${BASE}${r.platform}/#${r.id}`;
export function plural(n, one, few, many) {
  const a = n % 10, b = n % 100;
  return `${n} ${a === 1 && b !== 11 ? one : a >= 2 && a <= 4 && (b < 12 || b > 14) ? few : many}`;
}
const events = (n) => plural(n, 'событие', 'события', 'событий');
const lastmodOf = (records) => records.reduce((m, r) => [r.checked_at, r.published_at, m].sort().pop(), '');
// Дата сверки с источниками для читателя: день появления в справочнике проверкой не является.
const checkedOf = (records) => records.reduce((m, r) => (r.checked_at > m ? r.checked_at : m), '');

function dateRange(r, status) {
  const start = html`<time datetime="${r.event_date}">${dateRu(r.event_date)}</time>`;
  if (r.end_date) return html`${start} – <time datetime="${r.end_date}">${dateRu(r.end_date)}</time>`;
  if (status.final) return html`${start}, окончание источник не указал`;
  return start;
}

// Записи, чьи периоды пересекаются (одна площадка или разные): помогают не приписать изменение одному событию.
function overlaps(r, all) {
  const a0 = r.event_date;
  const a1 = r.end_date || r.event_date;
  return all.filter((x) => x.id !== r.id && x.event_date <= a1 && (x.end_date || x.event_date) >= a0).slice(0, 5);
}

function card(r, data) {
  const t = data.taxonomy;
  const status = byId(t.statuses, r.status);
  const scope = byId(t.scopes, r.scope);
  const guide = data.guides.get(r.guide_id);
  const near = overlaps(r, data.records);
  const host = new URL(r.source_url).hostname;
  return html`<article class="upd" id="${r.id}" data-category="${r.category}" data-importance="${r.importance}" data-status="${r.status}" data-year="${r.event_date.slice(0, 4)}">
<p class="upd-meta">${dateRange(r, status)}<span class="upd-st upd-st-${r.status}">${status.label}</span><span class="tag">${byId(t.categories, r.category).label}</span>${r.importance === 'major' ? html`<span class="upd-imp">${byId(t.importance, r.importance).label}</span>` : ''}</p>
<h3><a class="upd-a" href="#${r.id}">${r.title}</a></h3>
<p>${r.summary}</p>
<p class="upd-do"><b>Что сделать.</b> ${r.echo_advice}</p>
<details class="upd-more"><summary>Что измерять и где граница вывода</summary>
<dl class="upd-dl">
${r.specialist_note ? html`<dt>Комментарий специалиста</dt><dd>${r.specialist_note}</dd>` : ''}
<dt>Что измерять</dt><dd>${r.what_to_measure}</dd>
<dt>Граница вывода</dt><dd>${r.interpretation_limit}</dd>
<dt>Кому важно</dt><dd>${r.audience}</dd>
<dt>Охват</dt><dd>${scope ? scope.label : r.scope}</dd>
${r.duration_reported ? html`<dt>Длительность по источнику</dt><dd>${r.duration_reported}</dd>` : ''}
<dt>Как указана дата</dt><dd>${r.date_basis}</dd>
${near.length ? html`<dt>В тот же период</dt><dd><ul class="plain">${near.map((x) => html`<li><a href="${recordUrl(x)}">${x.title}</a></li>`)}</ul></dd>` : ''}
</dl>
${guide ? html`<p class="small">Методика: <a href="${BASE}metodika/#${guide.id}">${guide.title}</a></p>` : ''}
</details>
<p class="upd-src small">Первоисточник: <a href="${r.source_url}" rel="noopener" target="_blank">${host}</a>${r.source_locator ? html` (${r.source_locator})` : ''} · проверено <time datetime="${r.checked_at}">${dateRu(r.checked_at)}</time></p>
</article>`;
}

function select(name, label, options) {
  return html`<label class="upd-f"><span>${label}</span><select name="${name}"><option value="">Все</option>${options.map(([v, l, n]) => html`<option value="${v}">${l} (${n})</option>`)}</select></label>`;
}

function counted(records, key, list) {
  const n = new Map();
  for (const r of records) n.set(r[key], (n.get(r[key]) || 0) + 1);
  return list.filter((x) => n.has(x.id)).map((x) => [x.id, x.label, n.get(x.id)]);
}

function crumbs(items) {
  return html`<nav class="crumbs" aria-label="Хлебные крошки">${items.map((it, i) => (i < items.length - 1 ? html`<a href="${it.path}">${it.name}</a> / ` : html`${it.name}`))}</nav>`;
}

// Одно или два события не дают странице площадки своего содержания: описание, совет и что измерять уже есть на главной
// раздела, своего остаются служебные поля. Такую в поиск не отдаем (Issue #2006), третье событие открывает ее само.
export const INDEX_MIN_EVENTS = 3;

export function platformPage(p, data) {
  const t = data.taxonomy;
  const recs = data.records.filter((r) => r.platform === p.id);
  if (!recs.length) return null;
  const years = [...new Set(recs.map((r) => r.event_date.slice(0, 4)))];
  const yearCounts = years.map((y) => [y, y, recs.filter((r) => r.event_date.startsWith(y)).length]);
  const bc = [{ name: 'Главная', path: '/' }, { name: 'Обновления', path: BASE }, { name: p.name, path: platformPath(p) }];
  const others = t.platforms.filter((x) => x.id !== p.id && data.records.some((r) => r.platform === x.id));
  const body = html`<section class="hero hero-small upd-hero"><div class="wrap upd-narrow">
${crumbs(bc)}
<h1>${p.heading}</h1>
<p class="lead">${p.lead}</p>
<p class="small muted">${events(recs.length)} с ${years[years.length - 1]} по ${years[0]} год · данные проверены <time datetime="${checkedOf(recs)}">${dateRu(checkedOf(recs))}</time> · <a href="${BASE}metodika/">как читать справочник</a></p>
</div></section>
<section class="wrap upd-wrap">
<form class="upd-filters" aria-label="Фильтры событий" hidden>
${select('category', 'Тема', counted(recs, 'category', t.categories))}
${select('importance', 'Значимость', counted(recs, 'importance', t.importance))}
${select('status', 'Статус', counted(recs, 'status', t.statuses))}
${select('year', 'Год', yearCounts)}
<button class="btn btn-ghost btn-small" type="reset">Сбросить</button>
<p class="upd-count small muted" aria-live="polite"></p>
</form>
<nav class="upd-years small" aria-label="Годы">${years.map((y) => html`<a href="#y${y}">${y}</a>`)}</nav>
<p class="upd-empty notice" hidden>Под эти условия событий нет. <button class="link-btn" type="button" data-reset>Сбросить фильтры</button></p>
${years.map((y) => html`<section class="upd-year" id="y${y}" data-year="${y}"><h2>${y}</h2>${recs.filter((r) => r.event_date.startsWith(y)).map((r) => card(r, data))}</section>`)}
<aside class="upd-aside">
<h2>Первоисточники</h2>
<ul class="plain">${p.sources.map((s) => html`<li><a href="${s.url}" rel="noopener" target="_blank">${s.label}</a></li>`)}</ul>
<p class="small muted">Справочник не полный перечень изменений площадки. Значимость это редакционная оценка Echo AI для навигации, а не оценка ${p.name} и не прогноз потерь трафика.</p>
${others.length ? html`<p>Другие площадки: ${others.map((x, i) => html`${i ? ', ' : ''}<a href="${platformPath(x)}">${x.name}</a>`)}.</p>` : ''}
</aside>
</section>`;
  const url = abs(platformPath(p));
  return {
    path: platformPath(p), title: p.title, description: p.description, body, nav: BASE, lastmod: lastmodOf(recs), scripts: ['/updates.js'],
    noindex: recs.length < INDEX_MIN_EVENTS,
    breadcrumbs: bc,
    ld: [{ '@type': 'CollectionPage', '@id': url + '#page', url, name: p.heading, description: p.description, inLanguage: 'ru', isPartOf: { '@id': abs('/#site') }, about: { '@type': 'Thing', name: p.name }, dateModified: lastmodOf(recs), publisher: { '@id': abs('/#org') } }],
  };
}

export function alice(r) {
  return ['yandex', 'yandex-maps'].includes(r.platform) && ['ai_search', 'analytics'].includes(r.category)
    && /(?<![\p{L}\p{N}])алис(?:а|ы|е|у|ой|ою)(?![\p{L}\p{N}])/iu.test(r.title + ' ' + r.summary);
}

export function hubPage(data) {
  const t = data.taxonomy;
  const s = data.section;
  const bc = [{ name: 'Главная', path: '/' }, { name: 'Обновления', path: BASE }];
  const groups = t.groups.map((g) => ({
    g,
    platforms: t.platforms.filter((p) => p.group === g.id).sort((a, b) => a.order - b.order)
      .map((p) => ({ p, recs: data.records.filter((r) => r.platform === p.id) })).filter((x) => x.recs.length),
  })).filter((x) => x.platforms.length);

  const pname = (id) => byId(t.platforms, id).name;
  const months = new Map();
  const platforms = groups.flatMap(group => group.platforms.map(item => item.p));
  const priority = ['gigachat', 'yandex', 'chatgpt', 'google', 'bing'];
  platforms.sort((a,b) => (priority.indexOf(a.id) + 1 || 99) - (priority.indexOf(b.id) + 1 || 99));
  for (const r of data.records) {
    const key = r.event_date.slice(0, 7);
    if (!months.has(key)) months.set(key, []);
    months.get(key).push(r);
  }
  const monthName = new Intl.DateTimeFormat('ru-RU', {month:'long',year:'numeric',timeZone:'UTC'});
  let index = 0;
  const body = html`<section class="radar">
<div class="radar-head"><h1>${s.heading}</h1>
<p>${s.lead}</p>
<a href="${BASE}metodika/${data.guides.has('ai-visibility') ? '#ai-visibility' : ''}">Как попасть в ответы ИИ →</a></div>
${data.records.length ? html`<form class="radar-tools" hidden>
<button type="button" data-p="" aria-pressed="true">Все</button>
${data.records.some(alice) ? html`<button type="button" data-p="@alice" aria-pressed="false">Алиса AI</button>` : ''}
${platforms.map(p => html`<button type="button" data-p="${p.id}" aria-pressed="false">${p.id === 'chatgpt' ? 'ChatGPT Search' : p.name}</button>`)}
<button type="button" data-p="@ai" aria-pressed="false">✧ Поиск с ИИ</button>
<select aria-label="Год"><option value="">Все годы</option>${[...new Set(data.records.map(r=>r.event_date.slice(0,4)))].map(y=>html`<option>${y}</option>`)}</select>
<label><input type="checkbox"> Важное</label><input type="search" placeholder="Найти событие" aria-label="Найти событие">
</form>
<p class="radar-empty" role="status" hidden>Нет событий с такими фильтрами. <button type="button">Сбросить</button></p>` : ''}
<div class="radar-line" aria-label="Последние события">
${[...months].map(([key, rows]) => html`<section class="radar-month"><h2>${monthName.format(new Date(key + '-01'))}</h2>
${rows.map(r => html`<details class="radar-item ${index++ % 2 ? 'right' : ''}" data-platform="${r.platform}" data-yr="${key.slice(0,4)}" data-major="${r.importance}" data-ai="${alice(r) ? 'alice' : r.category === 'ai_search' ? 'ai' : ''}">
<summary><span class="radar-meta"><b>${alice(r) ? 'Алиса AI · ' + pname(r.platform) : pname(r.platform)}</b><time datetime="${r.event_date}">${dateRu(r.event_date)}</time></span>
<strong>${r.title}</strong><span class="radar-meta"><span>${byId(t.categories,r.category).label}</span>${r.importance==='major' ? '★ Важное' : ''}</span></summary>
<div><p>${r.summary}</p><b>Что проверить</b><p>${r.echo_advice}</p><b>Что измерять</b><p>${r.what_to_measure}</p><p>${r.interpretation_limit}</p>
<a href="${recordUrl(r)}">Подробнее</a> · <a href="${r.source_url}" target="_blank" rel="noopener">Первоисточник ↗</a></div></details>`)}
</section>`)}
</div></section>
<section class="wrap upd-wrap">
${data.records.length ? '' : html`<p class="notice">Справочник готовим: события появятся после редакционной проверки.</p>`}
${groups.map(({ g, platforms }) => html`<h2>${g.label}</h2><ul class="cards upd-plat">${platforms.map(({ p, recs }) => html`<li class="card"><a class="card-t" href="${platformPath(p)}">${p.heading}</a><p class="muted">${events(recs.length)} с ${recs[recs.length - 1].event_date.slice(0, 4)} года, последнее <time datetime="${recs[0].event_date}">${dateRu(recs[0].event_date)}</time></p><p class="small">${p.lead}</p></li>`)}</ul>`)}
<div class="prose upd-prose">${raw(s.html)}
<p><a class="link-arrow" href="${BASE}metodika/">Методика: что проверять после обновления</a></p></div>
</section>`;
  return {
    path: BASE, scripts: ['/radar.js'], title: s.title, description: s.description, body, nav: BASE, lastmod: lastmodOf(data.records) || undefined,
    noindex: !data.records.length, breadcrumbs: bc,
    ld: [{ '@type': 'CollectionPage', '@id': abs(BASE) + '#page', url: abs(BASE), name: s.heading, description: s.description, inLanguage: 'ru', isPartOf: { '@id': abs('/#site') }, publisher: { '@id': abs('/#org') }, ...(data.records.length ? { dateModified: lastmodOf(data.records) } : {}) }],
  };
}

export function methodPage(data) {
  const m = data.method;
  const guides = [...data.guides.values()].sort((a, b) => a.order - b.order || a.id.localeCompare(b.id));
  const bc = [{ name: 'Главная', path: '/' }, { name: 'Обновления', path: BASE }, { name: 'Методика', path: `${BASE}metodika/` }];
  const count = (id) => data.records.filter((r) => r.guide_id === id).length;
  const body = html`<article class="wrap prose">
${crumbs(bc)}
<h1>${m.heading}</h1>
<p class="lead">${m.lead}</p>
${raw(m.html)}
<nav aria-label="Разделы методики"><ol>${guides.map((g) => html`<li><a href="#${g.id}">${g.title}</a></li>`)}</ol></nav>
${guides.map((g) => html`<section id="${g.id}" class="upd-guide"><h2>${g.title}</h2>${raw(g.html)}${count(g.id) ? html`<p class="small muted">Событий справочника с этой методикой: ${count(g.id)}.</p>` : ''}</section>`)}
<hr>
<p class="small muted">Echo AI не обещает позиции, трафик и упоминания в нейросетях. Нашли ошибку в справочнике: <a href="/kontakty/">напишите нам</a>.</p>
</article>`;
  return {
    path: `${BASE}metodika/`, title: m.title, description: m.description, body, nav: BASE, breadcrumbs: bc, lastmod: lastmodOf(data.records) || undefined,
    ld: [{ '@type': 'WebPage', url: abs(`${BASE}metodika/`), name: m.heading, description: m.description, inLanguage: 'ru', isPartOf: { '@id': abs('/#site') } }],
  };
}

export function updatesPages(data) {
  if (!data) return [];
  const plats = [...data.taxonomy.platforms].sort((a, b) => a.order - b.order);
  return [hubPage(data), methodPage(data), ...plats.map((p) => platformPage(p, data))].filter(Boolean);
}
