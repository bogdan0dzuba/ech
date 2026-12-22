// Тексты и правила отчета за месяц (Issue #1315, docs/MONTHLY-REPORT.md). Без React и без сети.
import type { DateRange, MonthChange, MonthlyReports, MonthMaterial, MonthSource, MonthTrafficLine } from "../api/types";
import { CHANNEL_LABELS } from "../brief-fields";
import { deltaView, MIN_POSITION_IMPRESSIONS, NOTABLE_PCT, withinNoise, type DeltaView } from "../change";
import { blockedText, fmtValue, type MetricKind } from "./analytics";
import { reasonByCode } from "./siteHealth";

const MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"];
const MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"];

export const isMonthKey = (v: string): boolean => /^20\d\d-(0[1-9]|1[0-2])$/.test(v);

/** «2027-01» -> «январь 2027»; не месяц: пустая строка. */
export function monthLabel(month: string): string {
  return isMonthKey(month) ? `${MONTHS[Number(month.slice(5)) - 1]} ${month.slice(0, 4)}` : "";
}
export const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1);

/** «с 3 по 5 февраля 2027»; дни разных месяцев: «с 30 января по 1 февраля 2027». */
export function readyRange(from: string, to: string): string {
  const part = (iso: string) => ({ d: Number(iso.slice(8, 10)), m: MONTHS_GEN[Number(iso.slice(5, 7)) - 1] ?? "", y: iso.slice(0, 4) });
  const a = part(from);
  const b = part(to);
  return `с ${a.d}${a.m === b.m ? "" : ` ${a.m}`} по ${b.d} ${b.m} ${b.y}`;
}

/** Когда будет ближайший отчет. */
export function nextText(next: NonNullable<MonthlyReports["next"]>): string {
  const month = monthLabel(next.month);
  const when = readyRange(next.from, next.to);
  switch (next.state) {
    case "collecting":
      return `Отчет за ${month} собирается: ждем числа Яндекса и Google за последние дни месяца. Будет готов ${when}.`;
    case "delayed":
      return `Отчет за ${month} задерживается. Он появится здесь, как только соберется. Если его нет дольше недели, напишите нам.`;
    case "no_data":
      return "Отчитываться пока не о чем: нет ни собранных чисел, ни вышедших материалов. Первый отчет появится после месяца, в котором будет хотя бы одно из двух.";
    case "held":
      return "Обслуживание этого сайта остановлено, поэтому новые отчеты не собираются. Готовые отчеты остаются здесь.";
    default:
      return `Отчет за ${month} соберется ${when}: последние дни месяца Яндекс и Google отдают не сразу.`;
  }
}

/** Нет чисел в отчете за месяц: свои причины, остальные словами «Здоровья сайта». */
const REASON: Record<string, string> = {
  days_missing: "За часть дней месяца чисел нет, поэтому итог не показан: неполная сумма была бы занижена. Это не ноль.",
  days_without_numbers: "За часть дней месяца источник не отдал чисел, поэтому итог не показан. Это не ноль.",
  incomplete_month: "За часть дней месяца чисел нет, поэтому итог не показан: неполная сумма была бы занижена. Это не ноль.",
  no_previous_month: "Чисел за прошлый месяц нет, сравнивать не с чем.",
  before_first_visit: "Прошлый месяц начался раньше первого визита на сайте: сравнивать не с чем.",
};
export function monthReason(reason: string | null): string | null {
  return reason ? (REASON[reason] ?? reasonByCode(reason)) : null;
}
export function sourceReason(s: Pick<MonthSource, "status" | "reason" | "key">): string {
  if (s.reason && REASON[s.reason]) return REASON[s.reason];
  return blockedText(s.status === "partial" ? "no_data" : s.status, s.reason, s.key);
}

/** Во сколько раз этот месяц длиннее прошлого; границ нет: 1. */
export function monthScale(cur: DateRange | null, prev: DateRange | null): number {
  const days = (r: DateRange) => Math.round((Date.parse(r.to) - Date.parse(r.from)) / 86400_000) + 1;
  const k = cur && prev ? days(cur) / days(prev) : 1;
  return Number.isFinite(k) && k > 0 ? k : 1;
}

const ru = (n: number, d = 0) => n.toLocaleString("ru-RU", { maximumFractionDigits: d });

