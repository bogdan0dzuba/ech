// Главная: экран владельца бизнеса (решение 134, docs/SERVICE-CABINET.md, B14.11). Чистые функции, каждый случай проверяется тестом.
// Правила чисел (AGENTS.md, «Честность» и «Отчеты клиентам»): null = «нет данных», не ноль; Яндекс и Google не складываются;
// изменение «с начала работы» это наблюдение без контрольного сравнения, нашим результатом не называется.
import type { AiResults, MetricChange, MetricDaySource, MetricPeriod, MetricPeriods, PackageView, PublishedResults, StrategyState } from "./api/types";
import type { SetupStep } from "./setup";
import type { ChartPoint } from "./ui/LineChart";
import { reasonText } from "./screens/siteHealth";
import { systemTitle } from "./screens/aiVisibility";
import { pctAllowed, smallBase, smallBaseText } from "./change";

// ---------- запуск ----------

/** Обязательные шаги, которые еще держат карточку запуска: не сделаны, требуют действия или без данных. */
export function openRequired(steps: SetupStep[]): SetupStep[] {
  return steps.filter((s) => !s.optional && s.state !== "done" && s.state !== "skipped" && s.state !== "not_offered");
}

/**
 * Как показать запуск: card (большая карточка со шагами), line (одна строка «Подключения: ...»), loading (ответы еще идут).
 * Известное «не сделано» показываем сразу; пока идут ответы (бриф, доступ, блог), не решаем, иначе карточка мигнет и свернется.
 * Шаги по желанию большую карточку не держат.
 */
export function launchMode(steps: SetupStep[], pending: boolean): "card" | "line" | "loading" {
  const open = openRequired(steps);
  if (open.some((s) => s.state === "todo" || s.state === "attention")) return "card";
  if (pending) return "loading";
  return open.length > 0 ? "card" : "line";
}

/** «Запуск: выполнено N из M»: все шаги, которые сервер предлагает (недоступные не считаются). */
export function launchProgress(steps: SetupStep[]): { done: number; total: number } {
  const shown = steps.filter((s) => s.state !== "not_offered");
  return { done: shown.filter((s) => s.state === "done").length, total: shown.length };
}

/** Адрес сайта без схемы для подзаголовка: «ventprom.example». */
export function siteHost(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    return new URL(/^https?:\/\//i.test(url) ? url : `https://${url}`).host || url;
  } catch {
    return url;
  }
}

// ---------- числа ----------

const nf = (n: number) => n.toLocaleString("ru-RU", { maximumFractionDigits: 1 });

/** Число или «нет данных». null и не число это не ноль. */
export function valueText(v: number | null | undefined): string {
  return v === null || v === undefined || !Number.isFinite(v) ? "нет данных" : nf(v);
}

/** Со знаком: «+12,5», «−3», «0». */
export function signed(v: number): string {
  if (v > 0) return `+${nf(v)}`;
  if (v < 0) return `−${nf(Math.abs(v))}`;
  return "0";
}

export const PERIOD_LABEL: Record<MetricPeriod, string> = { "28": "28 дней", "90": "90 дней", start: "С начала работы" };
const AGAINST: Record<MetricPeriod, string> = { "28": "к прошлым 28 дням", "90": "к прошлым 90 дням", start: "к исходному срезу до начала работы" };

const BEFORE: Record<MetricPeriod, string> = { "28": "за прошлые 28 дней", "90": "за прошлые 90 дней", start: "в исходном срезе" };

const COMPARE_REASON: Record<string, string> = {
  no_previous_period: "сравнения нет: за прошлый такой же период данных нет",
  no_baseline: "сравнения нет: точка до начала работы не снята",
};

