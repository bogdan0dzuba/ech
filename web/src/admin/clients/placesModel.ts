// «Где появиться» (Issue #2063): что делать с сайтами, на которые ссылаются ответы нейросетей. Без React и сети.
// Чужой сайт программа не читает: по адресу видно только, карта это, площадка для статей или обычная страница.
import type { AiAsked, AiGap, AiSite } from "../../api/aiInsights";
import { decodeHost } from "../../domain";
import { systemTitle } from "../../screens/aiVisibilityModel";
import { fmtDate } from "../../ui/kit";

export type PlaceKind = "card" | "ask" | "publish" | "reviews" | "rival" | "closed";

/** Адрес, вид, название, если домен его не объясняет. С путем: только этот раздел сайта. */
const KNOWN: [string, PlaceKind, string?][] = [
  ["yandex.ru/maps", "card", "Яндекс Карты"], ["yandex.com/maps", "card", "Яндекс Карты"], ["yandex.ru/profile", "card", "Яндекс Карты"],
  ["yandex.ru/uslugi", "card", "Яндекс Услуги"], ["uslugi.yandex.ru", "card", "Яндекс Услуги"],
  ["google.com/maps", "card", "Google Карты"], ["google.ru/maps", "card", "Google Карты"],
  ["2gis.ru", "card", "2ГИС"], ["2gis.com", "card", "2ГИС"],
  ["zoon.ru", "card"], ["yell.ru", "card"], ["orgpage.ru", "card"], ["spravker.ru", "card"], ["flamp.ru", "card"],
  ["avito.ru", "card"], ["profi.ru", "card"], ["youdo.com", "card"],
  ["dzen.ru", "publish", "Дзен"], ["vk.com", "publish", "ВКонтакте"], ["vk.ru", "publish", "ВКонтакте"], ["vkvideo.ru", "publish", "VK Видео"],
  ["rutube.ru", "publish", "RUTUBE"], ["youtube.com", "publish", "YouTube"], ["youtu.be", "publish", "YouTube"], ["tenchat.ru", "publish", "TenChat"], ["t.me", "publish", "Telegram"],
  ["otzovik.com", "reviews"], ["irecommend.ru", "reviews"], ["otzyvru.com", "reviews"],
  ["wikipedia.org", "closed"], ["ruwiki.ru", "closed"], ["gov.ru", "closed"], ["gosuslugi.ru", "closed"], ["consultant.ru", "closed"], ["garant.ru", "closed"], ["cntd.ru", "closed"],
  ["rusprofile.ru", "closed"], ["list-org.com", "closed"], ["checko.ru", "closed"],
];

function known(url: string): [PlaceKind, string | undefined] | null {
  let at: URL;
  try { at = new URL(url); } catch { return null; }
  const host = at.hostname.toLowerCase();
  const hit = KNOWN.find(([where]) => {
    const [name, section] = where.split("/");
    return (host === name || host.endsWith(`.${name}`)) && (!section || at.pathname === `/${section}` || at.pathname.startsWith(`/${section}/`));
  });
  return hit ? [hit[1], hit[2]] : null;
}

const GROUPS: { kind: Exclude<PlaceKind, "closed">; title: string; what: string }[] = [
  { kind: "card", title: "Завести или дополнить карточку", what: "Карты, справочники и площадки услуг. В карточке нужны услуги с ценами, фото, телефон и ссылка на сайт. На картах это бесплатно." },
  { kind: "ask", title: "Попросить добавить клиента", what: "Откройте страницу. Если это подборка или обзор, напишите автору: платить не нужно, письмо отправляйте с согласия клиента. Если это сайт похожей компании, сделайте у клиента свою страницу об этой услуге, с ценой и городом." },
  { kind: "rival", title: "Сделать у клиента страницу не хуже", what: "На эти страницы конкурентов нейросеть ссылается. Посмотрите, что на них есть: цена, город, сроки, примеры работ." },
  { kind: "publish", title: "Публиковать самим", what: "Статья, пост или ролик от имени компании с ответом на вопрос покупателя." },
  { kind: "reviews", title: "Собирать отзывы настоящих клиентов", what: "Просите всех заказчиков одинаково, без подарков и скидок: такие отзывы снимают." },
];

export interface PlaceRow { key: string; name: string; answers: number; pages: string[] }
export interface PlaceGroup { kind: PlaceKind; title: string; what: string; rows: PlaceRow[] }

