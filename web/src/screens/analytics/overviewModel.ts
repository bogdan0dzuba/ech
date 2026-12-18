import type { ArticlesContribution, ContributionBlock, MetricDaySource, MetricPeriod, MetricPeriods, PublishedItem } from "../../api/types";
import { deltaView, type DeltaView } from "../../change";
import type { DayMarker } from "../../ui/DayChart";
import { fmtValue, NO_DATA, periodNotes, windowValue, type MetricKind, type System } from "../analytics";
import { reasonByCode } from "../siteHealth";

/**
 * Модель Обзора «Аналитики» после редизайна (Issue 865): плитки, ряд графика выбранной плитки, метки публикаций.
 * Все блоки берут один период, одну систему и один охват страниц; что фильтр не поддерживает, сказано словами.
 */

/** Охват страниц: весь сайт, материалы Echo AI или остальные страницы (весь сайт минус статьи на той же основе). */
export type Scope = "site" | "echo" | "rest";
export const SCOPE_LABEL: Record<Scope, string> = { site: "Весь сайт", echo: "Материалы Echo AI", rest: "Остальные страницы" };

export type SiteSource = Extract<MetricDaySource, "search" | "goals" | "google_search" | "google_traffic">;

export interface TileDef {
  id: string;
  source: SiteSource;
  key: string;
  label: string;
  kind: MetricKind;
  lowerIsBetter?: boolean;
  system: Exclude<System, "all">;
  origin: string;
}

/** Плитки всего сайта. Яндекс и Google отдельно, в одно число не складываются (разные способы счета). */
export const SITE_TILES: TileDef[] = [
  { id: "search:impressions", source: "search", key: "impressions", label: "Показы в Яндексе", kind: "int", system: "yandex", origin: "Яндекс Вебмастер" },
  { id: "search:clicks", source: "search", key: "clicks", label: "Переходы из Яндекса", kind: "int", system: "yandex", origin: "Яндекс Вебмастер" },
  { id: "search:avg_position", source: "search", key: "avg_position", label: "Позиция в Яндексе", kind: "dec", lowerIsBetter: true, system: "yandex", origin: "Яндекс Вебмастер" },
  { id: "goals:visits_no_robots", source: "goals", key: "visits_no_robots", label: "Визиты людей", kind: "int", system: "yandex", origin: "Яндекс Метрика, все источники" },
  { id: "goals:leads", source: "goals", key: "leads", label: "Заявки", kind: "int", system: "yandex", origin: "Яндекс Метрика, цели-заявки" },
  { id: "google_search:impressions", source: "google_search", key: "impressions", label: "Показы в Google", kind: "int", system: "google", origin: "Google Search Console" },
  { id: "google_search:clicks", source: "google_search", key: "clicks", label: "Переходы из Google", kind: "int", system: "google", origin: "Google Search Console" },
  { id: "google_search:avg_position", source: "google_search", key: "avg_position", label: "Позиция в Google", kind: "dec", lowerIsBetter: true, system: "google", origin: "Google Search Console" },
  { id: "google_traffic:sessions", source: "google_traffic", key: "sessions", label: "Сеансы", kind: "int", system: "google", origin: "Google Analytics 4" },
];

export interface GoogleShown {
  gsc: boolean;
  ga4: boolean;
}

export function siteTileDefs(system: System, google: GoogleShown): TileDef[] {
  return SITE_TILES.filter((t) => (system === "all" || t.system === system) && (t.source === "google_search" ? google.gsc : t.source === "google_traffic" ? google.ga4 : true));
}

export interface TileModel {
  id: string;
  label: string;
  value: string;
  delta: DeltaView | null;
  spark?: (number | null)[];
  lowerIsBetter?: boolean;
  foot: string;
  warn: string | null;
  /** Есть дни с числами: плитку можно выбрать для графика. */
  chartable: boolean;
  /** Источник закрыт (нет подключения, сбор не шел): чисел нет, причина в пояснениях под плитками. */
  blocked?: boolean;
  source: string;
  metric: string;
}

