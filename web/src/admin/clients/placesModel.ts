// «Где появиться» (Issue #2063): что делать с сайтами, на которые ссылаются ответы нейросетей. Без React и сети.
// Чужой сайт программа не читает: по адресу видно только, карта это, площадка для статей или обычная страница.
import type { AiAsked, AiGap, AiSite, ServicePage, ServicePages } from "../../api/aiInsights";
import { decodeHost } from "../../domain";
import { systemTitle } from "../../screens/aiVisibilityModel";
import { fmtDate } from "../../ui/kit";

export type PlaceKind = "card" | "ask" | "publish" | "reviews" | "rival" | "closed";

/** Место, вид, название, если адрес его не объясняет. Разделы порталов сервер отдает отдельно: `PLACES` в ai_insights.py. */
const KNOWN: [string, PlaceKind, string?][] = [
  ["yandex.ru/maps", "card", "Яндекс Карты"], ["uslugi.yandex.ru", "card", "Яндекс Услуги"], ["google.com/maps", "card", "Google Карты"], ["2gis.ru", "card", "2ГИС"],
  ["zoon.ru", "card"], ["yell.ru", "card"], ["orgpage.ru", "card"], ["spravker.ru", "card"], ["flamp.ru", "card"],
  ["avito.ru", "card", "Авито"], ["profi.ru", "card"], ["youdo.com", "card"],
  ["market.yandex.ru", "card", "Яндекс Маркет"], ["ozon.ru", "card", "Ozon"], ["wildberries.ru", "card", "Wildberries"],
  ["dzen.ru", "publish", "Дзен"], ["vk.com", "publish", "ВКонтакте"], ["vkvideo.ru", "publish", "VK Видео"], ["ok.ru", "publish", "Одноклассники"],
  ["rutube.ru", "publish", "RUTUBE"], ["youtube.com", "publish", "YouTube"], ["tenchat.ru", "publish", "TenChat"], ["t.me", "publish", "Telegram"],
  ["otzovik.com", "reviews"], ["irecommend.ru", "reviews"], ["otzyvru.com", "reviews"],
  ["yandex.ru", "closed", "прочие страницы Яндекса"], ["google.com", "closed", "прочие страницы Google"],
  ["wikipedia.org", "closed"], ["ruwiki.ru", "closed"], ["gov.ru", "closed"], ["gosuslugi.ru", "closed"], ["consultant.ru", "closed"], ["garant.ru", "closed"], ["cntd.ru", "closed"],
  ["rusprofile.ru", "closed"], ["list-org.com", "closed"], ["checko.ru", "closed"],
];
const known = (domain: string) => KNOWN.find(([where]) => domain === where || domain.endsWith(`.${where}`));

const GROUPS: { kind: Exclude<PlaceKind, "closed">; title: string; what: string }[] = [
  { kind: "card", title: "Завести или дополнить карточку", what: "Карты, справочники, площадки услуг и товаров. В карточке нужны услуги или товары с ценами, фото, телефон и ссылка на сайт. На картах это бесплатно, у остальных сначала узнайте цену." },
  { kind: "ask", title: "Попросить добавить клиента", what: "Откройте страницу. Если это подборка или обзор, напишите автору: платить не нужно, письмо отправляйте с согласия клиента. Если это сайт похожей компании, сделайте у клиента свою страницу об этой услуге, с ценой и городом. Остальное пропустите." },
  { kind: "rival", title: "Сделать у клиента страницу не хуже", what: "На эти страницы конкурентов нейросеть ссылается. Посмотрите, что на них есть: цена, город, сроки, примеры работ." },
  { kind: "publish", title: "Публиковать самим", what: "Статья, пост или ролик от имени компании с ответом на вопрос покупателя." },
  { kind: "reviews", title: "Собирать отзывы настоящих клиентов", what: "Просите всех заказчиков одинаково, без подарков и скидок: отзывы за награду площадки снимают." },
];

export interface PlaceRow { key: string; name: string; answers: number; pages: string[] }
export interface PlaceGroup { kind: PlaceKind; title: string; what: string; rows: PlaceRow[] }

/** Сайты по делам: одно дело, под ним места. Сайт клиента сюда не входит, о нем говорит строка сверху; вписанная
 * в его домены соцсеть остается площадкой: на ней видно и чужое. */
export function placeGroups(sites: AiSite[]): { groups: PlaceGroup[]; closed: string[] } {
  const rows = sites.filter((s) => s.owner !== "own" || known(s.domain)).map((s): PlaceRow & { kind: PlaceKind } => {
    const [, kind, title] = known(s.domain) ?? [], domain = decodeHost(s.domain);
    const row = { key: s.domain, name: title ?? domain, answers: s.answers, pages: s.pages };
    // Площадка раньше конкурента: конкурента могли записать ссылкой на его страницу в картах или соцсети
    if (kind) return { ...row, kind };
    if (s.owner === "competitor") return { ...row, kind: "rival", name: s.competitor && s.competitor !== domain ? `${s.competitor}, ${domain}` : domain };
    return { ...row, kind: "ask" };
  });
  return {
    groups: GROUPS.map((g) => ({ ...g, rows: rows.filter((r) => r.kind === g.kind) })).filter((g) => g.rows.length > 0),
    closed: rows.filter((r) => r.kind === "closed").map((r) => r.name),
  };
}

