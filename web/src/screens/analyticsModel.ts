import type { ChartSeries } from "../ui/LineChart";
import type { AnalyticsPeriod, DateRange, HealthSource, HealthStatus, MetricChange, MetricDay, MetricPeriod, MetricPeriods, MetricSeries, MetricWindow, TrafficLine, TrafficSources } from "../api/types";
import { reasonByCode, reasonText } from "./siteHealthModel";
import { pctAllowed, smallBase, smallBaseText } from "../change";

/** Чистые функции экрана «Аналитика» (B14.13): форматы, причины, сборка рядов графика. Нет данных = «нет данных», не ноль. */

export const NO_DATA = "нет данных";
/** Плитка закрытого источника: причину говорит строка под плитками. */
export const WHY_BELOW = "причина ниже";
export type System = "all" | "yandex" | "google";
export type ChartMetric = "clicks" | "impressions" | "visits";

export const PERIOD_LABEL: Record<MetricPeriod, string> = { "28": "28 дней", "90": "90 дней", start: "С начала работы" };
/** Подпись периода «Аналитики»: свой диапазон датами. */
export function periodLabel(period: AnalyticsPeriod, range?: DateRange | null): string {
  if (period !== "custom") return PERIOD_LABEL[period];
  const d = (x: string) => x.split("-").reverse().join(".");
  return range ? `С ${d(range.from)} по ${d(range.to)}` : "Свои даты";
}
export const SYSTEM_LABEL: Record<System, string> = { all: "Все системы", yandex: "Яндекс", google: "Google" };
export const CHART_METRIC_LABEL: Record<ChartMetric, string> = { clicks: "Переходы", impressions: "Показы", visits: "Посещения" };

export type MetricKind = "int" | "dec" | "pct";
export interface TileMetric {
  key: string;
  label: string;
  kind: MetricKind;
  /** Позиция: чем меньше число, тем выше; изменение не окрашиваем. */
  lowerIsBetter?: boolean;
}
export interface TileSource {
  source: "search" | "google_search" | "goals" | "google_traffic";
  system: Exclude<System, "all">;
  title: string;
  origin: string;
  metrics: TileMetric[];
}

/** Плитки Обзора: Яндекс и Google отдельно, в одно число не складываются. Метрика относится к блоку Яндекса. */
export const TILE_SOURCES: TileSource[] = [
  {
    source: "search", system: "yandex", title: "Поиск Яндекса", origin: "Яндекс Вебмастер",
    metrics: [
      { key: "impressions", label: "Показы", kind: "int" },
      { key: "clicks", label: "Переходы", kind: "int" },
      { key: "avg_position", label: "Средняя позиция", kind: "dec", lowerIsBetter: true },
    ],
  },
  {
    source: "goals", system: "yandex", title: "Визиты и заявки", origin: "Яндекс Метрика",
    metrics: [
      { key: "visits_no_robots", label: "Визиты без роботов", kind: "int" },
      { key: "visits", label: "Все визиты", kind: "int" },
      { key: "leads", label: "Заявки", kind: "int" },
    ],
  },
  {
    source: "google_search", system: "google", title: "Поиск Google", origin: "Google Search Console",
    metrics: [
      { key: "impressions", label: "Показы", kind: "int" },
      { key: "clicks", label: "Переходы", kind: "int" },
      { key: "ctr", label: "CTR", kind: "pct" },
      { key: "avg_position", label: "Средняя позиция", kind: "dec", lowerIsBetter: true },
    ],
  },
  {
    source: "google_traffic", system: "google", title: "Визиты по данным Google Analytics 4", origin: "Google Analytics 4",
    metrics: [{ key: "sessions", label: "Сеансы", kind: "int" }],
  },
];

export const tilesFor = (system: System): TileSource[] => TILE_SOURCES.filter((t) => system === "all" || t.system === system);

const nf = (n: number, digits = 0) => n.toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });

/** Значение плитки. null и неизвестное = «нет данных», ноль остается нулем. */
export function fmtValue(v: number | null | undefined, kind: MetricKind = "int"): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return NO_DATA;
  if (kind === "pct") return `${nf(v, 2)} %`;
  if (kind === "dec") return nf(v, v % 1 === 0 ? 0 : Math.abs(v) < 100 ? 1 : 0);
  return nf(Math.round(v));
}

