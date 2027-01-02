import type { PageTaskKind, PageTaskStatus, PageWatch, PageWatchRow } from "./types";

export interface DemoPageWatch {
  enabled: boolean;
  hold_new: boolean;
  decided: { url: string; kind: PageTaskKind; status: PageTaskStatus }[];
  /** Идет проверка ссылок. */
  trial?: boolean;
}

const DAY_MS = 86400_000;
const day = (ago: number) => new Date(Date.now() - ago * DAY_MS).toISOString().slice(0, 10);
const url = (path: string) => `https://example.ru${path}`;
const row = (path: string, title: string, reason: string, over: Partial<PageWatchRow> = {}): PageWatchRow => ({
  url: url(path), title, reason, impressions: 0, clicks: 0, position: null, visits: 0, target_url: null, ...over,
});
const ROWS: Record<PageTaskKind, PageWatchRow[]> = {
  fix: [row("/staraya-akciya/", "Акция прошлого года", "redirect")],
  title: [row("/ceny/", "Цены на кухни", "low_ctr", { impressions: 840, clicks: 6, position: 6.4, visits: 9 })],
  merge: [row("/kak-vybrat-fasad-2/", "Как выбрать фасад кухни: виды", "both", { target_url: url("/kak-vybrat-fasad/") })],
  rework: [row("/kuhni-na-zakaz-sovety/", "Кухни на заказ: советы", "yandex_low_quality", { impressions: 14, visits: 2 })],
  links: [row("/uhod-za-stoleshnicej/", "Уход за столешницей", "not_crawled")],
};
const CONTROL = row("/podsvetka-kuhni/", "Подсветка рабочей зоны", "not_crawled", { trial: "control" });
const KINDS: PageTaskKind[] = ["fix", "title", "merge", "rework", "links"];

/** Демонстрация «Страниц в поиске» (решение 1344): доля ниже порога, по одной странице каждого вида работы. */
export function demoPageWatch(google: boolean, st: DemoPageWatch | undefined): PageWatch {
  const enabled = google && st?.enabled === true;
  const hold = st?.hold_new === true;
  const taken = st?.decided ?? [];
  return {
    enabled,
    starts_itself: st === undefined,
    problems: [
      ...(enabled ? [
        { engine: "google" as const, code: "not_crawled", title: "Google еще не прочитал страницу", text: "Google не знает адреса или нашел его и отложил. Помогают ссылки на страницу с других страниц сайта. Новая страница может ждать несколько недель.", pages: 41, since: `${day(7)}T03:00:00Z`, seen: `${day(0)}T03:00:00Z` },
        { engine: "google" as const, code: "redirect", title: "Адрес из карты сайта ведет на другую страницу", text: "В карте сайта должны стоять конечные адреса. Замените этот адрес на тот, куда он ведет.", pages: 6, since: `${day(2)}T03:00:00Z`, seen: `${day(0)}T03:00:00Z` },
      ] : []),
      { engine: "yandex", code: "SLOW_AVG_RESPONSE_TIME", title: "Сайт отвечает медленно", text: "Сервер долго отвечает роботу Яндекса. Попросите разработчика или хостинг проверить нагрузку на сервер и скорость ответа.", pages: null, since: `${day(3)}T03:00:00Z`, seen: `${day(0)}T03:00:00Z` },
    ],
    not_ready: google ? null : "not_connected",
    run: { at: enabled ? `${day(0)}T03:00:00Z` : null, status: enabled ? "ok" : null, error: null },
    total: enabled ? 120 : null, checked: enabled ? 120 : null, indexed: enabled ? 54 : null, yandex_in_search: enabled ? 71 : null,
    buckets: enabled ? { indexed: 54, not_crawled: 41, crawled_not_indexed: 19, redirect: 6 } : {},
    gate: { hold_new: hold, auto: null, by: hold ? ["owner"] : [], stuck: null, articles: [], place: null, min_share: 60, blocked: hold, reason: enabled ? "low" : "no_data" },
    numbers: enabled ? { from: day(30), to: day(3) } : null,
    visits: { search: 96, previous: 118, from: day(28), to: day(1) },
    groups: KINDS.map((kind) => {
      const rows = enabled ? ROWS[kind].filter((r) => !taken.some((d) => d.url === r.url && d.kind === kind)) : [];
      if (kind === "links" && enabled && st?.trial) rows.splice(0, rows.length, ...rows.map((r) => ({ ...r, trial: "link" as const })), CONTROL);
      return { kind, count: rows.length, rows };
    }),
    decided: taken.map((d) => ({ ...d, target_url: ROWS[d.kind].find((r) => r.url === d.url)?.target_url ?? null, base_visits: 2, base_to: day(1), visits: 2 })),
    cycle: enabled ? {
      from: day(16), to: day(3), before: { day: day(17), read: 68, indexed: 49, checked: 120, total: 120 }, after: { day: day(3), read: 73, indexed: 54, checked: 120, total: 120 },
      topics: { at: `${day(5)}T09:00:00Z`, raised: 2, lowered: 1 }, links: st?.trial ? "links_wait" : "links_start", pace: 0,
    } : null,
    trial: enabled ? {
      running: st?.trial ? { started_at: `${day(0)}T09:00:00Z`, apply_until: `${day(-14)}T09:00:00Z`, check_from: null, linked: 0, pages: 20, todo: [url("/uhod-za-stoleshnicej/"), url("/ruchki-dlya-kuhni/")] } : null,
      last: null, can_start: !st?.trial, apply_days: 14, watch_days: 14,
    } : null,
    history: enabled ? [{ day: day(7), total: 120, checked: 120, indexed: 49, yandex_in_search: 78 }, { day: day(0), total: 120, checked: 120, indexed: 54, yandex_in_search: 71 }] : [],
  };
}
