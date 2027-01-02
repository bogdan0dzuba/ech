// Демо-ответ GET /api/home/results для режима VITE_API_MODE=mock (решение 880). Только демо-режим и сквозные проверки:
// рабочий кабинет этих чисел не видит. Сценарии: connected (статьи вышли, числа есть), fresh и empty (ничего еще нет),
// failing (сбор не прочитан), expired (подключение Яндекса требует действия).
import type { HomeResults, MetricPeriod } from "./types";
import type { MockAnalyticsState } from "./mockAnalytics";

const DAY_MS = 86_400_000;
const iso = (d: Date) => d.toISOString().slice(0, 10);
function today(): Date {
  const now = new Date(Date.now() + 3 * 3_600_000);
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
}
const back = (n: number) => iso(new Date(today().getTime() - n * DAY_MS));
const monthOf = (n: number) => back(n).slice(0, 7);

const TITLES = [
  "Как выбрать вентиляцию для склада: таблица кратности воздухообмена",
  "Приточная установка для офиса: расчет мощности на 100 м²",
  "Шумоглушитель в вентиляции: когда нужен и как подобрать",
  "Обслуживание вентиляции: чек-лист на год",
  "Рекуператор для коттеджа: сравнение моделей по КПД",
  "Вентиляция кафе: требования СанПиН простыми словами",
];

function empty(period: MetricPeriod, reason: string, ya = reason, google = "not_connected"): HomeResults {
  const t = today();
  const span = period === "start" ? null : { from: iso(new Date(t.getTime() - (Number(period) - 1) * DAY_MS)), to: iso(t) };
  const none = { source: "", status: "no_data" as const, reason, from: null, to: null, fetched_at: null, stale: null, articles: null };
  return {
    period, from: span?.from ?? null, to: span?.to ?? null, reason: span ? null : "start_unknown", started_on: null, today: iso(t),
    work: {
      published: { period: span ? 0 : null, site: span ? 0 : null, total: 0 },
      in_search: {
        yandex: { status: "no_data", reason: ya, in_search: null, checked: null, total: 0, checked_at: null, source: "Яндекс Вебмастер" },
        google: { status: "no_data", reason: google, shown: null, checked: null, total: 0, source: "Google Search Console" },
      },
      improved: { status: "no_data", reason: "not_enabled", period: null, total: null },
    },
    results: {
      articles: {
        period, status: "no_data", reason: "no_articles",
        google_search: { ...none, source: "Google Search Console", reason: google, values: { impressions: null, clicks: null }, site: { impressions: null, clicks: null }, share: { impressions: null, clicks: null } },
        metrika: { ...none, source: "Яндекс Метрика", values: { visits: null, leads: null }, site: { visits: null, leads: null }, share: { visits: null, leads: null } },
        top: [],
      },
      yandex: { status: "no_data", reason: "not_collected", impressions: null, clicks: null, days: null, days_total: null, from: null, to: null, source: "Яндекс Вебмастер, мониторинг запросов" },
    },
    history: [],
    done: [],
    done_total: 0,
    planned: { month: null, package: false, queue: [], queue_total: 0, revising: 0, edits_waiting: 0 },
    google_hidden: false,
    outlook: "Статей на сайте пока нет. Сроки считаем с первой вышедшей статьи.",
  };
}