// знак и процент как на Главной: «−» (минус, не дефис), «%» без пробела, не больше одного знака после запятой
const signed = (n: number, digits: number) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("ru-RU", { maximumFractionDigits: digits })}`;

/** База для процента (решение 163, п. 3): показатель, прошлое и нынешнее значение. Без базы процент не показываем. */
export interface ChangeBase {
  key: string;
  prev: number | null | undefined;
  cur: number | null | undefined;
}

/** Изменение к прошлому периоду. Нет данных: «нет данных», не ноль. Процент только при базе не меньше MIN_BASE. */
export function fmtChange(c: MetricChange | null | undefined, kind: MetricKind = "int", base?: ChangeBase): string {
  if (!c || (c.delta === null && c.pct === null)) return NO_DATA;
  if (kind !== "int") return c.delta === null ? NO_DATA : `${signed(c.delta, 2)}${kind === "pct" ? " п. п." : ""}`;
  if (base && smallBase(base.key, base.prev)) return smallBaseText(base.prev, base.cur, (n) => nf(Math.round(n)));
  const pctOk = c.pct !== null && (!base || pctAllowed(base.key, base.prev));
  if (pctOk && c.delta !== null) return `${signed(c.pct!, 1)}% (${signed(c.delta, 0)})`;
  if (pctOk) return `${signed(c.pct!, 1)}%`;
  // прошлое число было нулем или базы нет: процент не определен, показываем только разницу
  return c.delta === null ? NO_DATA : `${signed(c.delta, 0)} (без процента)`;
}

/** Значение для окна: у окна нет ключа или окна нет = null. */
export const windowValue = (w: MetricWindow | null | undefined, key: string): number | null => w?.values?.[key] ?? null;

export const periodRange = (w: Pick<MetricWindow, "from" | "to">, fmtDate: (iso: string) => string): string => `${fmtDate(w.from)} - ${fmtDate(w.to)}`;

/** Подпись под плитками: дни без точки и дни «проверено, чисел нет». Пусто, если все дни на месте. */
export function gapsText(w: MetricWindow | null | undefined): string | null {
  if (!w) return null;
  const parts: string[] = [];
  if (w.days_missing) parts.push(`${w.days_missing} дн. не собраны`);
  if (w.days_empty) parts.push(`за ${w.days_empty} дн. сервис чисел не прислал`);
  return parts.length ? `Дни без данных: ${parts.join(", ")}. Числа с такими днями показаны как «${NO_DATA}», а не нулем.` : null;
}

/** Подпись сравнения: для «с начала» это средний месяц к исходному срезу до начала работы, без контрольной группы. */
export function compareCaption(p: Pick<MetricPeriods, "period" | "no_control" | "previous">): string {
  if (p.period === "start") return "в среднем за месяц, к исходному срезу до начала работы, без контрольного сравнения";
  return p.no_control ? "к прошлому периоду, без контрольного сравнения" : "к прошлому периоду той же длины";
}

/** Причина закрытого источника словами (статус не ok). */
export function blockedText(status: HealthStatus, reason: string | null, key: string): string {
  return reasonText({ status, reason, key }) ?? reasonByCode(reason, key) ?? "Данных пока нет.";
}

export interface SourceNote {
  /** Что показать вместо чисел; null: числа есть. */
  blocked: string | null;
  /** Почему нет сравнения (числа при этом есть). */
  compare: string | null;
}

/** Дата дня YYYY-MM-DD как ДД.ММ.ГГГГ (день без времени, пояс не нужен); иная строка как есть. */
export const fmtDay = (iso: string): string => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return m ? `${m[3]}.${m[2]}.${m[1]}` : iso;
};

/** Дней от a до b включительно (YYYY-MM-DD); неверная дата: NaN. */
const daysBetween = (a: string, b: string): number => Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000) + 1;

/** history_short (решение 805): с какой даты у сервиса числа и что делать. Совет «28 дней» только у периода 90 и только если за 28 дней числа есть целиком. */
function historyShortText(p: MetricPeriods): string | null {
  if (p.reason !== "history_short" || !p.data_from) return null;
  const since = fmtDay(p.data_from);
  const head = `Числа есть только с ${since}, поэтому итога за весь период нет.`;
  const enough28 = p.period === "90" && p.current?.to ? daysBetween(p.data_from, p.current.to) >= 28 : false;
  return enough28 ? `${head} За 28 дней он есть.` : head;
}

/** Причины словами: закрытый источник (status не ok) и отсутствие сравнения. Незнакомый код: общая фраза, не выдумка. */
export function periodNotes(p: MetricPeriods): SourceNote {
  const blocked = p.status === "ok" && p.current ? null : (historyShortText(p) ?? blockedText(p.status, p.reason, p.source));
  const compare = p.status === "ok" && p.current && !p.changes ? (reasonByCode(p.compare_reason, p.source) ?? "Сравнения с прошлым периодом нет.") : null;
  return { blocked, compare };
}

/**
 * Подпись графика Обзора (Issue #808): точка это число одного дня того же периода, что и числа выше; пропуск не ноль.
 * Для «с начала»: дни с даты начала работы.
 */
export function dayNote(period: MetricPeriod): string {
  const span = period === "start" ? "каждый день с начала работы" : `каждый день периода ${PERIOD_LABEL[period]}`;
  return `Точка: число за ${span}, те же дни, что у чисел выше. День, за который данных нет, рвет линию и нулем не считается`;
}

// цвета как на Главной: Яндекс красный, Google синий
const COLORS = { yandex: "var(--yandex-dot)", google: "var(--accent)", visits: "var(--ok)" };

/** Дни ряда периода, если в нем есть хоть одно число; иначе пусто (закрытый источник или дней нет). */
const usableDays = (p: MetricPeriods | null | undefined): MetricDay[] => (p?.days?.some((d) => d.state === "ok") ? p.days : []);

/** Все дни рядов по порядку без повторов: чтобы линии разных источников делили одну ось. */
export function unionDays(list: (MetricPeriods | null | undefined)[]): string[] {
  return [...new Set(list.flatMap((p) => usableDays(p).map((d) => d.day)))].sort();
}

/** Линия по ключу показателя на общей оси дней. День без точки, пустой или без числа = null (пропуск), не ноль. */
export function lineFor(p: MetricPeriods | null | undefined, key: string, days: string[], label: string, color: string, k: string): ChartSeries {
  const byDay = new Map(usableDays(p).map((d) => [d.day, d.values?.[key] ?? null] as const));
  return { key: k, label, color, points: days.map((d) => ({ x: d, y: byDay.get(d) ?? null })) };
}

/** Есть ли в линии хоть одно число. */
export const hasNumbers = (s: ChartSeries): boolean => s.points.some((p) => p.y !== null);

/** Числа периода трех источников графика (тот же ответ, что у карточек: /api/site/health/periods). */
export interface ChartInput {
  search: MetricPeriods | null;
  google: MetricPeriods | null;
  goals: MetricPeriods | null;
}

/**
 * Линии графика Обзора из дней выбранного периода (Issue #808). Переходы и Показы: Яндекс и Google отдельными линиями
 * (при выбранной системе одна). Посещения: только Метрика (visits_no_robots). Источник без чисел за дни периода линией не
 * рисуется: причина идет подписью, ноль не подставляется. Итога периода может не быть (не все дни есть), а линия есть.
 */
export function chartLines(metric: ChartMetric, system: System, input: ChartInput): ChartSeries[] {
  const days = unionDays([input.search, input.google, input.goals]);
  const out: ChartSeries[] = [];
  if (metric === "visits") {
    if (system !== "google") out.push(lineFor(input.goals, "visits_no_robots", days, "Визиты без роботов (Метрика)", COLORS.visits, "goals"));
    return out.filter((l) => l.points.length > 0);
  }
  if (system !== "google") out.push(lineFor(input.search, metric, days, "Яндекс", COLORS.yandex, "yandex"));
  if (system !== "yandex") out.push(lineFor(input.google, metric, days, "Google", COLORS.google, "google"));
  return out.filter((l) => l.points.length > 0);
}

/** Есть ли у источника дни с числами за период (иначе график пишет причину). */
export const hasDays = (p: MetricPeriods | null | undefined): boolean => usableDays(p).length > 0;

/** Какие ряды нужны для выбора (для подписей о закрытых источниках). */
export function chartSources(metric: ChartMetric, system: System): ("search" | "google_search" | "goals")[] {
  if (metric === "visits") return system === "google" ? [] : ["goals"];
  return system === "yandex" ? ["search"] : system === "google" ? ["google_search"] : ["search", "google_search"];
}

/** Ряд индексации (snapshot): точка это состояние на день. */
export function indexingLines(series: MetricSeries | null | undefined): ChartSeries[] {
  if (!series || series.status !== "ok") return [];
  const days = [...new Set(series.points.map((p) => p.day))].sort();
  const line = (key: string, label: string, color: string, k: string): ChartSeries => {
    const byDay = new Map(series.points.map((p) => [p.day, p.values?.[key] ?? null] as const));
    return { key: k, label, color, points: days.map((d) => ({ x: d, y: byDay.get(d) ?? null })) };
  };
  return [
    line("pages_in_search", "Страниц сайта в поиске Яндекса", COLORS.yandex, "pages"),
    line("articles_in_search", "Наших статей в поиске", COLORS.visits, "articles"),
  ];
}

/**
 * Пояснения вкладки «Индексация», когда чисел мало, но это не сбой (Лида, 18.12): статей Echo AI еще нет, поэтому
 * «в поиске» без чисел; Вебмастер подключен недавно, поэтому на графике одна точка. Без них экран выглядел сломанным.
 */
export function indexingNotes(src: Pick<HealthSource, "items"> | undefined, lines: ChartSeries[], fmtDate: (iso: string) => string): { card: string | null; chart: string | null } {
  const published = src?.items.find((i) => i.key === "articles_published")?.value;
  const card = published === 0
    ? "Статей Echo AI на сайте пока нет, поэтому строки про статьи в поиске без чисел. Они появятся после выхода первой статьи."
    : null;
  const days = [...new Set(lines.flatMap((l) => l.points.filter((p) => p.y !== null).map((p) => String(p.x))))].sort();
  const chart = days.length === 1
    ? `Пока одна точка: число страниц в поиске записывается раз в день, первая запись ${fmtDate(days[0])}. График копится с этого дня, прошлых дней у нас нет.`
    : null;
  return { card, chart };
}

/** На графике есть дни из истории Вебмастера (Issue #940): в них только страницы сайта, почему ряд статей короче. */
export function pastDaysNote(series: MetricSeries | null | undefined): string | null {
  return series?.status === "ok" && series.points.some((p) => p.origin === "backfilled" && p.values?.pages_in_search != null)
    ? "Дни, когда Echo AI еще не собирал числа, взяты из истории Яндекс Вебмастера: в них есть только страницы сайта, по нашим статьям данных нет."
    : null;
}

/** Подпись строки источников: «данные с ...», причины. */
export function trafficNotes(t: TrafficSources, fmtDate: (iso: string) => string, off = false): string[] {
  const out: string[] = [];
  if (t.data_from) out.push(`Данные с ${fmtDate(t.data_from)}: раньше визитов на сайте не было.`);
  if (t.leads && t.leads !== "ok") out.push(off ? "Заявок нет данных." : t.leads_text ?? (t.leads === "not_chosen" ? "Цели-заявки не выбраны: заявок нет данных." : "Заявок нет данных."));
  const prev = reasonByCode(t.previous_reason ?? undefined);
  if (prev) out.push(prev);
  else if (t.previous_reason) out.push("Сравнения с прошлым периодом нет.");
  return out;
}

/** Закрыта ли вкладка источников: причина словами или null. */
export function trafficBlocked(t: TrafficSources): string | null {
  if (t.status === "ok" && t.total) return null;
  return reasonText({ status: t.status, reason: t.reason, key: "goals" }) ?? reasonByCode(t.reason) ?? "Данных пока нет.";
}

/** Изменение строки источников: визиты и заявки двумя строками. */
export function lineChangeText(l: TrafficLine): { visits: string; leads: string } {
  return {
    visits: fmtChange(l.change?.visits, "int", { key: "visits", prev: l.previous?.visits, cur: l.visits }),
    leads: fmtChange(l.change?.leads, "int", { key: "leads", prev: l.previous?.leads, cur: l.leads }),
  };
}

export const isClosed = (status: HealthStatus): boolean => status !== "ok";