/** Изменение к прошлому периоду: проценты со знаком, иначе разница. Сравнения нет: причина словами, не ноль. */
export function changeText(
  p: Pick<MetricPeriods, "period" | "changes" | "compare_reason"> & Partial<Pick<MetricPeriods, "current" | "previous">> & { source?: string },
  key: string,
): string {
  const c: MetricChange | undefined = p.changes?.[key];
  const prev = p.previous?.values?.[key];
  // решение 163, п. 3: процент только при базе не меньше MIN_BASE, иначе «было, стало»
  if (c && smallBase(key, prev)) return smallBaseText(prev, p.current?.values?.[key], nf, BEFORE[p.period]);
  if (c && c.pct !== null && pctAllowed(key, prev)) return `${signed(c.pct)}% ${AGAINST[p.period]}`;
  if (c && c.delta !== null) return `${signed(c.delta)} ${AGAINST[p.period]}`;
  if (p.compare_reason === "no_baseline" && p.source?.startsWith("google")) return "сравнения нет: для Google исходного среза нет, в него входят только Яндекс и Метрика";
  if (p.compare_reason && COMPARE_REASON[p.compare_reason]) return COMPARE_REASON[p.compare_reason];
  return "сравнения нет: нет данных за прошлый период";
}

/** Короткая причина, почему у плитки нет числа. Остальное берется из текстов «Здоровья сайта». */
const SHORT_REASON: Record<string, string> = {
  google_not_connected: "Google не подключен",
  not_collected_yet: "Числа появятся после первого сбора",
  first_collect: "Собираем первые числа, несколько минут",
  start_unknown: "Дата начала работы не назначена",
  too_early: "Меньше 28 дней с начала работы",
  start_before_history: "Начало работы раньше собранной истории: средний месяц не посчитать",
  incomplete_period: "За этот период чисел нет",
  metrika_no_visits: "Метрика пока не зафиксировала визитов",
  google_no_rows: "Google пока не вернул данных",
  support_hidden: "Числа Google скрыты в режиме поддержки",
  site_missing: "Адрес сайта не указан",
  google_scope_not_granted: "Доступ к Search Console не выдан",
  gsc_not_selected: "Не выбран сайт в Search Console",
  host_not_selected: "Не выбран сайт в Вебмастере",
  counter_not_selected: "Не выбран счетчик Метрики",
};

/** Нужна ли ссылка на «Подключения» рядом с причиной. */
const CONNECT_REASONS = ["google_not_connected", "site_missing", "google_scope_not_granted", "gsc_not_selected", "host_not_selected", "counter_not_selected"];

/** Причина без чисел словами и ссылка, если исправляется на «Подключениях». */
export function periodReason(p: Pick<MetricPeriods, "status" | "reason" | "source">): { text: string; link: string | null } {
  const google = p.source.startsWith("google_");
  const link = p.status === "not_connected" || p.status === "action_required" || CONNECT_REASONS.includes(p.reason ?? "") ? (google ? "/connect?step=google" : "/connect") : null;
  // отказ в доступе это ответ сервиса, а не молчание (у Лиды Вебмастер 403 при подтвержденном сайте, решение 805)
  if (p.status === "error" && p.reason === "forbidden") return { text: "Нет доступа к данным", link: google ? "/connect?step=google" : "/connect" };
  if (p.status === "error") return { text: "Источник не ответил", link: null };
  if (p.status === "not_connected") return { text: google ? "Google не подключен" : "Яндекс не подключен", link };
  if (p.reason && SHORT_REASON[p.reason]) return { text: SHORT_REASON[p.reason], link };
  const long = reasonText({ status: p.status, reason: p.reason, key: p.source });
  return { text: long ?? "Нет данных", link };
}

/**
 * Причина внутри фразы («Google: линии нет, <причина>.»): первая буква строчная, кроме причин, которые начинаются с
 * названия системы или сервиса (Google, Search Console, Яндекс, Вебмастер, Метрика): «google не подключен» неверно (#760).
 */
export function reasonInline(text: string): string {
  const t = text.replace(/\.$/, ""); // точку в конце ставит фраза («...Подключения»..» было ошибкой)
  const first = t.split(/[\s.,:]/, 1)[0];
  if (/^[A-Z]/.test(first) || /^(Яндекс|Вебмастер|Метрик)/.test(first)) return t;
  return t.charAt(0).toLowerCase() + t.slice(1);
}

