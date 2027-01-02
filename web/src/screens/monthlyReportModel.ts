// Тексты и правила отчета за месяц (Issue #1315, docs/MONTHLY-REPORT.md). Без React и без сети.
import type { ContributionBlock, DateRange, MonthAiSystem, MonthChange, MonthlyReport, MonthlyReports, MonthMaterial, MonthSource, MonthTopArticle, MonthTrafficLine } from "../api/types";
import { CHANNEL_LABELS } from "../brief-fields";
import { deltaView, MIN_POSITION_IMPRESSIONS, NOTABLE_PCT, withinNoise, type DeltaView } from "../change";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "../unnamed";
import { noteText, systemTitle } from "./aiVisibilityModel";
import { contribReason, pct } from "./analytics/overviewModel";
import { blockedText, fmtValue, type MetricKind } from "./analyticsModel";
import { reasonByCode } from "./siteHealthModel";

const MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"];
const MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"];

export const isMonthKey = (v: string): boolean => /^20\d\d-(0[1-9]|1[0-2])$/.test(v);

/** «2027-01» -> «январь 2027»; не месяц: пустая строка. */
export function monthLabel(month: string): string {
  return isMonthKey(month) ? `${MONTHS[Number(month.slice(5)) - 1]} ${month.slice(0, 4)}` : "";
}
export const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1);

/** «2027-02-03» -> «3 февраля 2027». */
export function dayWords(iso: string): string {
  return `${Number(iso.slice(8, 10))} ${MONTHS_GEN[Number(iso.slice(5, 7)) - 1] ?? ""} ${iso.slice(0, 4)}`;
}