/** Адрес страницы без домена, буквами: по нему видно, подборка это или статья. Поддомен и порт называем. */
export function pageName(url: string, domain: string): string {
  const at = new URL(url);
  let path = `${at.pathname.replace(/\/$/, "")}${at.search}`.replace(/^\//, "");
  try { path = decodeURI(path); } catch { /* битая кодировка: как есть */ }
  return `${at.host === domain ? "" : `${decodeHost(at.host)}: `}${path || "главная страница"}`;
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

/** Длинную строку не обрезаем: в обрывке потеряется сумма. */
const quote = (value: string) => (value.length > 120 ? "" : ` («${value}»)`);
export interface ServiceRow { name: string; url: string | null; /** Заголовок найденной страницы: по нему видно, что это на самом деле статья. */ title: string | null; what: string }
/** Услуги, с которыми есть что сделать, и названия тех, где страница и цена на месте. */
export function serviceRows({ services, prices_on }: ServicePages): { todo: ServiceRow[]; ready: ServiceRow[] } {
  const what = ({ page, price }: ServicePage) => [
    !page && "своей страницы не нашли",
    page?.noindex && "страница закрыта от поиска",
    price?.sure ? !price.own && `цена есть в другом месте сайта${quote(price.value)}, ${page ? "добавьте ее на эту страницу" : "ее можно взять для новой страницы"}`
      : prices_on && `цены ${page ? "на странице" : "на сайте"} не увидели${price ? `, есть похожая строка${quote(price.value)}` : ""}`,
  ].filter(Boolean).join("; ");
  const rows = services.map((s) => ({ name: s.name, url: s.page?.url ?? null, title: s.page?.title ?? null, what: what(s) }));
  return { todo: rows.filter((r) => r.what), ready: prices_on ? rows.filter((r) => !r.what) : [] };
}

/** Просим столько услуг за раз: длинный список клиент откладывает. */
const ASK_PRICES = 10;
/** Клиенту: назвать цену «от». Сами цену не придумываем. Просить не о чем: null. */
export function priceText({ services, prices_on }: ServicePages, site: string): string | null {
  const names = prices_on ? services.filter((s) => !s.price?.sure).slice(0, ASK_PRICES).map((s) => s.name) : [];
  return names.length === 0 ? null : `Нужны цены на услуги. Когда у Алисы или в поиске спрашивают «сколько стоит», помогает страница, где цена написана. На сайте ${site} мы не увидели цену ${names.length > 1 ? "этих услуг" : "этой услуги"}. Допишите, пожалуйста, нижнюю границу:

${names.map((n) => `${n}: от ... руб.`).join("\n")}

Точная сумма не нужна. Если назвать цену нельзя, напишите, от чего она зависит. Если услугу больше не оказываете, так и скажите.`;
}

/** Клиенту: как завести карточку. Сотрудник пересылает как есть. */
export const CARD_TEXT = `Когда у Алисы спрашивают, где заказать или кто делает, она может взять ответ с карт и назвать компанию. Проверьте, что карточка вашей компании есть и заполнена. Это бесплатно и занимает около 20 минут.

1. Откройте yandex.ru/sprav и войдите своим Яндекс ID. Найдите свою компанию или добавьте ее.
2. Впишите услуги и цены, хотя бы «от».
3. Добавьте 5-10 своих фотографий, часы работы, телефон и ссылку на сайт.
4. То же самое сделайте в 2ГИС: account.2gis.com.
5. Название, телефон и адрес везде пишите одинаково, как на сайте.

Платные значки и продвижение покупать не нужно. Если что-то непонятно, напишите нам.`;

/** Хостингу или разработчику сайта. Роботы перечислены те, что ищут страницу для ответа, а не для обучения. */
export const abroadText = (site: string): string => `Здравствуйте! Похоже, сайт ${site} не открывается с зарубежных адресов: сервис Google PageSpeed Insights не может загрузить главную страницу. Проверьте, пожалуйста:

1. Не ограничен ли на хостинге, в защите от атак или на самом сайте доступ из других стран.
2. Не блокируются ли роботы OAI-SearchBot, ChatGPT-User, PerplexityBot и Googlebot.

Если ограничение есть, как его снять или сделать исключение для этих роботов и для PageSpeed Insights?`;

/** Автору подборки от имени клиента. Название уже и есть сайт: второй раз его не пишем. */
export const letterText = (company: string | null, site: string): string => `Здравствуйте! Увидели вашу страницу о компаниях нашей сферы. ${company ? `Мы ${company}, сайт ${site}` : `Наш сайт ${site}`}. Если будете ее обновлять, посмотрите, пожалуйста, на нас: пришлем факты о работе и ответим на вопросы.

Платного размещения и похвалы не просим, напишите как есть.`;
