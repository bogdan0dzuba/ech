// Тексты и правила отчета за неделю (Issue #723, docs/WEEKLY-REPORT.md, разделы 4, 5 и 7.1). Без React и без сети.
import type { MonthChange, MonthSource, WeeklyReport, WeeklyReports, WeeklySignalItem } from "../api/types";
import { deltaView, MIN_POSITION_IMPRESSIONS, NOTABLE_PCT, withinNoise, type DeltaView } from "../change";
import { blockedText, fmtValue } from "./analyticsModel";
import { dayWords, GOOGLE, OPTIONAL, YANDEX, type MonthBlock } from "./monthlyReportModel";

/** Понедельник в виде ГГГГ-ММ-ДД. */
export const isWeekKey = (v: string): boolean => /^20\d\d-\d\d-\d\d$/.test(v) && new Date(`${v}T00:00:00Z`).getUTCDay() === 1 && new Date(`${v}T00:00:00Z`).toISOString().startsWith(v);

const addDays = (iso: string, n: number) => new Date(Date.parse(iso) + n * 86400_000).toISOString().slice(0, 10);

/** «8-14 февраля 2027»; через границу месяца или года: «29 декабря 2026 - 4 января 2027». */
export function weekLabel(week: string): string {
  const end = addDays(week, 6);
  if (week.slice(0, 7) === end.slice(0, 7)) return `${Number(week.slice(8))}-${dayWords(end)}`;
  const first = dayWords(week);
  return `${week.slice(0, 4) === end.slice(0, 4) ? first.slice(0, -5) : first} - ${dayWords(end)}`;
}

/** Строка о прошлой неделе, отчета за которую еще нет. */
export function pendingText({ week_start, state, reason }: NonNullable<WeeklyReports["pending"]>): string {
  const week = weekLabel(week_start);
  if (state === "error") return `Отчет за неделю ${week} задерживается. Он появится здесь, как только соберется.`;
  if (reason === "sources_incomplete") return `Отчет за неделю ${week} собирается: ждем числа за последние дни. Он появится не позже пятницы.`;
  return `Отчет за неделю ${week} соберется в среду, а если часть чисел задержится, то не позже пятницы.`;
}

const ru = (n: number, d = 0) => n.toLocaleString("ru-RU", { maximumFractionDigits: d });

/** Плашка изменения к прошлой неделе. Процент считает сервер и только при достаточной прошлой неделе. */
export function weekDelta(key: string, kind: "int" | "dec" | "pct", c: MonthChange | null | undefined): DeltaView | null {
  if (!c || c.now === null || c.reason === "leads_not_chosen" || c.reason === "no_data_previous") return null;
  if (c.reason === "leads_not_comparable") return { text: "нет сравнения", title: "Набор целей-заявок менялся, сравнивать нельзя.", trend: "neutral" };
  if (c.before === null) return null;
  if (c.reason === "small_base") {
    if (kind === "dec") return { text: "мало показов", title: "Позицию сравниваем при 50 показах и больше в обеих неделях.", trend: "neutral" };
    return { text: `было ${ru(c.before)}`, title: `было ${ru(c.before)}, стало ${ru(c.now)}; мало данных для процентов`, trend: "neutral" };
  }
  if (kind !== "int") {
    // показы проверил сервер: при малых показах пришла бы причина small_base
    return deltaView({ key, kind, prev: c.before, cur: c.now, lowerIsBetter: key === "avg_position", impressions: kind === "dec" ? { prev: MIN_POSITION_IMPRESSIONS, cur: MIN_POSITION_IMPRESSIONS } : undefined });
  }
  if (c.pct === null) return deltaView({ key, kind, prev: c.before, cur: c.now });
  const title = `было ${ru(c.before)}, стало ${ru(c.now)}`;
  if (Math.round(c.pct * 10) === 0) return { text: "без изменений", title, trend: "neutral" };
  const calm = Math.abs(c.pct) < NOTABLE_PCT || withinNoise(c.before, c.now);
  return {
    text: `${c.pct > 0 ? "+" : "\u2212"}${ru(Math.abs(c.pct), 1)}%`,
    title: `${title}${calm ? "; в пределах обычных колебаний" : ""}`,
    trend: calm ? "neutral" : c.pct > 0 ? "good" : "bad",
  };
}

