import type { PageTaskKind, PageTaskStatus, PageWatch, PageWatchRow } from "./types";

export interface DemoPageWatch {
  enabled: boolean;
  hold_new: boolean;
  decided: { url: string; kind: PageTaskKind; status: PageTaskStatus }[];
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
const KINDS: PageTaskKind[] = ["fix", "title", "merge", "rework", "links"];

/** Демонстрация «Страниц в поиске» (решение 1344): доля ниже порога, по одной странице каждого вида работы. */
export function demoPageWatch(google: boolean, st: DemoPageWatch | undefined): PageWatch {
  const enabled = google && st?.enabled === true;
  const hold = st?.hold_new === true;
  const taken = st?.decided ?? [];
  return {
    enabled,
    not_ready: google ? null : "not_connected",
    run: { at: enabled ? `${day(0)}T03:00:00Z` : null, status: enabled ? "ok" : null, error: null },
    total: enabled ? 120 : null, checked: enabled ? 120 : null, indexed: enabled ? 54 : null, yandex_in_search: enabled ? 71 : null,
    buckets: enabled ? { indexed: 54, not_crawled: 41, crawled_not_indexed: 19, redirect: 6 } : {},
    gate: { hold_new: hold, min_share: 60, blocked: hold, reason: enabled ? "low" : "no_data" },
    numbers: enabled ? { from: day(30), to: day(3) } : null,
    visits: { search: 96, previous: 118, from: day(28), to: day(1) },
    groups: KINDS.map((kind) => {
      const rows = enabled ? ROWS[kind].filter((r) => !taken.some((d) => d.url === r.url && d.kind === kind)) : [];
      return { kind, count: rows.length, rows };
    }),
    decided: taken.map((d) => ({ ...d, target_url: ROWS[d.kind].find((r) => r.url === d.url)?.target_url ?? null, base_visits: 2, base_to: day(1), visits: 2 })),
    history: enabled ? [{ day: day(7), total: 120, checked: 120, indexed: 49, yandex_in_search: 78 }, { day: day(0), total: 120, checked: 120, indexed: 54, yandex_in_search: 71 }] : [],
  };
}
