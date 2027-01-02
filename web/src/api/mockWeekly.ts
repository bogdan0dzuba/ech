// Демо отчетов по неделям (Issue #723). Числа выдуманы для показа экрана; форма и правила как у сервера (weekly_report.py).
import type { MockAnalyticsState } from "./mockAnalytics";
import { normalizeWeeklyReport, normalizeWeeklyReports } from "./client";
import type { WeeklyReport, WeeklyReports } from "./types";

const SITE = "https://ventprom.example";
const PROJECT = "demo";
export const DEMO_WEEK = "2027-02-08";

/** Сбой источника: Яндекс не отдал числа за часть дней. Отчеты прежних недель у такого сайта уже есть. */
const broken = (st: MockAnalyticsState) => st.scenario === "failing" || st.scenario === "expired";
const hasNumbers = (st: MockAnalyticsState) => broken(st) || (Boolean(st.site) && st.scenario !== "fresh" && st.scenario !== "empty");

export function demoWeeklyReports(st: MockAnalyticsState): WeeklyReports {
  const weeks = hasNumbers(st)
    ? [
        { week_start: DEMO_WEEK, status: broken(st) ? "no_data" : "ok", late: false, built_at: "2027-02-17T07:10:00+00:00", signals_new: broken(st) ? 1 : 3 },
        { week_start: "2027-02-01", status: "ok", late: true, built_at: "2027-02-13T07:10:00+00:00", signals_new: 0 },
        { week_start: "2027-01-25", status: "skipped", late: false, built_at: "2027-03-01T07:10:00+00:00", signals_new: null },
      ]
    : [];
  const pending = !hasNumbers(st) && st.site ? { week_start: DEMO_WEEK, state: "waiting", reason: "no_data_yet" } : null;
  return normalizeWeeklyReports({ project_id: PROJECT, weeks, pending });
}

const change = (now: number | null, before: number | null, base = 20) => ({
  now, before,
  delta: now === null || before === null ? null : Math.round((now - before) * 100) / 100,
  pct: now === null || before === null || before < base ? null : Math.round(((now - before) / before) * 1000) / 10,
  reason: now === null ? "no_data_week" : before === null ? "no_data_previous" : before < base ? "small_base" : null,
});

type Row = [key: string, now: number | null, before: number | null, base?: number];
const source = (key: string, title: string, origin: string, rows: Row[], status = "ok", reason: string | null = null) => ({
  key, title, origin, status, reason,
  week: { values: Object.fromEntries(rows.map(([k, now]) => [k, now])) },
  changes: Object.fromEntries(rows.map(([k, now, before, base]) => [k, k === "avg_position" || k === "ctr" ? { ...change(now, before, 0), pct: null, reason: null } : change(now, before, base)])),
});
const closed = (key: string, title: string, origin: string, reason: string, status = "no_data") => ({ key, title, origin, status, reason, week: null, changes: null });

const line = (key: string, label: string, visits: number, leads: number, pv: number, pl: number) =>
  ({ key, label, visits, leads, change: { visits: change(visits, pv), leads: change(leads, pl, 5) } });