/**
 * Плашка изменения к прошлому месяцу. Процент берем у сервера: он посчитан по среднему за день, потому что в месяцах
 * разное число дней, и пересчет из сумм дал бы другое число. Цвет только у заметного изменения вне колебаний: для них
 * прошлый месяц приводится к длине этого (scale).
 */
export function monthDelta(key: string, kind: MetricKind, c: MonthChange | null | undefined, scale = 1): DeltaView {
  if (!c || c.now === null) return { text: "нет данных", title: "Нет данных за месяц: это не ноль.", trend: "neutral" };
  if (c.reason === "leads_not_comparable") return { text: "нет сравнения", title: "Набор целей-заявок менялся, сравнивать нельзя.", trend: "neutral" };
  if (c.before === null) return { text: "нет сравнения", title: "Чисел за прошлый месяц нет.", trend: "neutral" };
  if (c.reason === "small_base") {
    if (kind === "dec") return { text: "мало показов", title: "Позицию сравниваем при 50 показах и больше в обоих месяцах.", trend: "neutral" };
    return { text: `было ${ru(c.before)}`, title: `было ${ru(c.before)}, стало ${ru(c.now)}; для процента мало данных`, trend: "neutral" };
  }
  if (kind !== "int") {
    // показы проверил сервер: при малых показах пришла бы причина small_base
    return deltaView({ key, kind, prev: c.before, cur: c.now, lowerIsBetter: key === "avg_position", impressions: kind === "dec" ? { prev: MIN_POSITION_IMPRESSIONS, cur: MIN_POSITION_IMPRESSIONS } : undefined });
  }
  if (c.pct === null) return deltaView({ key, kind, prev: c.before, cur: c.now });
  const title = `было ${ru(c.before)}, стало ${ru(c.now)}; процент по среднему за день`;
  if (Math.round(c.pct * 10) === 0) return { text: "без изменений", title, trend: "neutral" };
  const calm = Math.abs(c.pct) < NOTABLE_PCT || withinNoise(c.before * scale, c.now);
  return {
    text: `${c.pct > 0 ? "+" : "\u2212"}${ru(Math.abs(c.pct), 1)}%`,
    title: `${title}${calm ? "; в пределах обычных колебаний" : ""}`,
    trend: calm ? "neutral" : c.pct > 0 ? "good" : "bad",
  };
}

interface TileDef {
  source: string;
  key: string;
  label: string;
  kind: MetricKind;
  origin: string;
}
const YANDEX: TileDef[] = [
  { source: "goals", key: "visits_no_robots", label: "Визиты на сайт", kind: "int", origin: "Яндекс Метрика, без роботов" },
  { source: "goals", key: "leads", label: "Заявки", kind: "int", origin: "Яндекс Метрика" },
  { source: "search", key: "impressions", label: "Показы в Яндексе", kind: "int", origin: "Яндекс Вебмастер" },
  { source: "search", key: "clicks", label: "Переходы из Яндекса", kind: "int", origin: "Яндекс Вебмастер" },
  { source: "search", key: "avg_position", label: "Средняя позиция", kind: "dec", origin: "Яндекс Вебмастер" },
];
const GOOGLE: TileDef[] = [
  { source: "google_search", key: "impressions", label: "Показы в Google", kind: "int", origin: "Google Search Console" },
  { source: "google_search", key: "clicks", label: "Переходы из Google", kind: "int", origin: "Google Search Console" },
  { source: "google_search", key: "avg_position", label: "Средняя позиция", kind: "dec", origin: "Google Search Console" },
  { source: "google_genai", key: "impressions", label: "Показы в ответах ИИ Google", kind: "int", origin: "Google Search Console, генеративный поиск" },
  { source: "google_genai", key: "clicks", label: "Переходы из ответов ИИ Google", kind: "int", origin: "Google Search Console, генеративный поиск" },
  { source: "google_traffic", key: "sessions", label: "Сеансы", kind: "int", origin: "Google Analytics 4" },
];

export interface MonthTile {
  id: string;
  source: string;
  metric: string;
  label: string;
  value: string;
  origin: string;
  delta: DeltaView | null;
}
export interface MonthBlock {
  tiles: MonthTile[];
  /** Источники без чисел: название и причина словами, одинаковые причины одной строкой. */
  notes: { source: string; text: string }[];
}