const REASON: Record<string, string> = {
  days_missing: "за часть дней недели чисел нет, поэтому итог не показан: неполная сумма была бы занижена. Это не ноль.",
  days_without_numbers: "за часть дней недели источник не отдал чисел, поэтому итог не показан. Это не ноль.",
  incomplete_week: "за часть дней недели чисел нет, поэтому итог не показан. Это не ноль.",
  leads_partial: "заявки посчитаны не за все дни недели, поэтому итога по ним нет.",
  no_numbers: "за эту неделю чисел нет. Это не ноль.",
  no_visits_yet: "счетчик еще не видел визитов.",
  no_previous_week: "Чисел за прошлую неделю нет, сравнивать не с чем.",
  before_first_visit: "Прошлая неделя началась раньше первого визита на сайте: сравнивать не с чем.",
};
export function weekReason(status: MonthSource["status"], reason: string | null, key: string): string {
  return (reason && REASON[reason]) || blockedText(status === "partial" ? "no_data" : status, reason, key);
}

/** Плитки недели одной системы и объяснения там, где числа нет (правила те же, что у месяца). */
export function weekBlock(sources: MonthSource[], system: "yandex" | "google"): MonthBlock {
  const defs = system === "yandex" ? YANDEX : GOOGLE;
  const main = sources.find((s) => s.key === "google_search");
  const tiles: MonthBlock["tiles"] = [];
  const notes: MonthBlock["notes"] = [];
  const say = (source: string, text: string) => {
    const same = notes.find((n) => n.text === text);
    if (!same) notes.push({ source, text });
    else if (!same.source.includes(source)) same.source = `${same.source}, ${source}`;
  };
  for (const s of sources) {
    const mine = defs.filter((d) => d.source === s.key);
    if (!mine.length) continue;
    const empty = mine.filter((d) => (s.values?.[d.key] ?? null) === null);
    if (empty.length === mine.length) {
      // необязательные источники Google (решение 802): не подключены, значит о них не пишем
      if (OPTIONAL.includes(s.key) && (s.key === "google_genai" ? !main?.values : s.status === "no_data" || s.status === "not_connected")) continue;
      say(s.origin, weekReason(s.status, s.reason, s.key));
      continue;
    }
    for (const d of mine) {
      const v = s.values![d.key] ?? null;
      if (v === null) continue;
      tiles.push({ id: `${s.key}:${d.key}`, source: s.key, metric: d.key, label: d.label, origin: d.origin, value: fmtValue(v, d.kind), delta: weekDelta(d.key, d.kind, s.changes[d.key]) });
    }
    for (const d of empty) {
      if (d.key === "leads" && s.changes.leads?.reason === "leads_not_chosen") say("Заявки", "не выбраны цели Метрики, которые считать заявками. Их выбирают в «Настройках».");
      else if (d.key === "avg_position" && s.values?.impressions === 0) say(d.label, "показов за неделю не было, поэтому позиции нет.");
      else say(d.label, REASON[d.key === "leads" ? "leads_partial" : "days_without_numbers"]);
    }
  }
  tiles.sort((a, b) => defs.findIndex((d) => `${d.source}:${d.key}` === a.id) - defs.findIndex((d) => `${d.source}:${d.key}` === b.id));
  return { tiles, notes };
}

/** Числа Яндекса по адресам статей. Клиенту о выключенном сборе не пишем: это служебное. */
export function articlesYandexText(y: NonNullable<WeeklyReport["articles"]>["yandex"], team: boolean, day: (iso: string) => string): string | null {
  if (y.status === "ok") {
    if (y.impressions === null || y.clicks === null) return null;
    const short = y.days !== null && y.days_total !== null && y.days < y.days_total;
    const dates = y.period ? ` с ${day(y.period.from)} по ${day(y.period.to)}` : "";
    const head = short ? `Яндекс по страницам статей${dates} (${y.days} из ${y.days_total} дней, это не итог недели)` : "Яндекс по страницам статей";
    const early = y.preliminary ? `, предварительно${short || !dates ? "" : `${dates}`}` : "";
    const outside = y.not_covered ? ` Статей вне этой суммы: ${y.not_covered}.` : "";
    return `${head}${early}: показов ${ru(y.impressions)}, переходов ${ru(y.clicks)}.${outside}`;
  }
  if (y.reason === "days_not_final") return "К сборке отчета Яндекс еще не досчитал эту неделю по страницам статей, поэтому этих чисел здесь нет.";
  if (y.reason === "days_missing") return "Яндекс по страницам статей: за часть дней недели чисел нет, поэтому сумма не показана. Это не ноль.";
  return team ? "Чисел Яндекса по страницам статей нет: мониторинг запросов по адресам не включен." : null;
}

