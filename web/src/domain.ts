/** Метка xn-- обратно в буквы (RFC 3492): сервер хранит адрес в punycode, а человеку нужен читаемый домен. */
function decodeLabel(label: string): string {
  if (!label.startsWith("xn--")) return label;
  const input = label.slice(4);
  const cut = input.lastIndexOf("-");
  const out = cut > 0 ? Array.from(input.slice(0, cut)) : [];
  let n = 128;
  let i = 0;
  let bias = 72;
  for (let pos = cut > 0 ? cut + 1 : 0; pos < input.length;) {
    const start = i;
    for (let w = 1, k = 36; ; k += 36) {
      const c = input.charCodeAt(pos++);
      const digit = c >= 48 && c <= 57 ? c - 22 : c >= 97 && c <= 122 ? c - 97 : 36;
      if (digit >= 36) return label;
      i += digit * w;
      const t = k <= bias ? 1 : k >= bias + 26 ? 26 : k - bias;
      if (digit < t) break;
      w *= 36 - t;
    }
    const size = out.length + 1;
    let delta = Math.floor((i - start) / (start === 0 ? 700 : 2));
    delta += Math.floor(delta / size);
    let k = 0;
    for (; delta > 455; k += 36) delta = Math.floor(delta / 35);
    bias = k + Math.floor((36 * delta) / (delta + 38));
    n += Math.floor(i / size);
    i %= size;
    if (n > 0x10ffff) return label;
    out.splice(i++, 0, String.fromCodePoint(n));
  }
  return out.join("");
}

/** Имя хоста буквами: «xn--...» из адреса сайта клиент не узнает. */
export const decodeHost = (host: string): string => host.split(".").map(decodeLabel).join(".");

/** Адрес сайта для показа: без протокола, «www.» и косой черты в конце, кириллический домен буквами. */
export function readableSite(url: string | null | undefined): string | null {
  const rest = url?.replace(/^https?:\/\//i, "").replace(/^www\.(?=[^/]+\.)/i, "").replace(/\/$/, "");
  if (!rest) return null;
  const [host, ...path] = rest.split("/");
  return [decodeHost(host), ...path].join("/");
}

/** Подпись клиента с адресом: название и сайт через «·», а если название и есть этот сайт, то один раз. */
export function clientLabel(name: string, siteUrl: string | null | undefined, noSite?: string): string {
  const site = readableSite(siteUrl) ?? noSite;
  return !site || isSiteName(name, siteUrl) ? name : `${name} · ${site}`;
}

/** Название клиента это и есть его сайт (регистр не в счет): тогда рядом с сайтом его не повторяют. */
export const isSiteName = (name: string, siteUrl: string | null | undefined): boolean =>
  readableSite(siteUrl)?.toLowerCase() === readableSite(name)?.toLowerCase();