/** Необязательные источники Google (решение 802): не подключены, значит о них не пишем. */
const OPTIONAL = ["google_traffic", "google_genai"];

function emptyMetric(key: string, values: MonthSource["values"]): string {
  if (key === "avg_position" && values?.impressions === 0) return "показов за месяц не было, поэтому позиции нет.";
  if (key === "leads") return "за часть дней месяца они не посчитаны по выбранным целям, поэтому итога нет. Это не ноль.";
  return "за часть дней месяца числа нет, поэтому итога нет. Это не ноль.";
}

export function monthBlock(sources: MonthSource[], system: "yandex" | "google", scale = 1): MonthBlock {
  const tiles: MonthTile[] = [];
  const notes: { source: string; text: string }[] = [];
  const defs = system === "yandex" ? YANDEX : GOOGLE;
  const main = sources.find((s) => s.key === "google_search");
  for (const s of sources) {
    const mine = defs.filter((d) => d.source === s.key);
    if (!mine.length) continue;
    if (!s.values) {
      if (OPTIONAL.includes(s.key) && (s.key === "google_genai" ? !main?.values : s.status === "no_data" || s.status === "not_connected")) continue;
      notes.push({ source: s.origin, text: sourceReason(s) });
      continue;
    }
    for (const d of mine) {
      const v = s.values[d.key] ?? null;
      const c = s.changes[d.key];
      tiles.push({ id: `${s.key}:${d.key}`, source: s.key, metric: d.key, label: d.label, origin: d.origin, value: fmtValue(v, d.kind), delta: v === null || c?.reason === "no_data_previous" ? null : monthDelta(d.key, d.kind, c, scale) });
    }
    if (s.changes.leads?.reason === "leads_not_chosen") {
      notes.push({ source: "Заявки", text: "не выбраны цели Метрики, которые считать заявками. Их выбирают в «Настройках»." });
    }
    if (s.status !== "ok") {
      // часть чисел есть: говорим только о тех, что на экране пусты
      const empty = mine.filter((d) => (s.values?.[d.key] ?? null) === null);
      if (empty.length === mine.length) notes.push({ source: s.origin, text: sourceReason(s) });
      else for (const d of empty) if (d.key !== "leads" || s.changes.leads?.reason !== "leads_not_chosen") notes.push({ source: d.label, text: emptyMetric(d.key, s.values) });
    }
  }
  // порядок плиток как в списке определений, а не как пришли источники
  tiles.sort((a, b) => defs.findIndex((d) => `${d.source}:${d.key}` === a.id) - defs.findIndex((d) => `${d.source}:${d.key}` === b.id));
  const merged: MonthBlock["notes"] = [];
  for (const n of notes) {
    const same = merged.find((m) => m.text === n.text);
    if (same) same.source = same.source.includes(n.source) ? same.source : `${same.source}, ${n.source}`;
    else merged.push({ ...n });
  }
  return { tiles, notes: merged };
}

/** Ячейка изменения в таблице источников; оба месяца по нулям: сравнивать нечего, плашки нет. */
export function lineDelta(l: MonthTrafficLine, key: "visits" | "leads", scale = 1): DeltaView | null {
  const c = l.change?.[key];
  return c && !(c.now === 0 && c.before === 0) ? monthDelta(key, "int", c, scale) : null;
}

export const channelLabel = (channel: string): string => channel === "site" ? "Сайт" : ((CHANNEL_LABELS as Record<string, string>)[channel] ?? "Другая площадка");

export interface MaterialRow {
  title: string;
  places: { channel: string; label: string; url: string | null; day: string }[];
}
/** Один материал на нескольких площадках одной строкой, порядок по первому выходу. */
export function materialRows(items: MonthMaterial[]): MaterialRow[] {
  const rows: MaterialRow[] = [];
  for (const m of items) {
    const place = { channel: m.channel, label: channelLabel(m.channel), url: m.url, day: m.day };
    const row = rows.find((r) => r.title === m.title && !r.places.some((p) => p.channel === m.channel));
    if (row) row.places.push(place);
    else rows.push({ title: m.title, places: [place] });
  }
  return rows;
}