const okDays = (p: MetricPeriods | null | undefined) => (p?.days ?? []).filter((d) => d.state === "ok");

/** Ряд показателя по дням периода и прошлого периода. Пропуск дня = null, не ноль. */
export function seriesOf(p: MetricPeriods | null | undefined, key: string) {
  const days = p?.days ?? [];
  const prev = p?.previous_days ?? [];
  const val = (d: { state: string; values: Record<string, number | null> | null }) => (d.state === "ok" ? (d.values?.[key] ?? null) : null);
  return { days: days.map((d) => d.day), current: days.map(val), previous: prev.map(val), previousDays: prev.map((d) => d.day) };
}

/** Плитка всего сайта по ответу /periods. Нет ответа: загрузка или сбой решает экран. */
export function siteTile(def: TileDef, p: MetricPeriods): TileModel {
  const base = { id: def.id, label: def.label, lowerIsBetter: def.lowerIsBetter, source: def.source, metric: def.key };
  const notes = periodNotes(p);
  const chartable = okDays(p).some((d) => d.values?.[def.key] !== null && d.values?.[def.key] !== undefined);
  const spark = chartable ? seriesOf(p, def.key).current : undefined;
  if (notes.blocked) return { ...base, value: NO_DATA, delta: null, spark, foot: def.origin, warn: "причина ниже", chartable, blocked: !chartable };
  const w = p.current;
  const cur = windowValue(w, def.key);
  const prev = windowValue(p.previous, def.key);
  const delta = p.changes
    ? deltaView({
        key: def.key, kind: def.kind, prev, cur, lowerIsBetter: def.lowerIsBetter,
        impressions: def.key === "avg_position" ? { prev: windowValue(p.previous, "impressions"), cur: windowValue(w, "impressions") } : undefined,
      })
    : null;
  const gaps = (w?.days_missing ?? 0) + (w?.days_empty ?? 0);
  return {
    ...base,
    value: fmtValue(cur, def.kind),
    delta,
    spark,
    foot: `${def.origin}${w?.scale === "month" ? ", в среднем за месяц" : ""}`,
    warn: gaps ? `дней без данных: ${gaps}` : cur === null ? "нет данных за часть дней" : null,
    chartable,
  };
}

/** Пояснения под плитками: по одному на источник, без повторов. */
export interface SourceNote {
  source: string;
  text: string;
  connect: boolean;
}

/** Ключи показателей вклада статей по источнику. */
const ECHO_KEYS: Record<"google_search" | "metrika", { key: string; label: Record<Exclude<Scope, "site">, string>; system: Exclude<System, "all"> }[]> = {
  google_search: [
    { key: "impressions", label: { echo: "Показы статей в Google", rest: "Показы остальных страниц в Google" }, system: "google" },
    { key: "clicks", label: { echo: "Переходы на статьи из Google", rest: "Переходы на остальные страницы из Google" }, system: "google" },
  ],
  metrika: [
    { key: "visits", label: { echo: "Визиты из поиска через статьи", rest: "Визиты из поиска через остальные страницы" }, system: "yandex" },
    { key: "leads", label: { echo: "Заявки в этих визитах", rest: "Заявки в этих визитах" }, system: "yandex" },
  ],
};

const pct = (v: number) => `${(v * 100).toLocaleString("ru-RU", { maximumFractionDigits: v < 0.1 ? 1 : 0 })}%`;

const CONTRIB_REASON: Record<string, string> = {
  no_articles: "Статей Echo AI на сайте за этот период еще нет.",
  not_collected_yet: "Числа по статьям еще не собраны: первый сбор идет раз в сутки.",
  google_not_connected: "Google не подключен.",
  start_unknown: "Дата начала работы не задана: период «С начала» не считается.",
  too_early: "С начала работы прошло слишком мало дней.",
  start_before_history: "Search Console хранит около 16 месяцев: «С начала» длиннее не читается.",
  error: "Последний сбор не удался, повторим автоматически.",
  site_missing: "Адрес сайта не указан.",
};
export const contribReason = (r: string | null | undefined): string => (r && CONTRIB_REASON[r]) || reasonByCode(r ?? null) || "Данных пока нет.";

