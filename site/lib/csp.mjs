// Политика содержимого страниц (Content-Security-Policy, Issue #637, A10-06): что странице можно загрузить и выполнить.
// Встроенный код разрешен только по отпечатку, поэтому политика собирается вместе со страницами и лежит рядом файлом
// csp.txt, а Caddy отдает его заголовком (ops/Caddyfile). Так код страницы и его отпечаток не расходятся при выкате.
import { createHash } from 'node:crypto';

// Комментарий либо тег целиком: знак > внутри кавычек тег не закрывает, поэтому слова в значениях атрибутов за код не сходят
const TOKEN = /<!--[\s\S]*?-->|<\/?([a-z][^\s/>]*)((?:"[^"]*"|'[^']*'|[^'">])*)>/gi;
const ATTR = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
const RAW = new Set(['script', 'style', 'title', 'textarea']);
const DATA = /^application\/(ld\+)?json$/i; // данные браузер не выполняет, отпечаток им не нужен

/**
 * Отпечатки встроенных скриптов страницы. Чего политика не пропустит и отпечатком не разрешить (обработчик в атрибуте,
 * ссылка javascript:, скрипт с чужого адреса), останавливает сборку.
 */
export function scriptHashes(page, name = 'страница') {
  const refuse = (what) => { throw new Error(`${name}: ${what}, политика страниц это не пропустит (docs/PAGE-POLICY.md)`); };
  // Такой комментарий браузер закрывает сразу, а разбор ниже искал бы следующий --> и пропустил бы код между ними
  if (/<!---?>/.test(page)) refuse('пустой комментарий <!--> или <!--->');
  const html = page.replace(/\r\n?/g, '\n'); // браузер считает отпечаток по тексту после разбора: CRLF к этому времени уже LF
  const hashes = [];
  const token = new RegExp(TOKEN);
  for (let m; (m = token.exec(html));) {
    const tag = m[1]?.toLowerCase();
    if (!tag || m[0][1] === '/') continue;
    const attrs = new Map([...m[2].matchAll(ATTR)].map((a) => [a[1].toLowerCase(), a[2] ?? a[3] ?? a[4] ?? '']));
    for (const [key, value] of attrs) {
      if (/^on[a-z]+$/.test(key)) refuse(`код в атрибуте ${key}, перенесите его в скрипт`);
      if (['href', 'src', 'action', 'formaction', 'xlink:href'].includes(key) && /^\s*javascript:/i.test(value)) refuse(`ссылка javascript: в ${key}`);
    }
    if (!RAW.has(tag)) continue;
    const close = new RegExp(`</${tag}(?=[\\s/>])`, 'gi');
    close.lastIndex = token.lastIndex;
    const end = close.exec(html)?.index ?? html.length;
    if (tag === 'script') {
      const src = attrs.get('src');
      if (src === undefined) {
        if (!DATA.test((attrs.get('type') ?? '').trim())) hashes.push(`'sha256-${createHash('sha256').update(html.slice(token.lastIndex, end)).digest('base64')}'`);
      } else if (!/^\/(?!\/)/.test(src)) refuse(`скрипт с чужого адреса ${src}`);
    }
    token.lastIndex = end;
  }
  return hashes;
}

/**
 * Адреса Яндекс Метрики: код счетчика, прием данных (Вебвизор по wss) и узлы стран, на которые счетчик переходит сам.
 * Перечень стран взят из кода счетчика (npm yandex-metrica-watch 1.462.0). Картинки разрешены с любого адреса https:
 * ими счетчик передает просмотры, и на них могут ссылаться статьи.
 */
const METRIKA_HOSTS = [...'ru by kz az kg lv md tj tm uz ee fr lt com co.il com.ge com.am com.tr com.ru'.split(' ').map((zone) => `mc.yandex.${zone}`), 'mc.webvisor.org'];
const metrikaHttps = METRIKA_HOSTS.map((h) => `https://${h}`);
export const METRIKA = {
  script: ['https://mc.yandex.ru', 'https://mc.yandex.com', 'https://yastatic.net'],
  connect: [...metrikaHttps, ...METRIKA_HOSTS.map((h) => `wss://${h}`)],
  frame: ['blob:', ...metrikaHttps],
};

/**
 * Строка политики. frame-ancestors повторяет X-Frame-Options SAMEORIGIN из ops/Caddyfile; в метатеге (meta: true) браузер
 * его не принимает и пишет об этом в консоль.
 */
export function policy({ hashes = [], script = [], connect = [], img = [], frame = [], meta = false }) {
  const list = (...parts) => [...new Set(parts.flat())].join(' ');
  return [
    "default-src 'self'",
    `script-src ${list("'self'", [...hashes].sort(), script)}`,
    // атрибуты style есть в разметке сайта, печать предложения вставляет <style>: стили данных не читают и кода не запускают
    "style-src 'self' 'unsafe-inline'",
    `img-src ${list("'self'", 'data:', 'blob:', img)}`,
    "font-src 'self' data:",
    `connect-src ${list("'self'", connect)}`,
    `frame-src ${frame.length ? list(frame) : "'none'"}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    ...(meta ? [] : ["frame-ancestors 'self'"]),
  ].join('; ');
}
