import type { ArticleCard, ArticleCardBlock, PublishedResultItem } from "../../api/types";

/** Карточка статьи для тестов: поле за полем как отвечает сервер (app/echo_api/article_card.py). */
const win = (status: string, from: string, to: string, extra: Record<string, unknown> = {}) =>
  ({ status, from, to, impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console", ...extra });

export const cardItem = (over: Partial<PublishedResultItem> = {}): PublishedResultItem => ({
  publication_id: "p1", article_id: "a1", url: "https://v.example/raschet/", published_on: "2026-11-20", age_days: 25, too_early: false,
  indexing: { source: "Яндекс Вебмастер", state: "in_search", checked_at: "2026-12-15T06:00:00Z" },
  windows: {
    before7: win("no_rows", "2026-11-13", "2026-11-19", { fetched_at: "2026-12-12T06:00:00Z" }),
    after7: win("ok", "2026-11-20", "2026-11-26", { impressions: 1200, clicks: 36, ctr: 3, position: 9.4, fetched_at: "2026-12-12T06:00:00Z" }),
    before28: win("no_rows", "2026-10-23", "2026-11-19"),
    after28: win("pending", "2026-11-20", "2026-12-17", { ready_on: "2026-12-21" }),
  } as never,
  yandex_windows: {
    after7: win("ok", "2026-11-20", "2026-11-26", { impressions: 96, clicks: 4, position: 8.1, source: "Яндекс Вебмастер" }),
    after28: win("pending", "2026-11-20", "2026-12-17", { ready_on: "2026-12-30", source: "Яндекс Вебмастер" }),
  } as never,
  ...over,
});

export const block = (source: string, values: Record<string, number | null>, extra: Partial<ArticleCardBlock> = {}): ArticleCardBlock => ({
  source, status: "ok", reason: null, from: "2026-11-17", to: "2026-12-14", fetched_at: "2026-12-15T06:00:00Z", stale: false,
  values, site: Object.fromEntries(Object.keys(values).map((k) => [k, 400])), share: Object.fromEntries(Object.keys(values).map((k) => [k, values[k] === null ? null : 10])), last_error: null, ...extra,
});

export const card = (over: Partial<ArticleCard> = {}): ArticleCard => ({
  article_id: "a1", title: "Расчет воздухообмена", status: "published", withdrawn: false,
  published: [{ channel: "site", title: "Сайт", url: "https://v.example/raschet/", published_at: "2026-11-20T09:00:00Z", status: "published" }],
  published_on: "2026-11-20", age_days: 25, url: "https://v.example/raschet/",
  results: { google: "ok", yandex: "ok", min_age_days: 14, reason: null, item: cardItem() },
  periods: {
    "28": { period: "28", from: "2026-11-17", to: "2026-12-14", reason: null, google: block("Google Search Console", { impressions: 640, clicks: 31 }), metrika: block("Яндекс Метрика", { visits: 22, leads: null }, { leads_reason: "not_chosen" }) },
    "90": { period: "90", from: "2026-09-16", to: "2026-12-14", reason: null, google: { status: "no_data", reason: "published_after_period" }, metrika: { status: "no_data", reason: "published_after_period" } },
    start: { period: "start", from: null, to: null, reason: "start_unknown", google: { status: "no_data", reason: "start_unknown" }, metrika: { status: "no_data", reason: "start_unknown" } },
  },
  history: [
    { at: "2026-11-20T09:00:00Z", kind: "published", by: "echo", text: "Вышла: Сайт" },
    { at: "2026-11-19T12:00:00Z", kind: "article_approved", by: "client", text: "Статья утверждена" },
    { at: "2026-11-18T09:00:00Z", kind: "article_imported", by: "echo", text: "Статья подготовлена и передана вам на согласование" },
  ],
  recommendation: { inputs: "age_only", rules_version: 1, status: "observe", status_text: "Наблюдение продолжается", reason: { code: "too_young", text: "статья младше 28 дней: рано судить" }, action: null, competing: null, limitations: [] },
  optimizations: { status: "none_recorded", items: [] },
  reading: { status: "not_collected" },
  ...over,
});