const SYSTEM: Record<string, string> = { yandex: "Яндекс", google: "Google", site: "Сайт" };
const SEVERITY: Record<string, string> = { fatal: "фатальные", critical: "критичные", possible: "возможные" };
const METRIC: Record<string, [string, string]> = {
  clicks: ["Переходы из поиска", "переходов"],
  impressions: ["Показы в поиске", "показов"],
  visits: ["Визиты", "визитов"],
  visits_no_robots: ["Визиты", "визитов"],
  sessions: ["Сеансы", "сеансов"],
};
export const RULE_TITLE: Record<string, string> = {
  near_top: "Почти в первой десятке",
  low_ctr: "Видят, но мало переходят",
  no_impressions: "Статья еще без показов",
  yandex_not_in_search: "Статья не найдена в поиске",
  site_problems: "Проблемы сайта в Вебмастере",
  source_stale: "Числа источника не обновляются",
  empty_days: "Дни без чисел",
  site_drop: "Заметное падение",
};
export const systemName = (s: string): string => SYSTEM[s] ?? "Сайт";
/** Правило near_top берет места 8-20: до 10 включительно это уже первая десятка. */
const inTopTen = (position: unknown): boolean => typeof position === "number" && Math.round(position * 10) <= 100;
export const ruleTitle = (rule: string, numbers?: Record<string, unknown>): string =>
  rule === "near_top" && inTopTen(numbers?.position) ? "Внизу первой десятки" : RULE_TITLE[rule] ?? "Наблюдение";

const n = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const num = (v: unknown, d = 0): string => (n(v) === null ? "нет данных" : ru(n(v)!, d));
/** За какой срок показы: у статьи окно в днях, у запроса даты снимка Вебмастера. Срока нет: не называем. */
function showsPeriod(x: Record<string, unknown>): string {
  const w = x.window as { from?: unknown; to?: unknown } | null | undefined;
  if (w) return typeof w.from === "string" && typeof w.to === "string" ? ` с ${dayWords(w.from)} по ${dayWords(w.to)}` : "";
  return n(x.window_days) === null ? "" : ` за ${num(x.window_days)} дней`;
}

/** Наблюдение по правилу словами: только числа, по которым оно сработало, без причин и обещаний. */
export function signalText(i: WeeklySignalItem, sourceTitle: (key: string) => string): string {
  const x = i.numbers;
  switch (i.rule) {
    case "near_top":
      return `Средняя позиция ${num(x.position, 1)}, показов${showsPeriod(x)}: ${num(x.impressions)}. ${inTopTen(x.position) ? "Это нижняя часть первой десятки." : "До первой десятки недалеко."}`;
    case "low_ctr":
      return `Позиция ${num(x.position, 1)}, показов${showsPeriod(x)}: ${num(x.impressions)}, переходят ${num(x.ctr, 2)}% увидевших.`;
    case "no_impressions":
      return `За 28 дней ни одного показа. Дней с выхода: ${num(x.age_days)}.`;
    case "yandex_not_in_search":
      return `В выборке Вебмастера статьи нет. Дней с выхода: ${num(x.days_since_publish)}.`;
    case "site_problems":
      return `Проблемы, важность «${SEVERITY[i.subject] ?? i.subject}»: ${num(x.count)}${n(x.previous_count) === null ? "" : `, неделей раньше ${num(x.previous_count)}`}.`;
    case "source_stale":
      return `${sourceTitle(i.subject)}: ${blockedText(x.status === "action_required" ? "action_required" : x.status === "error" ? "error" : "stale", typeof x.reason === "string" ? x.reason : null, i.subject)}`;
    case "empty_days":
      return `${sourceTitle(i.subject)}: на этой неделе подряд без ${METRIC[String(x.metric)]?.[1] ?? "чисел"} дней: ${num(x.longest_run)}.`;
    case "site_drop": {
      const pct = n(x.pct);
      return `${METRIC[String(x.metric)]?.[0] ?? "Числа"} за неделю к прошлой: было ${num(x.before)}, стало ${num(x.now)}${pct === null ? "" : ` (\u2212${ru(Math.abs(pct), 1)}%)`}.`;
    }
    default:
      return "Сработало правило, описания которого в этой версии кабинета еще нет.";
  }
}

const FAILED: Record<string, string> = {
  summary_yandex: "числа Яндекса по всему сайту",
  summary_google: "числа Google по всему сайту",
  traffic: "источники визитов",
  articles: "статьи Echo AI",
  ai: "ответы нейросетей",
  start_yandex: "сравнение с началом работы",
  start_google: "сравнение с началом работы",
};
/** Что не собралось по нашей ошибке, словами; о служебных частях клиенту не пишем. */
export function failedText(failed: string[]): string | null {
  const names = [...new Set(failed.flatMap((f) => (FAILED[f] ? [FAILED[f]] : [])))];
  return names.length ? `Не удалось собрать: ${names.join(", ")}. Это сбой на нашей стороне, а не ноль.` : null;
}

/** Оговорка Метрики на сервере ссылается на «Здоровье сайта», а его видит только команда. */
export const noteFor = (n: { code: string; text: string }, team: boolean): string =>
  !team && n.code === "metrika" ? "Метрика: визиты без роботов; числа последних 7 дней Метрика еще может уточнить." : n.text;