/** Сайты по делам: одно дело, под ним места. Сайт клиента сюда не входит, о нем говорит строка сверху. */
export function placeGroups(sites: AiSite[]): { groups: PlaceGroup[]; closed: string[] } {
  const rows = sites.filter((s) => s.owner !== "own").map((s) => {
    const domain = decodeHost(s.domain);
    if (s.owner === "competitor") return { kind: "rival" as const, row: { key: s.domain, name: s.competitor && s.competitor !== domain ? `${s.competitor}, ${domain}` : domain, answers: s.answers, pages: s.pages } };
    // У большого сайта разделы разные: в Яндекс Карты можно попасть, даже если чаще цитируют другую его страницу
    const pages = s.pages.length > 0 ? s.pages : [`https://${s.domain}/`];
    const hit = pages.map((url) => ({ url, is: known(url) })).find((p) => p.is);
    if (!hit?.is) return { kind: "ask" as const, row: { key: s.domain, name: domain, answers: s.answers, pages: s.pages } };
    const [kind, title] = hit.is;
    return { kind, row: { key: s.domain, name: title ?? domain, answers: s.answers, pages: s.pages.length > 0 ? [hit.url] : [] } };
  });
  return {
    groups: GROUPS.map((g) => ({ ...g, rows: rows.filter((r) => r.kind === g.kind).map((r) => r.row) })).filter((g) => g.rows.length > 0),
    closed: rows.filter((r) => r.kind === "closed").map((r) => r.row.name),
  };
}

/** Адрес страницы без домена, буквами: по нему видно, подборка это или статья. */
export function pageName(url: string): string {
  const at = new URL(url);
  let path = `${at.pathname.replace(/\/$/, "")}${at.search}`.replace(/^\//, "");
  try { path = decodeURI(path); } catch { /* битая кодировка: как есть */ }
  return path || "главная страница";
}

const list = (names: string[]) => (names.length > 1 ? `${names.slice(0, -1).join(", ")} и ${names[names.length - 1]}` : names.join(""));

/** Кто и когда отвечал: «Алиса AI и Perplexity, 30.12.2026»; разные дни у каждой нейросети свои. */
export function askedText(asked: AiAsked[]): string {
  const days = [...new Set(asked.map((a) => a.measured_on))];
  return days.length === 1 ? `${list(asked.map(systemTitle))}, ${fmtDate(days[0])}` : list(asked.map((a) => `${systemTitle(a)} ${fmtDate(a.measured_on)}`));
}

export interface GapRow { question: string; competitors: string[]; systems: string[] }
/** Один вопрос одной строкой, хотя отвечали на него несколько нейросетей. */
export function gapRows(gaps: AiGap[]): GapRow[] {
  const rows = new Map<string, GapRow>();
  for (const g of gaps) {
    const row = rows.get(g.question) ?? { question: g.question, competitors: [], systems: [] };
    row.competitors = [...new Set([...row.competitors, ...g.competitors])];
    row.systems = [...new Set([...row.systems, systemTitle(g)])];
    rows.set(g.question, row);
  }
  return [...rows.values()];
}

/** Клиенту: как завести карточку. Сотрудник пересылает как есть. */
export const CARD_TEXT = `Когда у Алисы спрашивают, где заказать или кто делает, она часто берет ответ с карт. Проверьте, что карточка вашей компании есть и заполнена. Это бесплатно и занимает около 20 минут.

1. Откройте yandex.ru/sprav и войдите своим Яндекс ID. Найдите свою компанию или добавьте ее.
2. Впишите услуги и цены, хотя бы «от».
3. Добавьте 5-10 своих фотографий, часы работы, телефон и ссылку на сайт.
4. То же самое сделайте в 2ГИС: account.2gis.com.
5. Название, телефон и адрес везде пишите одинаково, как на сайте.

Платные значки и продвижение покупать не нужно. Если что-то непонятно, напишите нам.`;

/** Автору подборки от имени клиента. Название уже и есть сайт: второй раз его не пишем. */
export const letterText = (company: string | null, site: string): string => `Здравствуйте! Увидели вашу страницу о компаниях нашей сферы. ${company ? `Мы ${company}, сайт ${site}` : `Наш сайт ${site}`}. Если будете ее обновлять, посмотрите, пожалуйста, на нас: пришлем факты о работе и ответим на вопросы.

Платного размещения и похвалы не просим, напишите как есть.`;
