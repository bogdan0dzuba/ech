// Демо отчетов по месяцам (Issue #1315). Числа выдуманы для показа экрана; правила как у сервера: «нет данных» это null.
import type { MockAnalyticsState } from "./mockAnalytics";
import { normalizeMonthlyReport, normalizeMonthlyReports, normalizeSearchSplit } from "./client";
import type { MonthlyReport, MonthlyReports, SearchSplit } from "./types";

const has = (st: MockAnalyticsState) => Boolean(st.site) && st.scenario !== "fresh" && st.scenario !== "empty";

export function demoMonthlyReports(st: MockAnalyticsState): MonthlyReports {
  const months = has(st)
    ? [
        { month: "2027-01", built_at: "2027-02-03T03:10:00+00:00", late: false },
        { month: "2026-12", built_at: "2027-01-14T03:10:00+00:00", late: true },
      ]
    : [];
  const next = has(st)
    ? { month: "2027-02", state: "later", from: "2027-03-03", to: "2027-03-10" }
    : { month: "2027-02", state: "no_data", from: "2027-03-03", to: "2027-03-10" };
  return normalizeMonthlyReports({ months, next });
}

const change = (now: number | null, before: number | null, reason: string | null = null, days: [number, number] = [31, 31]) => ({
  now, before,
  delta: now === null || before === null || reason === "small_base" ? null : Math.round((now - before) * 100) / 100,
  pct: now === null || !before || reason ? null : Math.round((now / days[0] / (before / days[1]) - 1) * 1000) / 10,
  reason,
});

const SITE = "https://ventprom.example";
const TOP = [
  { title: "Сколько стоит обслуживание приточной установки", url: `${SITE}/blog/obsluzhivanie/`, published_on: "2027-01-20", leads: 2, visits: 17, clicks: 6 },
  { title: "Как выбрать вентиляцию для производственного цеха", url: `${SITE}/blog/ventilyaciya-ceha/`, published_on: "2027-01-13", leads: 1, visits: 29, clicks: 13 },
];

/** Демо: переходы по названию компании отдельно (Issue #2055). */
export function demoSearchSplit(st: MockAnalyticsState): SearchSplit {
  const google = Boolean(st.google) && st.google?.status === "connected";
  const days = { from: "2027-01-19", to: "2027-02-15" };
  return normalizeSearchSplit({
    yandex: has(st) ? { status: "ok", reason: null, ...days, brand_clicks: 96, other_clicks: 268, total_clicks: 390 } : null,
    google: has(st) && google ? { status: "no_data", reason: "few_data", ...days } : null,
  });
}

