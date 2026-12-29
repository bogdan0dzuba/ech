// Логика мастера подключения (Issue #110): что показать клиенту по результату пробы сайта и списку на его аккаунте.
// Чистые функции без экрана, чтобы каждый случай проверялся тестом. Правило честности: нет данных = «нет данных»,
// а не «счетчика нет».
import type { DiscoverResponse, Engine, MetrikaCounter, SiteProbe, SourceResult, WebmasterHost } from "./api/types";
import { GUIDE } from "./guides";

/** Имя сайта для сравнения: без схемы, www и пути; кириллический домен приводится к punycode (окна.рф = xn--80atjc.xn--p1ai). */
export const hostOf = (u: string) => {
  const host = u.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[/?#].*$/, "").toLowerCase();
  try {
    return host ? new URL(`https://${host}`).hostname : host;
  } catch {
    return host;
  }
};

/** Движок, который проба определила уверенно. unknown и «нет данных»: null, тогда вопрос про движок остается. */
export function engineFromProbe(p: SiteProbe | null): Engine | null {
  if (!p || p.status !== "ok") return null;
  return p.engine === "wordpress" || p.engine === "tilda" || p.engine === "bitrix" || p.engine === "static" ? p.engine : null;
}

/** Проба относится к этому сайту (по домену), а не к ранее введенному другому адресу. */
export function probeIsFor(p: SiteProbe | null, url: string): p is SiteProbe {
  return Boolean(p) && hostOf(p!.url) === hostOf(url);
}

export type MetrikaVerdict =
  /** Счетчик найден на сайте и есть на Яндекс-аккаунте клиента. */
  | { kind: "match"; counterId: string }
  /** Найден на сайте, но на аккаунте клиента его нет: скорее всего заведен на другом аккаунте. */
  | { kind: "foreign"; counterId: string }
  /** Найден на сайте, а список счетчиков аккаунта получить не удалось: сверить нельзя. */
  | { kind: "found_unchecked"; counterId: string }
  /** В коде главной не найден. accountCounterId: счетчик под этот сайт, который выбран или единственный (возможно, код не
   * установлен). choose: подходят несколько, ни один не выбран. busy: подходящий занят другим проектом. */
  | { kind: "not_found"; accountCounterId: string | null; choose?: true; busy?: true }
  /** Проверить не удалось (сайт недоступен, закрыт от ботов, тег-менеджер, проверку не запускали): нет данных.
   * installed: вставка Метрики на сайте есть, но включена ли она или чья она, не видно: создавать счетчик не советуем.
   * maybe: счетчик может стоять там, где его не видно: сначала просим проверить. */
  | { kind: "no_data"; reason: string; installed?: true; maybe?: true };

export function metrikaVerdict(probe: SiteProbe | null, account: SourceResult<MetrikaCounter> | null, siteHost: string, picked: string | null = null): MetrikaVerdict {
  if (!probe) return { kind: "no_data", reason: "Сайт еще не проверяли." };
  if (probe.status !== "ok") return { kind: "no_data", reason: probe.reason ?? "Сайт не удалось проверить." };
  const c = probe.counters;
  if (c.status === "no_data") return { kind: "no_data", reason: "Счетчик по коду страницы определить не удалось." };
  if (c.status === "not_determined" && c.unsure === "number") return { kind: "no_data", installed: true, reason: "На сайте уже есть код Метрики, но номер счетчика прочитать не получилось. Второй счетчик не ставьте, пока не проверите эту вставку." };
  if (c.status === "not_determined") return { kind: "no_data", maybe: true, reason: "Счетчик может стоять через тег-менеджер или страница прочитана не полностью: по коду его не видно." };
  if (c.status === "found" && c.ids.length > 0) {
    const ids = c.ids.filter((id) => !c.inactive?.includes(id));
    if (!ids.length) return { kind: "no_data", installed: true, reason: `В коде есть номер счетчика ${c.ids.join(", ")}, но работающего скрипта с ним на странице не видно: установка не подтверждена. Второй счетчик не ставьте, пока не проверите эту вставку.` };
    if (!account || account.status === "error") return { kind: "found_unchecked", counterId: ids[0] };
    const mine = new Set(account.items.map((i) => i.id));
    const hit = ids.find((id) => mine.has(id));
    return hit ? { kind: "match", counterId: hit } : { kind: "foreign", counterId: ids[0] };
  }
  // Списка счетчиков аккаунта нет (сбой Яндекса или Яндекс не подключен): «счетчика нет, создайте» утверждать нельзя.
  if (!account || account.status === "error") {
    return { kind: "no_data", reason: "В коде главной страницы счетчик не найден, а список счетчиков на подключенном Яндексе получить не удалось." };
  }
  // Подходит ли счетчик, решает сервер (он знает и зеркала). Занятый другим проектом выбрать нельзя, поэтому и код его не предлагаем.
  const fits = (i: MetrikaCounter) => (i.fits !== undefined ? i.fits : i.suggested || (siteHost !== "" && hostOf(i.site) === siteHost));
  const items = account.status === "ok" ? account.items : [];
  const near = items.filter((i) => fits(i) || i.by_data === true);
  // О посещениях части счетчиков Метрика не ответила: нужный может быть среди них, «создайте новый» было бы неправдой.
  if (!near.length && items.some((i) => i.by_data === null)) return { kind: "no_data", maybe: true, reason: "В коде главной страницы счетчик не найден. Не удалось проверить, есть ли посещения вашего сайта в счетчиках на подключенном Яндексе." };
  const free = near.filter((i) => !i.in_other_project);
  const mine = free.find((i) => i.id === picked) ?? (free.length === 1 ? free[0] : undefined);
  if (mine) return { kind: "not_found", accountCounterId: mine.id };
  return { kind: "not_found", accountCounterId: null, ...(free.length ? { choose: true } : near.length ? { busy: true } : {}) };
}

/** Какая инструкция нужна на шаге Метрики. null: инструкция не нужна или причина неизвестна. */
export function metrikaGuide(v: MetrikaVerdict): { id: string; counter: string | null } | null {
  switch (v.kind) {
    case "foreign":
      return { id: GUIDE.foreignAccount, counter: v.counterId };
    case "not_found":
      if (v.choose || v.busy) return null;
      return v.accountCounterId ? { id: GUIDE.metrikaInstall, counter: v.accountCounterId } : { id: GUIDE.metrikaCreate, counter: null };
    default:
      return null;
  }
}

export type WebmasterVerdict =
  | { kind: "verified"; hostId: string }
  | { kind: "unverified"; hostId: string }
  /** Сайта клиента в Вебмастере на этом аккаунте нет. */
  | { kind: "absent" }
  | { kind: "no_data" };

export function webmasterVerdict(account: SourceResult<WebmasterHost> | null, siteHost: string): WebmasterVerdict {
  if (!account || account.status === "error" || siteHost === "") return { kind: "no_data" };
  const mine = account.items.filter((h) => h.suggested || hostOf(h.url) === siteHost);
  const ok = mine.find((h) => h.verified);
  if (ok) return { kind: "verified", hostId: ok.id };
  if (mine[0]) return { kind: "unverified", hostId: mine[0].id };
  return { kind: "absent" };
}

/** Инструкция Вебмастера нужна, если сайт не добавлен или права не подтверждены. */
export const webmasterGuide = (v: WebmasterVerdict) => (v.kind === "unverified" || v.kind === "absent" ? GUIDE.webmasterVerify : null);

export const metrikaOf = (d: DiscoverResponse | null) => d?.metrika ?? null;
export const webmasterOf = (d: DiscoverResponse | null) => d?.webmaster ?? null;