/** Когда будет ближайший отчет. */
export function nextText(next: NonNullable<MonthlyReports["next"]>): string {
  const month = monthLabel(next.month);
  switch (next.state) {
    case "collecting":
      return `Отчет за ${month} собирается: ждем числа Яндекса и Google за последние дни месяца. Он появится здесь, как только они придут, не позже ${dayWords(next.to)}. Если в «Подключениях» просят войти заново, сделайте это: без доступа чисел этого сервиса в отчете не будет.`;
    case "delayed":
      return `Отчет за ${month} задерживается. Он появится здесь, как только соберется. Если его нет дольше недели, напишите нам.`;
    case "no_data":
      return "Отчитываться пока не о чем: нет ни собранных чисел, ни вышедших материалов. Первый отчет появится после месяца, в котором будет хотя бы одно из двух.";
    case "held":
      return "Обслуживание этого сайта остановлено, поэтому новые отчеты не собираются. Готовые отчеты остаются здесь.";
    default:
      return `Отчет за ${month} соберется ${dayWords(next.from)}, а если Яндекс или Google задержат числа за последние дни месяца, то не позже ${dayWords(next.to)}.`;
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

export interface TileDef {
  source: string;
  key: string;
  label: string;
  kind: MetricKind;
  origin: string;
}
export const YANDEX: TileDef[] = [
  { source: "goals", key: "visits_no_robots", label: "Визиты на сайт", kind: "int", origin: "Яндекс Метрика, без роботов" },
  { source: "goals", key: "leads", label: "Заявки", kind: "int", origin: "Яндекс Метрика" },
  { source: "search", key: "impressions", label: "Показы в Яндексе", kind: "int", origin: "Яндекс Вебмастер" },
  { source: "search", key: "clicks", label: "Переходы из Яндекса", kind: "int", origin: "Яндекс Вебмастер" },
  { source: "search", key: "avg_position", label: "Средняя позиция", kind: "dec", origin: "Яндекс Вебмастер" },
];
export const GOOGLE: TileDef[] = [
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
export const OPTIONAL = ["google_traffic", "google_genai"];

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
    // показов не было весь месяц: источник собран целиком (решение 2152), но пустую позицию все равно объясняем
    if (s.status !== "ok" || s.values.impressions === 0) {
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

export interface ArticleTile {
  metric: string;
  label: string;
  value: string;
  foot: string;
  warn: string | null;
}
export interface ArticlesView {
  tiles: ArticleTile[];
  notes: string[];
  /** Первый день чисел, если первая статья вышла не с начала месяца. */
  from: string | null;
}
/** Об этих причинах уже сказала часть «Поиск Google» этого же отчета. */
const GOOGLE_SAID = new Set(["not_connected", "action_required", "no_permission", "no_site", "site_missing"]);

/** «Что сделали наши статьи»: числа по страницам статей и какая это часть сайта. Нет данных словами, а не нулем. */
export function articlesView({ metrika: m, google: g }: NonNullable<MonthlyReport["articles"]>, period: DateRange | null): ArticlesView {
  if (m.reason === "no_articles") return { tiles: [], notes: ["К концу месяца на сайте не нашлось наших статей с известными адресом и датой выхода, поэтому чисел по ним нет."], from: null };
  const tiles: ArticleTile[] = [];
  const notes: string[] = [];
  const say = (origin: string, b: ContributionBlock, src: "metrika" | "google_search") => notes.push(`${origin}: ${monthReasonOf(b.reason) ?? contribReason(b.reason, src)}`);
  if (m.status === "ok") {
    const tile = (metric: "visits" | "leads", label: string, basis: string) => {
      const v = m.values[metric] ?? null, site = m.site[metric] ?? null, share = m.share[metric] ?? null;
      tiles.push({
        metric, label, value: v === null ? fmtValue(v) : atLeast(fmtValue(v), m.unnamed, metric),
        foot: v !== null && share !== null ? `${atLeast(pct(share), m.unnamed, metric)} от ${fmtValue(site)} ${basis}` : "Яндекс Метрика",
        warn: metric === "leads" && m.leads_reason ? "за часть дней не посчитаны" : null,
      });
    };
    tile("visits", "Визиты из поиска через статьи", "визитов из поиска");
    // цели не выбраны: об этом говорит часть с визитами и заявками всего сайта
    if (m.leads_reason !== "not_chosen") tile("leads", "Заявки в этих визитах", "заявок из поиска");
    if (hasUnnamed(m.unnamed, "visits")) {
      notes.push((m.values.visits ?? null) === null ? `${UNNAMED_WHY}, и ни одной нашей статьи в этом месяце не назвала. Это не ноль.` : `${UNNAMED_WHY}, поэтому ${hasUnnamed(m.unnamed, "leads") && !m.leads_reason ? "визитов и заявок" : "визитов"} у статей может быть больше.`);
    }
  } else say("Яндекс Метрика", m, "metrika");
  if (g?.status === "ok") {
    const tile = (metric: "impressions" | "clicks", label: string, basis: string) => {
      const share = g.share[metric] ?? null;
      tiles.push({ metric: `google_${metric}`, label, value: fmtValue(g.values[metric] ?? null), foot: share !== null ? `${pct(share)} ${basis}` : "Google Search Console", warn: null });
    };
    tile("impressions", "Показы статей в Google", "показов страниц сайта в Google");
    tile("clicks", "Переходы на статьи из Google", "переходов на страницы сайта из Google");
  } else if (g && !(g.reason && GOOGLE_SAID.has(g.reason))) say("Google Search Console", g, "google_search");
  if (tiles.length) notes.push("Показов и переходов Яндекса по отдельным статьям в отчете пока нет.");
  const start = [m, g].find((b) => b?.status === "ok")?.from ?? null;
  return { tiles, notes, from: start && period && start > period.from ? start : null };
}
const monthReasonOf = (reason: string | null): string | null => (reason && REASON[reason]) || null;

/** Числа лучшей статьи одной строкой: заявки, визиты, переходы из Google. Нет данных не пишем, ноль рядом с числом тоже. */
export function topNumbers(a: MonthTopArticle, unnamed: ContributionBlock["unnamed"]): string {
  const part = (v: number | null, label: string, key?: string) => (v ? [`${label}: ${key ? atLeast(fmtValue(v), unnamed, key) : fmtValue(v)}`] : []);
  return [...part(a.leads, "заявки", "leads"), ...part(a.visits, "визиты из поиска", "visits"), ...part(a.clicks, "переходы из Google")].join(", ");
}

/** Ответ нейросети одной строкой; вывода нет: причина словами, без доли. */
export function aiLine(s: MonthAiSystem): { title: string; text: string } {
  const title = systemTitle(s);
  if (s.named === null) return { title, text: noteText({ conclusion: false, note: s.note, general_answered: s.answered, general_total: s.total }) ?? "" };
  return { title, text: s.named ? `Компанию или ее сайт назвали в ${s.named} из ${s.answered} ответов.` : `Ни в одном из ${s.answered} ответов компанию пока не назвали.` };
}