/** Даты окна коротко: «17.11 – 14.12», год только если окно переходит через год. */
export function rangeText(from: string, to: string): string {
  const d = (iso: string, year: boolean) => (/^\d{4}-\d{2}-\d{2}/.test(iso) ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}${year ? `.${iso.slice(0, 4)}` : ""}` : iso);
  const cross = from.slice(0, 4) !== to.slice(0, 4);
  return `${d(from, cross)} – ${d(to, cross)}`;
}

/** Плитки блока «Результаты продвижения». Яндекс и Google отдельно, визиты подписаны как все источники. */
export interface TileDef {
  id: string;
  source: MetricDaySource;
  key: string;
  label: string;
  sub?: string;
  google?: boolean;
}
export const TILES: TileDef[] = [
  { id: "ya_clicks", source: "search", key: "clicks", label: "Переходы из Яндекса" },
  { id: "g_clicks", source: "google_search", key: "clicks", label: "Переходы из Google", google: true },
  { id: "ya_shows", source: "search", key: "impressions", label: "Показы в Яндексе" },
  { id: "g_shows", source: "google_search", key: "impressions", label: "Показы в Google", google: true },
  { id: "visits", source: "goals", key: "visits_no_robots", label: "Визиты без роботов", sub: "все источники, не только поиск" },
  { id: "leads", source: "goals", key: "leads", label: "Заявки", sub: "цели, отмеченные заявками" },
];

export type TileView =
  | { kind: "value"; value: string; known: boolean; change: string | null; caption: string }
  | { kind: "reason"; text: string; link: string | null };

/** Что показать в плитке по ответу источника. Число только при status ok; null = «нет данных». */
export function tileView(p: MetricPeriods, key: string): TileView {
  if (p.status !== "ok" || !p.current) return { kind: "reason", ...periodReason(p) };
  const v = p.current.values[key];
  const known = v !== null && v !== undefined && Number.isFinite(v);
  const range = rangeText(p.current.from, p.current.to);
  return {
    kind: "value",
    value: valueText(v),
    known,
    change: known ? changeText(p, key) : null,
    caption: p.period === "start" ? `${p.origin}, в среднем за месяц (${range})` : `${p.origin}, ${range}`,
  };
}

// ---------- график ----------

/** Точки одного показателя ряда: день без сбора или битое число = null (линия рвется), не ноль. */
/** Точки ряда по дням периода (Issue #808): день без чисел (пустой, не собран) = null, а не ноль. */
export function dayPoints(p: MetricPeriods, key: string): ChartPoint[] {
  return (p.days ?? []).map((d) => {
    const v = d.state === "ok" ? d.values?.[key] : null;
    return { x: d.day, y: typeof v === "number" && Number.isFinite(v) ? v : null };
  });
}

/** Ряды на одну ось дат: объединение дней, недостающий день = null. */
export function alignPoints(list: ChartPoint[][]): ChartPoint[][] {
  const days = [...new Set(list.flatMap((pts) => pts.map((p) => p.x)))].sort();
  return list.map((pts) => {
    const by = new Map(pts.map((p) => [p.x, p.y]));
    return days.map((x) => ({ x, y: by.get(x) ?? null }));
  });
}

/** Ряд годен для линии: хотя бы один день периода с числом (итога периода при этом может не быть: не все дни есть). */
export const daysUsable = (p: MetricPeriods, key: string): boolean => dayPoints(p, key).some((x) => x.y !== null);

// ---------- статьи ----------

export interface TopArticle {
  id: string;
  title: string;
  url: string;
  clicks: number;
  impressions: number | null;
  from: string;
  to: string;
}

const pathOf = (url: string) => {
  try {
    const u = new URL(url);
    return decodeURIComponent(u.pathname) || url;
  } catch {
    return url;
  }
};

/**
 * До n статей с наибольшими кликами Google за первые 28 дней после выхода (Search Console). Только отрезки ok с числом:
 * «рано судить», «ждем данных» и «нет данных» в список не попадают и нулем не считаются.
 */
export function topArticles(r: PublishedResults, titles: Map<string, string>, n = 5): TopArticle[] {
  return r.items
    .filter((i) => i.windows.after28?.status === "ok" && typeof i.windows.after28.clicks === "number")
    .map((i) => ({
      id: i.article_id,
      title: titles.get(i.article_id) ?? pathOf(i.url),
      url: i.url,
      clicks: i.windows.after28.clicks as number,
      impressions: i.windows.after28.impressions,
      from: i.windows.after28.from,
      to: i.windows.after28.to,
    }))
    .sort((a, b) => b.clicks - a.clicks || a.title.localeCompare(b.title, "ru"))
    .slice(0, n);
}

// ---------- пакет ----------

/** Доля вышедшего в месяце для полосы: 0..1; null у месяца без счетчика (еще не начался). */
export function monthFill(m: { due: number | null; published: number | null }): number | null {
  if (m.published === null || m.due === null) return null;
  if (m.due <= 0) return m.published > 0 ? 1 : 0;
  return Math.max(0, Math.min(1, m.published / m.due));
}

/** «Вышло X из Y статей» за весь срок; null, пока счет не ведется (пакет не начался или не назначен). */
export function packageDone(v: PackageView): { published: number; obligation: number } | null {
  const t = v.totals;
  if (!v.package || !t || t.published === null) return null;
  return { published: t.published, obligation: t.obligation };
}

// ---------- план ----------

export type PlanSummary =
  | { kind: "none"; reason: string | null }
  | { kind: "ok"; topics: number; approved: boolean; approvedAt: string | null; stale: boolean };

export function planSummary(s: StrategyState): PlanSummary {
  const st = s.strategy;
  if (!st) return { kind: "none", reason: null };
  const mp = st.result.month_plan;
  if (mp.status !== "ok") return { kind: "none", reason: mp.reason };
  const keys = new Set(st.result.topics.map((t) => t.key));
  return { kind: "ok", topics: mp.topics.filter((k) => keys.has(k)).length, approved: st.approved, approvedAt: st.approved_at, stale: s.stale.length > 0 };
}

// ---------- нейросети ----------

export interface AiSystemLine {
  system: string;
  title: string;
  mentioned: number;
  total: number;
  date: string;
}
export type AiSummary =
  | { kind: "none" }
  | { kind: "no_conclusion"; date: string }
  | { kind: "ok"; rows: AiSystemLine[] };

/**
 * «Упомянули сайт»: по каждой системе отдельно, со своей датой замера. Только ответы с поиском (kind search): знания
 * модели без поиска с ответами с поиском не складываем, у них другой смысл и свое расписание. Только системы, у
 * последнего замера которых есть вывод, только общие вопросы о нише (в вопросах о компании название звучит само)
 * и только полные ответы.
 */
export function aiSummary(r: AiResults): AiSummary {
  if (r.panel_version === null) return { kind: "none" };
  const last = r.systems.filter((s) => s.kind === "search").map((s) => ({ s, run: s.history[0] })).filter((x) => x.run);
  if (last.length === 0) return { kind: "none" };
  const rows: AiSystemLine[] = [];
  for (const { s, run } of last) {
    if (!run.conclusion) continue;
    let mentioned = 0;
    let total = 0;
    for (const q of r.questions) {
      if (q.kind !== "general") continue;
      for (const a of q.answers) {
        if (a.system !== s.system || a.kind !== "search" || a.mentioned === null) continue;
        total += 1;
        if (a.mentioned) mentioned += 1;
      }
    }
    if (total > 0) rows.push({ system: s.system, title: systemTitle(s), mentioned, total, date: run.measured_on });
  }
  if (rows.length === 0) return { kind: "no_conclusion", date: last.map((x) => x.run.measured_on).sort().at(-1) ?? "" };
  return { kind: "ok", rows };
}