export function demoMonthlyReport(st: MockAnalyticsState, month: string): MonthlyReport | null {
  if (!demoMonthlyReports(st).months.some((m) => m.month === month)) return null;
  const first = month === "2026-12";
  const google = Boolean(st.google) && st.google?.status === "connected";
  const before = (v: number) => (first ? null : v);
  const line = (key: string, label: string, visits: number, leads: number, pv: number, pl: number) => ({
    key, label, visits, leads,
    change: first ? null : { visits: change(visits, pv, pv < 20 ? "small_base" : null), leads: change(leads, pl, pl < 5 ? "small_base" : null) },
  });
  const src = (key: string, title: string, origin: string, rows: [string, number, number, string?][]) => ({
    key, title, origin, status: "ok", reason: null,
    current: { values: Object.fromEntries(rows.map(([k, v]) => [k, v])) },
    changes: Object.fromEntries(rows.map(([k, v, p, r]) => [k, first ? change(v, before(p), "no_data_previous") : { ...change(v, p, r ?? null), ...(k === "avg_position" || k === "ctr" ? { pct: null } : {}) }])),
  });
  const closed = (key: string, title: string, origin: string, reason: string) => ({ key, title, origin, status: "no_data", reason, current: null, changes: null });
  return normalizeMonthlyReport({
    month,
    built_at: first ? "2027-01-14T03:10:00+00:00" : "2027-02-03T03:10:00+00:00",
    late: first,
    parts: {
      header: {
        status: "ok",
        body: first
          ? { month: { from: "2026-12-01", to: "2026-12-31" }, previous_month: { from: "2026-11-01", to: "2026-11-30" }, built_on: "2027-01-14", site: SITE, outlook: "Статей на сайте пока нет. Сроки считаем с первой вышедшей статьи." }
          : { month: { from: "2027-01-01", to: "2027-01-31" }, previous_month: { from: "2026-12-01", to: "2026-12-31" }, built_on: "2027-02-03", site: SITE, outlook: "Статьи выходят 18 дней, статей на сайте: 2. Из поиска через статьи уже приходили люди: визитов за все время не меньше 46. Через статьи уже есть заявки." },
      },
      materials: {
        status: "ok",
        body: {
          items: first ? [] : [
            { channel: "site", title: "Как выбрать вентиляцию для производственного цеха", url: `${SITE}/blog/ventilyaciya-ceha/`, day: "2027-01-13" },
            { channel: "tg", title: "Как выбрать вентиляцию для производственного цеха", url: "https://t.me/example/12", day: "2027-01-13" },
            { channel: "site", title: "Сколько стоит обслуживание приточной установки", url: `${SITE}/blog/obsluzhivanie/`, day: "2027-01-20" },
            { channel: "dzen", title: "Сколько стоит обслуживание приточной установки", url: null, day: "2027-01-22" },
          ],
          site_total: first ? 0 : 2, date_unknown: 0,
          package: first ? null : { started_on: "2027-01-11", ends_on: "2027-04-10", articles: 24, published: 2 },
          research: first ? null : { materials: 12, topics: ["Приточная или вытяжная вентиляция: что нужно цеху", "Почему вентиляция шумит и кто это исправляет"] },
        },
      },
      articles: first
        ? { status: "no_data", body: { reason: "no_articles", from: null, to: null, values: null, site: null, share: null, top: [] } }
        : {
            status: "ok",
            body: {
              reason: null, from: "2027-01-13", to: "2027-01-31",
              values: { visits: 46, leads: 3 }, site: { visits: 402, leads: 9 }, share: { visits: 11.4, leads: 33.3 }, unnamed: { visits: 21, leads: 0 },
              top: TOP.map(({ clicks: _, ...a }) => a),
            },
          },
      articles_google: first || !google
        ? { status: "no_data", body: { reason: first ? "no_articles" : "not_connected", from: null, to: null, values: null, site: null, share: null, top: [] } }
        : {
            status: "ok",
            body: { reason: null, from: "2027-01-13", to: "2027-01-31", values: { impressions: 640, clicks: 19 }, site: { impressions: 2300, clicks: 91 }, share: { impressions: 27.8, clicks: 20.9 }, top: TOP },
          },
      ai_answers: {
        status: first ? "no_data" : "ok",
        body: {
          enabled: !first,
          systems: first ? [] : [
            { system: "alice", kind: "search", measured_on: "2027-01-18", named: 4, answered: 15, total: 15, note: null },
            { system: "chatgpt", kind: "search", measured_on: "2027-01-18", named: 0, answered: 14, total: 15, note: null },
            { system: "perplexity", kind: "search", measured_on: "2027-01-18", named: null, answered: 7, total: 15, note: "small_sample" },
          ],
        },
      },
      summary_yandex: {
        status: "ok",
        body: {
          sources: [
            src("search", "Показы и клики в Яндексе", "Яндекс Вебмастер", [["impressions", 5240, 4310], ["clicks", 412, 365], ["avg_position", 14.2, 16.9]]),
            src("goals", "Цели и визиты", "Яндекс Метрика", [["visits_no_robots", 1206, 1011], ["visits", 1392, 1170], ["leads", 26, 21]]),
          ],
        },
      },
      summary_google: {
        status: google ? "ok" : "no_data",
        body: {
          sources: google
            ? [
                src("google_search", "Показы и клики в Google", "Google Search Console", [["impressions", 3110, 2905], ["clicks", 148, 151], ["ctr", 4.76, 5.2], ["avg_position", 21.4, 21.9]]),
                src("google_genai", "Показы и клики в генеративном поиске Google", "Google Search Console, генеративный поиск", [["impressions", 84, 61, "small_base"], ["clicks", 2, 1, "small_base"], ["ctr", 2.38, 1.64]]),
                closed("google_traffic", "Визиты по данным Google Analytics 4", "Google Analytics 4", "ga4_not_selected"),
              ]
            : [
                closed("google_search", "Показы и клики в Google", "Google Search Console", "google_not_connected"),
                closed("google_genai", "Показы и клики в генеративном поиске Google", "Google Search Console, генеративный поиск", "google_not_connected"),
                closed("google_traffic", "Визиты по данным Google Analytics 4", "Google Analytics 4", "google_not_connected"),
              ],
        },
      },
      traffic: {
        status: "ok",
        body: {
          status: "ok", reason: null, data_from: null, leads: "ok", previous_reason: first ? "no_previous_month" : null,
          lines: [
            line("search_yandex", "Поиск Яндекса", 410, 9, 340, 7),
            line("search_google", "Поиск Google", 230, 5, 236, 5),
            line("search_other", "Другие поисковые системы", 12, 0, 9, 0),
            line("ai", "Нейросети (переход по ссылке из ответа)", 9, 1, 4, 0),
            line("ads", "Реклама", 180, 6, 120, 4),
            line("direct", "Прямые заходы", 260, 4, 221, 4),
            line("links", "Ссылки и соцсети", 75, 1, 58, 1),
            line("other", "Прочее (рассылки, внутренние переходы, не определено)", 30, 0, 23, 0),
          ],
          ai: [line("chatgpt", "ChatGPT", 6, 1, 3, 0), line("perplexity", "Perplexity", 3, 0, 1, 0)],
          total: line("total", "Все источники", 1206, 26, 1011, 21),
        },
      },
      notes: {
        status: "ok",
        body: {
          notes: [
            { code: "whole_site", text: "Показы, клики и визиты посчитаны по всему сайту, не только по материалам Echo AI. Сравнение с прошлым месяцем без контрольной группы: оно не доказывает, что причина изменения в нашей работе." },
            { code: "metrika", text: "Визиты и заявки посчитаны Яндекс Метрикой без роботов. Заявка относится к источнику того визита, в котором она оставлена." },
            ...(first ? [] : [{ code: "articles", text: "В части «Что сделали наши статьи» только страницы наших статей. Эти числа уже входят в числа всего сайта, складывать их не нужно." }]),
            ...(first ? [] : [{ code: "updates", text: "В этом месяце были обновления поиска (список ниже)." }]),
          ],
          updates: { status: "ok", events: first ? [] : [{ id: "demo-update", platform: "google", title: "Пример обновления поиска", event_date: "2027-01-15", end_date: "2027-01-22", importance: "major", status: "completed", link: "/obnovleniya/google/#demo-update" }] },
        },
      },
      notes_google: { status: "no_data", body: { notes: [] } },
    },
    search_split: first ? {} : {
      yandex: { status: "ok", reason: null, from: "2027-01-01", to: "2027-01-31", brand_clicks: 98, other_clicks: 290, total_clicks: 412, brand_growth_only: false, partial: false },
      google: google ? { status: "no_data", reason: "few_data", from: "2027-01-01", to: "2027-01-31" } : null,
    },
  });
}
