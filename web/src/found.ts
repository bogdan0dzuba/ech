// «Что мы нашли» (Issue #496, #498): чистые функции, которые превращают пробу сайта в строки для клиента. Без экрана и без сети:
// все данные берутся из SiteProbe. Правило честности: «не удалось проверить» и «не проверялось» отдельно от «не нашли».
// Нет данных = «нет данных», не ноль.
import type { ProbeBlog, ProbeCounters, ProbeDomain, SiteProbe } from "./api/types";
import { ENGINE_LABEL } from "./guides";
import { isProviderId, providerHasSteps, PROVIDERS, SELECTEL_LEGACY_WARNING, UNKNOWN_PROVIDER_HINT, UNKNOWN_PROVIDER_TITLE, type ProviderId } from "./providers";
import { engineFromProbe, hostOf } from "./wizard";

export type FoundStatus = "found" | "not_found" | "unknown";
export type FoundRowId = "engine" | "domain" | "blog" | "metrika" | "ga4" | "verification";

export interface FoundRow {
  id: FoundRowId;
  title: string;
  status: FoundStatus;
  /** Метка статуса словами (цвет не единственный признак): «Найдено», «Не нашли», «Не удалось проверить», «Не проверялось». */
  label: string;
  text: string;
  /** Предупреждение к строке (например старые серверы Selectel). */
  warning?: string;
}

export const LABEL = {
  found: "Найдено",
  not_found: "Не нашли",
  unknown: "Не удалось проверить",
  not_checked: "Не проверялось",
  /** Адрес блога разрешается, но сайт по нему не открывали: не «найдено», но и не «нет». */
  exists: "Адрес существует",
} as const;

/**
 * Адреса платформ-конструкторов и хостингов сайтов: сайт на поддомене такой платформы (client.tilda.ws) своего домена не имеет,
 * а зона из пробы описывает платформу, а не клиента. Список не исчерпывающий: неизвестная платформа дойдет до обычной проверки зоны.
 */
export const PLATFORM_SUFFIXES: readonly string[] = [
  "tilda.ws",
  "wixsite.com",
  "github.io",
  "pages.dev",
  "vercel.app",
  "netlify.app",
  "webflow.io",
  "blogspot.com",
  "wordpress.com",
  "myshopify.com",
  "herokuapp.com",
  "onrender.com",
  "ucoz.ru",
  "ucoz.net",
  "ucoz.com",
  "narod.ru",
  "weebly.com",
  "squarespace.com",
  "carrd.co",
  "framer.website",
  "bitrix24.site",
  "myinsales.ru",
  "nethouse.ru",
];

const under = (host: string, zone: string) => host === zone || host.endsWith(`.${zone}`);

/** Адрес платформы, на которой открывается сайт, или null. Сравнение по границе точки: evilgithub.io не github.io. */
export function platformOf(host: string): string | null {
  const h = hostOf(host);
  return PLATFORM_SUFFIXES.find((p) => under(h, p)) ?? null;
}

/** Хост сайта и зона из пробы связаны: хост равен зоне, это www.зона или поддомен зоны. */
export function hostInZone(siteHost: string, zone: string | null): boolean {
  if (!zone) return false;
  const z = hostOf(zone);
  return z !== "" && under(hostOf(siteHost), z);
}

/** Что показать клиенту про инструкцию провайдера. */
export type ProviderAccess =
  /** Провайдер определен и относится к домену сайта клиента. legacy: старые серверы (только Selectel). */
  | { kind: "provider"; provider: ProviderId; legacy: boolean; zone: string }
  /** Сайт на адресе платформы: своего домена нет, инструкция провайдера не нужна. */
  | { kind: "platform"; platform: string }
  /** Не определили, у кого настроен домен (не ошибка). */
  | { kind: "unknown" }
  /** DNS не ответил или зона не найдена: не удалось проверить. */
  | { kind: "no_data"; reason: ProbeDomain["reason"] }
  /** Провайдер найден, но зона не относится к сайту: инструкцию под него не показываем. */
  | { kind: "mismatch" }
  /** Проба без поля domain (старая версия или проверки не было). */
  | { kind: "not_checked" };