export function demoHomeResults(st: MockAnalyticsState, period: MetricPeriod): HomeResults {
  if (st.scenario === "fresh" || st.scenario === "empty" || !st.site) return empty(period, st.site ? "no_articles" : "site_missing");
  const google = st.google?.status === "connected" && !st.support;
  const days = period === "start" ? 75 : Number(period);
  const inPeriod = period === "28" ? 4 : 6;
  const failing = st.scenario === "failing";
  const expired = st.scenario === "expired" || st.connection !== "connected";
  const lastNum = back(3);
  const firstNum = back(3 + days - 1);
  const metrika = failing
    ? { source: "Яндекс Метрика", status: "error" as const, reason: "error", from: null, to: null, fetched_at: null, stale: null, articles: null, values: { visits: null, leads: null }, site: { visits: null, leads: null }, share: { visits: null, leads: null } }
    : {
        source: "Яндекс Метрика", status: "ok" as const, reason: null, from: firstNum, to: lastNum, fetched_at: `${back(1)}T04:10:00+00:00`, stale: false, articles: 6,
        values: { visits: period === "28" ? 64 : 151, leads: period === "28" ? 3 : 7 },
        site: { visits: period === "28" ? 812 : 2390, leads: period === "28" ? 21 : 58 },
        share: { visits: period === "28" ? 7.9 : 6.3, leads: period === "28" ? 14.3 : 12.1 },
      };
  const gsc = google
    ? {
        source: "Google Search Console", status: "ok" as const, reason: null, from: firstNum, to: lastNum, fetched_at: `${back(1)}T04:12:00+00:00`, stale: false, articles: 6,
        values: { impressions: period === "28" ? 2140 : 5480, clicks: period === "28" ? 37 : 96 },
        site: { impressions: period === "28" ? 26800 : 79100, clicks: period === "28" ? 402 : 1210 },
        share: { impressions: period === "28" ? 8 : 6.9, clicks: period === "28" ? 9.2 : 7.9 },
      }
    : { source: "Google Search Console", status: "no_data" as const, reason: st.support ? "support_hidden" : "not_connected", from: null, to: null, fetched_at: null, stale: null, articles: null, values: { impressions: null, clicks: null }, site: { impressions: null, clicks: null }, share: { impressions: null, clicks: null } };
  const done: HomeResults["done"] = [
    { kind: "published", day: back(2), title: TITLES[5], url: "https://ventprom.example/blog/ventilyaciya-kafe/", channels: ["site", "tg"] },
    { kind: "improved", day: back(6), title: TITLES[0], field: "title" },
    { kind: "published", day: back(9), title: TITLES[4], url: "https://ventprom.example/blog/rekuperator/", channels: ["site"] },
    { kind: "published", day: back(16), title: TITLES[3], url: "https://ventprom.example/blog/obsluzhivanie/", channels: ["site"] },
    { kind: "plan_approved", day: back(20), version: 2 },
    { kind: "published", day: back(23), title: TITLES[2], url: "https://ventprom.example/blog/shumoglushitel/", channels: ["site"] },
  ];
  return {
    period,
    from: back(days - 1), to: back(0), reason: null, started_on: back(75), today: back(0),
    work: {
      published: { period: inPeriod, site: inPeriod, total: 6 },
      in_search: {
        yandex: expired
          ? { status: "no_data", reason: "action_required", in_search: null, checked: null, total: 6, checked_at: null, source: "Яндекс Вебмастер" }
          : { status: "ok", reason: null, in_search: 4, checked: 6, total: 6, checked_at: `${back(1)}T05:00:00+00:00`, source: "Яндекс Вебмастер" },
        google: google
          ? { status: "ok", reason: null, shown: 3, checked: 4, total: 6, source: "Google Search Console" }
          : { status: "no_data", reason: st.support ? "support_hidden" : "not_connected", shown: null, checked: null, total: 6, source: "Google Search Console" },
      },
      improved: { status: "ok", reason: null, period: 1, total: 1 },
    },
    results: {
      articles: { period, status: failing && !google ? "no_data" : "ok", reason: null, google_search: gsc, metrika, top: failing ? [] : [
        { publication_id: "p4", title: TITLES[3], url: "https://ventprom.example/blog/obsluzhivanie/", published_on: back(16), impressions: google ? 910 : null, clicks: google ? 19 : null, visits: 28, leads: 2 },
        { publication_id: "p1", title: TITLES[0], url: "https://ventprom.example/blog/sklad/", published_on: back(60), impressions: google ? 640 : null, clicks: google ? 9 : null, visits: 21, leads: 1 },
        { publication_id: "p2", title: TITLES[1], url: "https://ventprom.example/blog/ofis/", published_on: back(45), impressions: google ? 420 : null, clicks: google ? 6 : null, visits: 9, leads: 0 },
      ] },
      yandex: { status: "no_data", reason: "not_collected", impressions: null, clicks: null, days: null, days_total: null, from: null, to: null, source: "Яндекс Вебмастер, мониторинг запросов" },
    },
    history: [
      { month: monthOf(75), published: 1, cumulative: 1, before: null },
      { month: monthOf(45), published: 2, cumulative: 3, before: null },
      { month: monthOf(0), published: 3, cumulative: 6, before: null },
    ].filter((m, i, all) => all.findIndex((x) => x.month === m.month) === i),
    done: period === "28" ? done.slice(0, 4) : done,
    done_total: period === "28" ? 4 : 6,
    planned: {
      month: { from: back(14), to: back(-16), due: 4, published: 2, remaining: 2 },
      package: true,
      queue: [
        { title: "Монтаж вентиляции в квартире: сроки и этапы", state: "scheduled", after: back(-3) },
        { title: "Кондиционер или приточная установка: что выбрать", state: "scheduled", after: null },
      ],
      queue_total: 2,
      revising: 1,
      edits_waiting: 0,
    },
    google_hidden: Boolean(st.support),
    outlook: "Статьи выходят 45 дней, статей на сайте: 12. Из поиска через статьи уже приходили люди: визитов за все время не меньше 46. Дальше обычно могут появляться обращения.",
  };
}
