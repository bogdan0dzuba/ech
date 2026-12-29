// Заглушки API блоков Главной для тестов (B14.11): пустые, но честные ответы (нет сбора, тариф не назначен, плана нет).
// Тесты шагов запуска подмешивают их, чтобы блоки результатов не превращались в «Нет данных: не удалось загрузить».
import { vi } from "vitest";
import type { HomeResults, MetricDaySource, MetricPeriod, PublishConnection } from "../api/types";

export function homeStubs() {
  return {
    getPackage: vi.fn().mockResolvedValue({ package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans: [] }),
    // пауза выпуска (блок «Ваш пакет и ход работы», решение 947): по умолчанию не на паузе
    getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, turned_off: false, stopped: null }),
    getPublishing: vi.fn().mockResolvedValue({ site: null, paused: null, limits: { site_per_day: 3, channel_per_day: 3 }, channels: [] }),
    getMetricPeriods: vi.fn((source: MetricDaySource, period: MetricPeriod) =>
      Promise.resolve({ source, title: "", origin: "", period, status: "no_data", reason: "not_collected_yet", metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null }),
    ),
    getMetricHistory: vi.fn((source: string) =>
      Promise.resolve({ source, title: "", origin: "", status: "no_data", reason: "not_collected_yet", kind: "window", weeks: 13, from: null, to: null, metrics: [], points: [] }),
    ),
    listPublishedResults: vi.fn().mockResolvedValue({ google: "not_connected", min_age_days: 14, items: [] }),
    getStrategy: vi.fn().mockResolvedValue({ site: null, strategy: null, versions: [], topic_set: null, vetoes: [], stale: [], builds_left: 30 }),
    getAiResults: vi.fn().mockResolvedValue({ panel_version: null, next_planned: null, systems: [], questions: [] }),
    getHomeResults: vi.fn((period: MetricPeriod) => Promise.resolve(emptyHomeResults(period))),
    // оперативные числа (решение 937): по умолчанию источников нет, блок «Сейчас на сайте» пуст
    getFreshNumbers: vi.fn().mockResolvedValue({ today: "2026-12-18", generated_at: "2026-12-18T10:00:00Z", refreshing: false, sources: [] }),
    // этапы анализа (решение 958): по умолчанию нет данных
    getAnalysis: vi.fn().mockResolvedValue({ stages: [], candidates: [] }),
    siteConnections: vi.fn().mockResolvedValue([]),
    getInsights: vi.fn((period: MetricPeriod) =>
      Promise.resolve({ period, caption: "", status: "no_data", changes: [], not_compared: [], context: null, actions: [], google_hidden: false, nothing_to_do: false }),
    ),
  };
}

/** Сводка Главной без работ и чисел: ничего не вышло, сборов нет (решение 880). */
export function emptyHomeResults(period: MetricPeriod): HomeResults {
  const none = (source: string, keys: string[], reason: string) => ({
    source, status: "no_data" as const, reason, from: null, to: null, fetched_at: null, stale: null, articles: null,
    values: Object.fromEntries(keys.map((k) => [k, null])), site: Object.fromEntries(keys.map((k) => [k, null])), share: Object.fromEntries(keys.map((k) => [k, null])),
  });
  return {
    period, from: period === "start" ? null : "2026-11-18", to: period === "start" ? null : "2026-12-15", reason: period === "start" ? "start_unknown" : null, started_on: null, today: "2026-12-15",
    work: {
      published: { period: period === "start" ? null : 0, site: period === "start" ? null : 0, total: 0 },
      in_search: {
        yandex: { status: "no_data", reason: "no_articles", in_search: null, checked: null, total: 0, checked_at: null, source: "Яндекс Вебмастер" },
        google: { status: "no_data", reason: "no_articles", shown: null, checked: null, total: 0, source: "Google Search Console" },
      },
      improved: { status: "no_data", reason: "not_enabled", period: null, total: null },
    },
    results: {
      articles: { period, status: "no_data", reason: "no_articles", google_search: none("Google Search Console", ["impressions", "clicks"], "not_connected"), metrika: none("Яндекс Метрика", ["visits", "leads"], "not_collected_yet"), top: [] },
      yandex: { status: "no_data", reason: "not_collected", impressions: null, clicks: null, days: null, days_total: null, from: null, to: null, source: "Яндекс Вебмастер, мониторинг запросов" },
    },
    history: [], done: [], done_total: 0,
    planned: { month: null, package: false, queue: [], queue_total: 0, revising: 0, edits_waiting: 0 },
    google_hidden: false,
  };
}

/** Ответ GET /api/publish-connection для Главной (приемка PR 926, С1): итог места публикации решает он. */
export function pcStub(state: PublishConnection["state"], kind: PublishConnection["kind"], extra: Partial<PublishConnection> = {}): PublishConnection {
  return { state, kind, reason: null, fix: null, handoff: null, handoff_at: null, blog_place: null, blog_url: null, publisher: "on", merge: null, checkable: state !== "action_required", ...extra };
}