export function providerAccess(probe: SiteProbe | null): ProviderAccess {
  if (!probe) return { kind: "not_checked" };
  const platform = platformOf(probe.url);
  if (platform) return { kind: "platform", platform };
  const d = probe.domain;
  if (!d) return { kind: "not_checked" };
  if (d.provider === "no_data") return { kind: "no_data", reason: d.reason };
  if (d.provider === "unknown") return { kind: "unknown" };
  if (!isProviderId(d.provider) || !hostInZone(hostOf(probe.url), d.zone)) return { kind: "mismatch" };
  return { kind: "provider", provider: d.provider, legacy: d.legacy && d.provider === "selectel", zone: hostOf(d.zone!) };
}

/** Причина «не удалось проверить» домен простыми словами. */
const DOMAIN_REASON: Record<NonNullable<ProbeDomain["reason"]>, string> = {
  dns_unavailable: "служба адресов не ответила вовремя",
  zone_not_found: "не нашли настройки вашего домена",
  zone_step_limit: "не смогли определить границу вашего домена",
  compound_zone: "у домена составная зона, автоматически мы ее не определяем",
  too_many_ns: "у домена слишком много серверов имен",
};

const notChecked = (id: FoundRowId, title: string): FoundRow => ({ id, title, status: "unknown", label: LABEL.not_checked, text: "" });

function domainRow(probe: SiteProbe): FoundRow {
  const title = "Домен";
  const platform = platformOf(probe.url);
  if (platform) {
    return { id: "domain", title, status: "not_found", label: LABEL.not_found, text: `Сайт открывается на адресе платформы (${platform}), своего домена нет. Инструкция провайдера домена не нужна.` };
  }
  const d = probe.domain;
  if (!d) return notChecked("domain", title);
  const acc = providerAccess(probe);
  switch (acc.kind) {
    case "no_data":
      return { id: "domain", title, status: "unknown", label: LABEL.unknown, text: `Не удалось проверить, у кого настроен ваш домен${acc.reason && DOMAIN_REASON[acc.reason] ? `: ${DOMAIN_REASON[acc.reason]}` : ""}. Это не значит, что настройки нет.` };
    case "unknown":
      return { id: "domain", title, status: "unknown", label: LABEL.unknown, text: `${UNKNOWN_PROVIDER_TITLE}. ${UNKNOWN_PROVIDER_HINT}` };
    case "mismatch":
      return { id: "domain", title, status: "unknown", label: LABEL.unknown, text: "Не удалось сопоставить найденные настройки домена с адресом вашего сайта, поэтому инструкцию провайдера не показываем." };
    case "provider": {
      const name = PROVIDERS[acc.provider].name;
      // Старые серверы Selectel отключены: где домен настроен сейчас, мы не знаем, это не «найдено».
      if (acc.legacy) {
        return { id: "domain", title, status: "unknown", label: LABEL.unknown, text: `В настройках домена ${acc.zone} указаны старые серверы ${name}. Где домен настроен сейчас, мы сказать не можем.`, warning: SELECTEL_LEGACY_WARNING };
      }
      const how = providerHasSteps(acc.provider) ? "там добавляется запись для блога" : "точные шаги для его панели мы не подтвердили";
      return { id: "domain", title, status: "found", label: LABEL.found, text: `Настройки домена ${acc.zone} ведутся у провайдера ${name}: ${how}.` };
    }
    default:
      return notChecked("domain", title);
  }
}

const BLOG_VIA: Record<NonNullable<ProbeBlog["via"]>, string> = {
  link: "по ссылке на главной странице",
  sitemap: "по адресам из карты сайта",
  wp_json: "по записям WordPress",
  subdomain: "по адресу на поддомене",
};

function blogRow(probe: SiteProbe): FoundRow {
  const title = "Блог";
  const b = probe.blog;
  if (!b) return notChecked("blog", title);
  // Блог на поддомене проверяется у хоста сайта (как считает сервер): у client.tilda.ws это blog.client.tilda.ws.
  const subdomain = `blog.${hostOf(probe.url)}`;
  switch (b.status) {
    case "found":
      return { id: "blog", title, status: "found", label: LABEL.found, text: `Блог на сайте есть${b.url ? `: ${b.url}` : ""}${b.via && BLOG_VIA[b.via] ? ` (нашли ${BLOG_VIA[b.via]})` : ""}.` };
    case "subdomain_found":
      return { id: "blog", title, status: "unknown", label: LABEL.exists, text: `Адрес ${subdomain} существует, сайт по нему не проверяли. Если там чужой блог, выберите для нашего блога другое имя.` };
    case "none":
      if (platformOf(probe.url)) return { id: "blog", title, status: "not_found", label: LABEL.not_found, text: `Блога на сайте и на адресе ${subdomain} не нашли. Блог на отдельном адресе возможен только со своим доменом.` };
      return { id: "blog", title, status: "not_found", label: LABEL.not_found, text: `Блога на сайте и на адресе ${subdomain} не нашли. Можем вести блог на отдельном адресе.` };
    default:
      return { id: "blog", title, status: "unknown", label: LABEL.unknown, text: "Не удалось проверить, есть ли у вас блог. Это не значит, что блога нет." };
  }
}

