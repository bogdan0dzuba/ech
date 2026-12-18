import type { ArticleReading, ReadingShare, ReadingShares, ReadingWeek } from "../../api/types";

const share = (key: string, part: number, whole: number, basis: string): ReadingShare => ({
  key, percent: whole >= 30 ? Math.round((part * 1000) / whole) / 10 : null, label: null, basis, base: whole, reason: whole >= 30 ? null : "small_base",
});

export function sharesOf(v: number, sc: number, rd: number, sec: number): ReadingShares {
  return {
    scrolled_of_views: share("scrolled_of_views", sc, v, "от всех просмотров"),
    read_of_scrolled: share("read_of_scrolled", rd, sc, "из долиставших до конца"),
    read_of_views: share("read_of_views", rd, v, "от всех просмотров"),
    seconds_per_view: { key: "seconds_per_view", value: v >= 30 ? Math.round((sec * 10) / v) / 10 : null, base: v, reason: v >= 30 ? null : "small_base", label: null, basis: "сумма секунд" },
  };
}

export function week(start: string, over: Partial<ReadingWeek> = {}): ReadingWeek {
  const end = new Date(Date.parse(start) + 6 * 86_400_000).toISOString().slice(0, 10);
  return {
    week_start: start, week_end: end, state: "ok", first_week: false, markup: "echo_v2", tz: "Europe/Moscow", error: null,
    views: 100, full_scroll: 40, full_read: 20, seconds: 4500, users: 80, recirculated: 20, time_state: "ok", recirc_state: "ok",
    shares: sharesOf(100, 40, 20, 4500), recirculation: share("recirculated_of_users", 20, 80, "от посетителей этой статьи за неделю"), ...over,
  };
}

export function reading(over: Partial<ArticleReading> = {}): ArticleReading {
  const weeks = [week("2026-12-07", { first_week: true }), week("2026-12-14", { views: 200, full_scroll: 90, full_read: 50, seconds: 11000, shares: sharesOf(200, 90, 50, 11000), users: 150, recirculated: 30, recirculation: share("recirculated_of_users", 30, 150, "от посетителей этой статьи за неделю") })];
  return {
    publication_id: "p1", title: "Расчет вентиляции", url: "https://v.example/raschet/", published_on: "2026-12-08", source: "Яндекс Метрика, контентная аналитика",
    boundary_confirmed: false, status: "ok", reason: null, weeks, min_base: 30, goals: null,
    window: { series: { markup: "echo_v2", tz: "Europe/Moscow", from: "2026-12-07", to: "2026-12-20" }, weeks_total: 2, weeks_with_data: 2, weeks_without_rows: 0, complete: true, views: 300, full_scroll: 130, full_read: 70, seconds: 15500, shares: sharesOf(300, 130, 70, 15500), other_series: [] },
    ...over,
  };
}