/**
 * Плитки охвата «Материалы Echo AI» и «Остальные страницы» по вкладу статей (решение 864): итог периода без ряда по
 * дням и без сравнения. «Остальные» это итог сайта минус статьи на той же основе (у Google страницы, у Метрики визиты
 * из поиска по странице входа); нет одного из чисел: нет данных.
 */
export function scopeTiles(c: ArticlesContribution, scope: Exclude<Scope, "site">, system: System): { tiles: TileModel[]; notes: SourceNote[] } {
  const tiles: TileModel[] = [];
  const notes: SourceNote[] = [];
  for (const src of ["metrika", "google_search"] as const) {
    const defs = ECHO_KEYS[src].filter((d) => system === "all" || d.system === system);
    if (!defs.length) continue;
    const b: ContributionBlock | null = c[src];
    const origin = src === "google_search" ? "Google Search Console" : "Яндекс Метрика";
    if (!b || b.status !== "ok") {
      notes.push({ source: origin, text: contribReason(b?.reason ?? c.reason), connect: b?.reason === "google_not_connected" });
    }
    for (const d of defs) {
      const ok = b?.status === "ok";
      const site = ok ? (b!.site[d.key] ?? null) : null;
      const mine = ok ? (b!.values[d.key] ?? null) : null;
      const v = scope === "echo" ? mine : site !== null && mine !== null ? Math.max(0, site - mine) : null;
      const share = ok ? (b!.share[d.key] ?? null) : null;
      // доля подписывается своей основой (docs/CABINET.md, вклад статей): у Google страницы сайта, у Метрики визиты из поиска
      const basis = src === "google_search" ? "от страниц сайта в Google" : "от визитов из поиска";
      const shareText = share === null ? null : `${pct(scope === "echo" ? share : 1 - share)} ${basis}`;
      tiles.push({
        id: `${src}:${d.key}`, label: d.label[scope], value: fmtValue(v), delta: null, foot: shareText ? `${origin}, ${shareText}` : origin,
        warn: !ok ? "причина ниже" : d.key === "leads" && b?.leads_reason ? (b.leads_reason === "not_chosen" ? "цели-заявки не выбраны" : "нет данных") : b?.stale ? "данные устарели" : null,
        chartable: false, source: src, metric: d.key,
      });
    }
  }
  if (system !== "google") notes.push({ source: "Яндекс Вебмастер", text: "Показы и переходы Яндекса по отдельным страницам пока не собираем: для них выберите «Весь сайт».", connect: false });
  return { tiles, notes };
}

/** Дата публикации по Москве YYYY-MM-DD. */
export function moscowDay(isoTime: string): string | null {
  const t = Date.parse(isoTime);
  if (!Number.isFinite(t)) return null;
  return new Date(t + 3 * 3600_000).toISOString().slice(0, 10);
}

/** Метки публикаций Echo AI на графике: только вышедшие и не снятые, в днях периода. */
export function publicationMarkers(items: PublishedItem[], days: string[]): DayMarker[] {
  const set = new Set(days);
  return items
    .filter((i) => !i.withdrawn && i.published_at)
    .map((i) => ({ day: moscowDay(i.published_at!) ?? "", label: i.title, href: `/articles/${encodeURIComponent(i.article_id)}` }))
    .filter((m) => set.has(m.day))
    .sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0));
}

/** Подпись сравнения одной строкой: к чему плашки. */
export function compareLine(period: MetricPeriod): string {
  return period === "start"
    ? "Плашки: средний месяц с начала работы к срезу до начала, без контрольного сравнения."
    : "Плашки: к прошлому периоду той же длины.";
}