/** team: режим «поддержка» (находки команды видны); hideGoogle: чужой кабинет, чисел Google нет (решение 110). */
export function demoWeeklyReport(st: MockAnalyticsState, week: string, { team = false, hideGoogle = false } = {}): WeeklyReport | null {
  const ref = demoWeeklyReports(st).weeks.find((w) => w.week_start === week);
  if (!ref) return null;
  const from = (shift: number) => new Date(Date.parse(week) + shift * 86400_000).toISOString().slice(0, 10);
  const range = { from: week, to: from(6) };
  const head = { week_start: week, week_end: range.to, status: ref.status, late: ref.late, built_at: ref.built_at, project_id: PROJECT };
  if (ref.status === "skipped") {
    return normalizeWeeklyReport({ ...head, parts: { header: { status: "skipped", body: { reason: "missed", sources: [] } } }, signals: { status: "not_available" } });
  }
  const bad = broken(st);
  const google = Boolean(st.google) && st.google?.status === "connected";
  const hidden = { status: "no_data", reason: "support_hidden", body: null };
  const part = (body: Record<string, unknown>, status = "ok") => ({ status, body });
  const gpart = (body: Record<string, unknown>, status = "ok") => (hideGoogle ? hidden : part(body, status));
  const yandex = bad
    ? [
        closed("search", "Поиск Яндекса", "Яндекс Вебмастер", "yandex_unavailable", "error"),
        source("goals", "Цели и визиты", "Яндекс Метрика", [["visits_no_robots", null, 318], ["visits", null, 362], ["leads", null, 6]], "no_data", "days_missing"),
      ]
    : [
        source("search", "Поиск Яндекса", "Яндекс Вебмастер", [["impressions", 1310, 1180, 100], ["clicks", 104, 91], ["avg_position", 13.8, 14.6]]),
        source("goals", "Цели и визиты", "Яндекс Метрика", [["visits_no_robots", 334, 318], ["visits", 381, 362], ["leads", 7, 4, 5]]),
      ];
  const items = [
    { rule: "near_top", system: "yandex", audience: "client", subject_kind: "article", subject: "p1", is_new: true, numbers: { impressions: 86, clicks: 2, position: 11.4, window_days: 28 }, label: { title: "Как выбрать вентиляцию для производственного цеха", url: `${SITE}/blog/ventilyaciya-ceha/` } },
    { rule: "low_ctr", system: "yandex", audience: "client", subject_kind: "query", subject: "q1", is_new: true, numbers: { impressions: 140, clicks: 1, position: 6.2, ctr: 0.71, window: { from: "2027-02-08", to: "2027-02-14" } }, query: { text: "обслуживание приточной установки", queries: 2 } },
    { rule: "no_impressions", system: "yandex", audience: "client", subject_kind: "article", subject: "p2", is_new: true, numbers: { age_days: 33, window_days: 28 }, label: { title: "Сколько стоит обслуживание приточной установки", url: `${SITE}/blog/obsluzhivanie/` } },
    { rule: "site_problems", system: "yandex", audience: "team", subject_kind: "site", subject: "critical", is_new: false, numbers: { severity: "critical", count: 2, previous_count: 1 } },
  ];
  return normalizeWeeklyReport({
    ...head,
    parts: {
      header: part({
        site: SITE, first: false, code: bad ? 1 : 0, failed_parts: [],
        sources: [
          { key: "search", title: "Поиск Яндекса", status: bad ? "error" : "ok", last_day: bad ? from(1) : range.to, days_missing: bad ? 5 : 0, days_empty: 0 },
          { key: "goals", title: "Цели и визиты", status: bad ? "stale" : "ok", last_day: bad ? from(2) : range.to, days_missing: bad ? 4 : 0, days_empty: 0 },
        ],
      }),
      header_google: gpart({ sources: google ? [{ key: "google_search", title: "Поиск Google", status: "ok", last_day: range.to, days_missing: 0, days_empty: 0 }] : [] }),
      summary_yandex: part({ week: range, previous_week: { from: from(-7), to: from(-1) }, sources: yandex }, bad ? "no_data" : "ok"),
      summary_google: gpart({
        sources: google
          ? [source("google_search", "Поиск Google", "Google Search Console", [["impressions", 780, 702, 100], ["clicks", 37, 39], ["ctr", 4.74, 5.56], ["avg_position", 21.1, 21.7]])]
          : [closed("google_search", "Поиск Google", "Google Search Console", "google_not_connected")],
      }, google ? "ok" : "no_data"),
      traffic: bad
        ? part({ status: "no_data", reason: "incomplete_week", lines: [], ai: [], total: null }, "no_data")
        : part({
            status: "ok", reason: null, leads: "ok", data_from: null, previous_reason: null,
            lines: [line("search_yandex", "Поиск Яндекса", 112, 3, 98, 2), line("search_google", "Поиск Google", 61, 1, 66, 1), line("ai", "Нейросети (переход по ссылке из ответа)", 4, 1, 1, 0), line("direct", "Прямые заходы", 157, 2, 153, 1)],
            ai: [line("chatgpt", "ChatGPT", 3, 1, 1, 0)],
            total: line("total", "Все источники", 334, 7, 318, 4),
          }),
      articles: part({
        week: range, published_week: 2, published_total: 7, published_date_unknown: 0, young_articles: 5,
        package: { obligation: 8, published: 5 },
        contribution: bad
          ? { source: "Яндекс Метрика", status: "no_data", reason: "days_missing", values: null, site: null, share: null, previous: null }
          : { source: "Яндекс Метрика", status: "ok", reason: null, from: week, to: range.to, values: { visits: 23, leads: 1 }, site: { visits: 112, leads: 3 }, share: { visits: 20.5, leads: 33.3 }, previous: { visits: 17, leads: 0 }, changes: { visits: change(23, 17), leads: change(1, 0, 5) } },
        yandex: bad
          ? { status: "no_data", reason: "days_not_final" }
          // preliminary, from, to, days, days_total сервер начнет слать с #2089; у собранных раньше отчетов их нет
          : { status: "ok", impressions: 210, clicks: 14, articles: 7, not_covered: 0, preliminary: true, from: week, to: from(3), days: 4, days_total: 7 },
      }),
      article_review: part({ counts: { growing: 2, early: 5 }, items: [{ status: "growing", status_text: "растет" }, { status: "early", status_text: "рано судить" }] }),
      article_review_google: gpart({ contribution: google ? { source: "Google Search Console", status: "ok", reason: null, from: week, to: range.to, values: { impressions: 190, clicks: 6 }, site: { impressions: 780, clicks: 37 }, share: { impressions: 24.4, clicks: 16.2 } } : null }, google ? "ok" : "no_data"),
      indexing: part({ point: { day: range.to, values: { articles_published: 7, articles_in_search: 5, articles_not_in_search_14d: 1, pages_in_search: 41 } }, previous_point: { day: from(-1), values: { articles_published: 5, articles_in_search: 4, articles_not_in_search_14d: 0, pages_in_search: 39 } } }),
      ai: part({
        citation: { status: "ok", reason: null, last_measured_on: from(1), runs: [
          { system: "alice", kind: "search", measured_on: from(1), status: "done", conclusion: true, mention_share: 0.27, link_share: 0.13, note: null },
          { system: "chatgpt", kind: "search", measured_on: from(1), status: "done", conclusion: true, mention_share: 0, link_share: 0, note: null },
        ] },
        robots: { status: "ok", classes: {}, total: 18 },
      }),
      start_yandex: part({
        sources: bad ? [] : [{ source: "goals", title: "Цели и визиты", origin: "Яндекс Метрика", status: "ok", reason: null, period: "start", metrics: [], current: { from: "2027-01-01", to: range.to, days: 45, values: { visits_no_robots: 1290, leads: 24 }, scale: "month" }, previous: { from: "2026-12-01", to: "2026-12-31", days: 31, values: { visits_no_robots: 870, leads: 11 } }, changes: {}, no_control: true }],
      }),
      start_google: gpart({ sources: [] }, "no_data"),
      notes: part({
        notes: [
          { code: "recalculated", text: "Числа прошлой недели пересчитаны и могут отличаться от прошлого отчета: Яндекс и Метрика уточняют прошлые дни." },
          ...(bad ? [{ code: "incomplete", text: "У части источников не хватает дней недели: число такого источника не показано (нет данных)." }] : []),
        ],
        updates: { status: "ok", events: [] },
      }),
      notes_google: gpart({ notes: google ? [{ code: "pacific", text: "Google считает дни Search Console по тихоокеанскому времени: расхождение с московскими сутками до суток." }] : [] }),
    },
    signals: {
      status: bad ? "partial" : "ok",
      rules: bad
        ? [{ rule: "site_drop", system: "yandex", status: "not_counted", reason: "days_incomplete", reason_text: "у недели или прошлой недели не хватает дней: числа нет" }, { rule: "source_stale", system: "yandex", status: "counted" }]
        : [{ rule: "near_top", system: "yandex", status: "counted" }, { rule: "low_ctr", system: "yandex", status: "counted" }, { rule: "no_impressions", system: "yandex", status: "counted" }],
      items: (bad ? [{ rule: "source_stale", system: "yandex", audience: "team", subject_kind: "source", subject: "search", is_new: true, numbers: { status: "error", reason: "yandex_unavailable", days_without_data: 5 } }] : items).filter((i) => team || i.audience === "client"),
    },
  });
}
