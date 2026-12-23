// Проверка адреса сайта в форме подключения (портировано из прототипа seo-engine). Это первый заслон от внутренних
// адресов; сервер обязан повторить проверку после разрешения DNS и после каждого перенаправления.

export type UrlCheck =
  | { ok: true; url: string; host: string }
  | { ok: false; reason: 'empty' | 'scheme' | 'format' | 'internal' | 'ip' | 'credentials' | 'port'; message: string };

const BLOCKED_SUFFIXES = ['.local', '.localhost', '.internal', '.lan', '.home', '.corp', '.intranet', '.test', '.invalid', '.onion', '.arpa'];

function ipv4Private(host: string): boolean | null {
  const m = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (!m) return null;
  const [a, b] = [Number(m[1]), Number(m[2])];
  if ([m[1], m[2], m[3], m[4]].some((x) => Number(x) > 255)) return true;
  return (
    a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) ||
    (a === 192 && b === 0) ||
    (a === 198 && (b === 18 || b === 19))
  );
}

export function checkSiteUrl(input: string): UrlCheck {
  const raw = input.trim();
  if (!raw) return { ok: false, reason: 'empty', message: 'Введите адрес сайта, например company.ru' };
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(raw) ? raw : `https://${raw}`;
  let u: URL;
  try {
    u = new URL(withScheme);
  } catch {
    return { ok: false, reason: 'format', message: 'Не получилось разобрать адрес. Проверьте, что он похож на company.ru' };
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') {
    return { ok: false, reason: 'scheme', message: 'Подходят только адреса сайтов, начинающиеся с http или https' };
  }
  if (u.username || u.password) {
    return { ok: false, reason: 'credentials', message: 'Уберите из адреса логин и пароль. Они нам не нужны' };
  }
  if (u.port && u.port !== '80' && u.port !== '443') {
    return { ok: false, reason: 'port', message: 'Проверяем только публичные сайты на стандартных портах' };
  }
  const host = u.hostname.toLowerCase().replace(/\.$/, '');
  if (host.startsWith('[') || host.includes(':')) {
    return { ok: false, reason: 'ip', message: 'Введите доменное имя сайта, а не IP-адрес' };
  }
  const v4 = ipv4Private(host);
  if (v4 !== null || /^\d+$/.test(host) || /^0x[0-9a-f]+$/i.test(host)) {
    return v4 === false
      ? { ok: false, reason: 'ip', message: 'Введите доменное имя сайта, а не IP-адрес' }
      : { ok: false, reason: 'internal', message: 'Это внутренний или служебный адрес. Проверяем только публичные сайты' };
  }
  if (host === 'localhost' || BLOCKED_SUFFIXES.some((s) => host.endsWith(s))) {
    return { ok: false, reason: 'internal', message: 'Это внутренний или служебный адрес. Проверяем только публичные сайты' };
  }
  const labels = host.split('.');
  const validLabel = (l: string) => /^(?!-)(?!.*-$)[a-z0-9Ѐ-ӿ-]{1,63}$/i.test(l) || /^xn--[a-z0-9-]+$/.test(l);
  if (labels.length < 2 || !labels.every(validLabel) || !/^([a-z]{2,63}|xn--[a-z0-9-]+|[Ѐ-ӿ]{2,63})$/i.test(labels[labels.length - 1])) {
    return { ok: false, reason: 'format', message: 'Похоже, в адресе опечатка. Пример: company.ru или сайт.рф' };
  }
  return { ok: true, url: `${u.protocol}//${host}${u.pathname === '/' ? '' : u.pathname}`, host };
}

/** Адрес сайта Вебмастера из идентификатора вида `https:example.ru:443` для показа клиенту: `example.ru`,
 *  с `http://` для сайта без шифрования и с портом, если он не стандартный. Нечитаемый идентификатор: null
 *  (экран тогда пишет «сайт выбран», выдумывать адрес нельзя). */
export function webmasterHostName(hostId: string | null | undefined): string | null {
  const m = /^(https?):([^:/\s]+):(\d{1,5})$/i.exec((hostId ?? '').trim());
  if (!m) return null;
  const scheme = m[1].toLowerCase();
  const host = m[2].toLowerCase();
  const port = Number(m[3]);
  if (port < 1 || port > 65535) return null;
  const standard = scheme === 'https' ? 443 : 80;
  const shown = port === standard ? host : `${host}:${port}`;
  return scheme === 'http' ? `http://${shown}` : shown;
}
