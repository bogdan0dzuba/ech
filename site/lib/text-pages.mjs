// Текстовые страницы сайта: site/pages/<slug>.md это данные, а не код. Файл отдает /<slug>/, сам попадает в карту сайта,
// llms.txt и (footer: yes) в подвал. Такой файл выходит на сайт быстрым путем: с одной короткой приемкой и без выката
// продукта (docs/REVIEW-TIERS.md, раздел 1в), поэтому разбор строгий: только текст Markdown, без HTML, картинок и
// неизвестных полей, имя не занимает адрес страницы, которую собирает код (политика, согласие, главная и другие).
import { existsSync, lstatSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { html, raw } from './html.mjs';
import { parseFrontMatter, renderMarkdown, validDate } from './blog.mjs';
import { abs } from './layout.mjs';
import { INDUSTRIES_PATH, INDUSTRY_NAMES } from './industries.mjs';
import { SERVICE_NAMES } from './services.mjs';

const NAME = /^([a-z0-9]+(?:-[a-z0-9]+)*)\.md$/;
const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const REQUIRED = ['title', 'description', 'heading', 'short', 'updated'];
// industry: страница под отрасль покупателя (lib/industries.mjs), одна на отрасль
// service: страница услуги (lib/services.mjs), одна на услугу; posts: ее статьи блога, имена через запятую
const OPTIONAL = ['updated_label', 'footer', 'industry', 'service', 'posts'];
// Согласие и политика о персональных данных меняются только с приемкой полного уровня; страница согласия собирается не при всех
// настройках, поэтому проверки занятых адресов в build.mjs мало.
const RESERVED = ['soglasie', 'soglasie-na-pisma', 'politika-konfidencialnosti'];

export function parseTextPage(name, text) {
  const { meta, body } = parseFrontMatter(text, name);
  const errors = [];
  const slug = (name.match(NAME) || [])[1];
  if (!slug) errors.push('имя файла: латиница, цифры, дефисы и .md');
  if (RESERVED.includes(slug)) errors.push('адрес уже занят страницей о персональных данных, она меняется только с приемкой полного уровня');
  for (const k of REQUIRED) if (!meta[k]) errors.push(`нет ${k}`);
  for (const k of Object.keys(meta)) if (!REQUIRED.includes(k) && !OPTIONAL.includes(k)) errors.push(`неизвестное поле ${k}`);
  if (meta.updated && !validDate(meta.updated)) errors.push('updated: существующая дата в формате ГГГГ-ММ-ДД');
  if (meta.footer && !['yes', 'no'].includes(meta.footer)) errors.push('footer: yes или no');
  if (meta.industry !== undefined && !INDUSTRY_NAMES.includes(meta.industry)) errors.push(`industry: одно из ${INDUSTRY_NAMES.join(', ')}`);
  if (meta.industry && meta.footer === 'yes') errors.push('footer: страница отрасли стоит в меню «Отрасли», а не в подвале');
  if (meta.service !== undefined && !SERVICE_NAMES.includes(meta.service)) errors.push(`service: одно из ${SERVICE_NAMES.join(', ')}`);
  if (meta.service && (meta.industry || meta.footer === 'yes')) errors.push('service: страница услуги стоит в меню «Услуги», без industry и footer');
  const posts = meta.posts === undefined ? [] : meta.posts.split(',').map((x) => x.trim());
  if (posts.length && !meta.service) errors.push('posts: только у страницы услуги (service)');
  if (posts.some((x) => !SLUG.test(x))) errors.push('posts: имена статей блога через запятую');
  if (new Set(posts).size < posts.length) errors.push('posts: статья названа дважды');
  if (meta.title && (meta.title.length < 50 || meta.title.length > 60)) errors.push(`title ${meta.title.length} символов, нужно 50-60`);
  if (meta.description && (meta.description.length < 70 || meta.description.length > 160)) errors.push(`description ${meta.description.length} символов, нужно 70-160`);
  if (/ё/i.test(text)) errors.push('буква «ё» не используется');
  if (!body.trim()) errors.push('нет текста');
  if (/^ {0,3}#\s/m.test(body) || /^ {0,3}=+\s*$/m.test(body)) errors.push('заголовок первого уровня берется из heading, в тексте начинайте с ##');
  if (/<[a-z!/?]/i.test(body)) errors.push('HTML в тексте не допускается');
  const content = renderMarkdown(body);
  if (content.includes('<img')) errors.push('картинки на текстовой странице не допускаются');
  if (/<(h1|input)\b/.test(content)) errors.push('заголовок первого уровня и флажки на текстовой странице не допускаются');
  if (errors.length) throw new Error(`site/pages/${name}: ${errors.join('; ')}`);
  const path = `/${slug}/`;
  const page = html`
<article class="wrap prose">
<nav class="crumbs" aria-label="Хлебные крошки"><a href="/">Главная</a> / ${meta.industry ? html`<a href="${INDUSTRIES_PATH}">Отрасли</a> / ` : ''}${meta.short}</nav>
<h1>${meta.heading}</h1>
${meta.updated_label ? html`<p class="muted small">${meta.updated_label} ${meta.updated.split('-').reverse().join('.')}.</p>` : ''}
${raw(content.replaceAll('<ul>', '<ul class="check">'))}</article>`;
  return {
    path, lastmod: meta.updated, title: meta.title, description: meta.description, body: page, nav: '',
    // текст страницы отрасли раскладывает по блокам lib/industry/landing.mjs
    ...(meta.industry ? { md: body, heading: meta.heading } : {}),
    short: meta.short, footer: meta.footer === 'yes', industry: meta.industry || '', service: meta.service || '', posts,
    breadcrumbs: [{ name: 'Главная', path: '/' }, ...(meta.industry ? [{ name: 'Отрасли', path: INDUSTRIES_PATH }] : []), { name: meta.short, path }],
    ...(meta.industry || meta.service ? { ld: [{ '@type': 'Service', '@id': abs(`${path}#service`), name: meta.heading, description: meta.description, serviceType: meta.service || 'SEO и GEO',
      provider: { '@id': abs('/#org') }, areaServed: 'RU', ...(meta.industry ? { audience: { '@type': 'BusinessAudience', audienceType: meta.industry } } : {}), url: abs(path) }] } : {}),
  };
}

export function loadTextPages(dir) {
  if (!existsSync(dir)) return [];
  const pages = readdirSync(dir).sort().map((f) => {
    if (!lstatSync(join(dir, f)).isFile()) throw new Error(`site/pages/${f}: только обычные файлы .md (не ссылка и не каталог)`);
    return parseTextPage(f, readFileSync(join(dir, f), 'utf8'));
  });
  for (const [key, what] of [['industry', 'отрасли'], ['service', 'услуги']]) {
    const twice = pages.find((p, i) => p[key] && pages.findIndex((x) => x[key] === p[key]) < i);
    if (twice) throw new Error(`site/pages: у ${what} «${twice[key]}» две страницы, нужна одна`);
  }
  return pages;
}
