/** Тексты оформления канала Дзена из названия клиента и анкеты «О компании»: собираются в браузере, без нейросетей. */

export const DZEN_DESCRIPTION_MAX = 300;
const NAME_MAX = 60;

const RU: Record<string, string> = {
  а: "a", б: "b", в: "v", г: "g", д: "d", е: "e", ж: "zh", з: "z", и: "i", й: "y", к: "k", л: "l", м: "m", н: "n", о: "o", п: "p",
  р: "r", с: "s", т: "t", у: "u", ф: "f", х: "h", ц: "ts", ч: "ch", ш: "sh", щ: "sch", ъ: "", ы: "y", ь: "", э: "e", ю: "yu", я: "ya",
};
const latin = (s: string) => s.toLowerCase().replace(/ё/g, "е").replace(/[а-я]/g, (c) => RU[c] ?? "");

/** Ссылки, почту и телефоны (от 10 цифр) в открытое описание канала не переносим. Отбор по образцу, клиент читает сам.
 *  Почта без «@» внутри частей: иначе на строке «a@a@a@…» вкладка зависает. */
const clean = (s: string) =>
  s.replace(/[^\s@,;:]+@[^\s@,;:]+\.[^\s@,;:.]+/g, "")
    .replace(/(?:https?:\/\/|www\.)\S+/gi, "")
    .replace(/(?:[a-zа-я0-9-]{1,63}\.)+(?:ru|su|рф|com|net|org|me|io|tech|by|kz)(?![a-zа-я0-9])(?:\/[^\s,;]*)?/gi, "")
    .replace(/\+?\d(?:[\s().-]{0,3}\d){9,14}/g, "")
    .replace(/\s+/g, " ").replace(/ ([.,;:])/g, "$1").trim();
const items = (s: string) => s.split(/[\n;]+/).map((x) => clean(x.replace(/^\s*(?:[-•*–—]|\d+[.)])\s*/, "")).replace(/[.,:]+$/, "")).filter(Boolean);
const upper = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const sentence = (s: string) => (/[.!?]$/.test(s) ? upper(s) : `${upper(s)}.`);

/** Имя домена клиента без зоны: «www.lida-ai.ru» -> «lida-ai». null, если это не адрес. */
function domainLabel(value: string): string | null {
  const host = value.trim().toLowerCase().replace(/^https?:\/\//, "").split("/")[0].replace(/^www\./, "").replace(/\.$/, "");
  const parts = host.split(".");
  if (parts.length < 2 || /\s/.test(host) || !parts.every(Boolean)) return null;
  const compound = parts.length > 2 && ["com", "co", "net", "org"].includes(parts[parts.length - 2]); // kuhni.com.ru
  return parts[parts.length - (compound ? 3 : 2)];
}

/** Название проекта по-человечески: адрес «lida-ai.ru» становится «Lida AI». */
export function channelBase(name: string): string {
  const label = domainLabel(name);
  if (!label) return name.trim();
  return label.split(/[-_]+/).map((w) => (w.length <= 2 ? w.toUpperCase() : upper(w))).join(" ");
}

export function channelNames(name: string, company: string, services: string): string[] {
  const base = channelBase(name);
  // «ВентПром, вентиляция для складов»: название второй раз не повторяем
  let what = clean(company.split(/[\n.!?;:(]| — | – /)[0] ?? "").replace(/,+$/, "");
  if (what.toLowerCase().startsWith(base.toLowerCase())) what = what.slice(base.length).replace(/^[\s,-]+/, "");
  const more = [what, items(services)[0] ?? ""].filter(Boolean).map((x) => `${base} | ${upper(x)}`).filter((x) => x.length <= NAME_MAX);
  return [...new Set([base.slice(0, 140), ...more])].filter(Boolean); // само название есть всегда, даже длинное
}

/** Не длиннее 300 знаков: целыми предложениями и пунктами, режем по слову только слишком длинное первое. */
export function channelDescription(company: string, services: string, regions: string): string {
  let out = "";
  const add = (part: string) => {
    const next = out ? `${out} ${part}` : part;
    if (next.length <= DZEN_DESCRIPTION_MAX) out = next;
    return out === next;
  };
  const about = clean(company);
  if (about && !add(sentence(about))) {
    // без просмотра назад в регулярном выражении: старый Safari его не понимает (regexSupport.test.ts)
    for (const s of about.match(/.+?(?:[.!?]+(?=\s|$)|$)/g) ?? []) if (!add(sentence(s.trim()))) break;
    if (!out) out = `${upper(about.slice(0, DZEN_DESCRIPTION_MAX).replace(/\s+\S*$/, "").replace(/[\s,;:.-]+$/, ""))}.`.slice(0, DZEN_DESCRIPTION_MAX);
  }
  const list = items(services);
  for (let n = list.length; n > 0; n--) if (add(`Услуги: ${list.slice(0, n).join(", ")}.`)) break;
  const where = items(regions).join(", ");
  if (where) add(`Регионы: ${where}.`);
  return out;
}

/** Короткий адрес канала латиницей, 4-32 знака: из домена сайта и из названия. Занят ли он, отсюда не видно. */
export function channelHandles(name: string, siteUrl: string | null | undefined): string[] {
  const words = [domainLabel(siteUrl ?? ""), channelBase(name)]
    .map((x) => (x && !x.startsWith("xn--") ? latin(x).split(/[^a-z0-9]+/).filter(Boolean) : []))
    .filter((w) => w.length);
  const all = words.flatMap((w) => [w.join("_"), w.join("")]);
  const fit = (list: string[]) => [...new Set(list)].filter((x) => x.length >= 4 && x.length <= 32);
  return fit([...all, ...all.map((x) => `${x}_blog`)]).slice(0, 3);
}

export const inviteText = (channel: string, url: string) =>
  `Мы открыли канал «${channel}» в Дзене: пишем о своей работе и отвечаем на частые вопросы. Подпишитесь, пожалуйста: ${url}`;