/** Общая часть строк про код главной страницы (счетчик Метрики и тег Google): статусы одни и те же. */
function codeRow(id: FoundRowId, title: string, what: string, c: ProbeCounters | undefined, probe: SiteProbe, idsText: (ids: string[]) => string): FoundRow {
  if (!c) return notChecked(id, title);
  if (probe.status !== "ok" || c.status === "no_data") {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `Не удалось проверить: ${probe.status !== "ok" ? (probe.reason ?? "сайт не ответил") : "код главной страницы не прочитали"}.` };
  }
  if (c.status === "found" && c.ids.length === 0) {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `Не удалось определить: ${what} как будто есть, но его номер прочитать не получилось.` };
  }
  if (c.status === "found" && c.inactive?.length === c.ids.length) {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `В коде есть номер ${c.ids.join(", ")}, но работающего скрипта с ним на странице не видно: установка не подтверждена.` };
  }
  if (c.status === "found") return { id, title, status: "found", label: LABEL.found, text: idsText(c.ids.filter((i) => !c.inactive?.includes(i))) };
  if (c.status === "not_determined" && c.unsure === "number") {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `Код на странице есть, но номер прочитать не получилось: он задан не в самом коде.` };
  }
  if (c.status === "not_determined") {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `Не удалось определить: ${what} может быть подключен через тег-менеджер или страница прочитана не полностью.` };
  }
  // Неизвестное значение статуса не превращаем в «не нашли»: честно «не удалось определить».
  if (c.status !== "not_in_html") {
    return { id, title, status: "unknown", label: LABEL.unknown, text: `Не удалось определить: ${what} по коду главной страницы сказать нельзя.` };
  }
  return { id, title, status: "not_found", label: LABEL.not_found, text: `В коде главной страницы ${what} не нашли. Если он подключен через тег-менеджер или подгружается скриптом, так мы его не увидим.` };
}

function verificationRow(probe: SiteProbe): FoundRow {
  const title = "Подтверждение сайта";
  const v = probe.verification;
  if (v === undefined) return notChecked("verification", title);
  if (v === null || probe.status !== "ok") return { id: "verification", title, status: "unknown", label: LABEL.unknown, text: "Не удалось проверить, есть ли на главной метки подтверждения сайта для Яндекса и Google." };
  const word = (x: boolean | null) => (x === true ? "метка есть" : x === false ? "метки нет" : "не удалось проверить");
  const text = `Яндекс: ${word(v.yandex)}. Google: ${word(v.google)}. Метка на сайте еще не значит, что сайт подтвержден в вашем аккаунте.`;
  if (v.google === true || v.yandex === true) return { id: "verification", title, status: "found", label: LABEL.found, text };
  if (v.google === false && v.yandex === false) return { id: "verification", title, status: "not_found", label: LABEL.not_found, text };
  return { id: "verification", title, status: "unknown", label: LABEL.unknown, text };
}

function engineRow(probe: SiteProbe): FoundRow {
  const title = "На чем сделан сайт";
  if (probe.status !== "ok") return { id: "engine", title, status: "unknown", label: LABEL.unknown, text: `Не удалось проверить: ${probe.reason ?? "сайт не ответил"}.` };
  const e = engineFromProbe(probe);
  if (e) return { id: "engine", title, status: "found", label: LABEL.found, text: ENGINE_LABEL[e] };
  return { id: "engine", title, status: "unknown", label: LABEL.unknown, text: "По коду сайта определить не удалось: выберите сами." };
}

/** Строки карточки «Что мы нашли» в порядке показа. */
export function foundRows(probe: SiteProbe): FoundRow[] {
  return [
    engineRow(probe),
    domainRow(probe),
    blogRow(probe),
    codeRow("metrika", "Счетчик Яндекс Метрики", "счетчик", probe.counters, probe, (ids) => `Нашли счетчик № ${ids.join(", ")}.`),
    codeRow("ga4", "Тег Google", "тег Google", probe.ga4, probe, (ids) => `Нашли тег ${ids.join(", ")}.`),
    verificationRow(probe),
  ];
}
