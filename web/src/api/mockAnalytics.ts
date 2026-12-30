/**
 * Демо-данные Главной и Аналитики: числа за период, ряд по дням, визиты по источникам. Числа выдуманы и детерминированы
 * (одинаковы при каждой загрузке), чтобы экраны и тесты видели одно и то же. Правила те же, что у сервера: нет данных
 * = null, а не ноль; Google отдельно от Яндекса и только при подключенном Google.
 */
import type { AnalyticsPeriod, ArticlesAi, ArticlesContribution, ChartMarkers, Connection, ContributionBlock, DateRange, FreshNumbers, FreshSource, InsightChange, Insights, MetricBaseline, MetricDay, MetricDaySource, MetricPeriods, MetricScope, MetricScopeInfo, MetricSeries, MetricWindow, PageGroup, Site, SitePageRow, SitePages, TrafficLine, TrafficSources } from "./types";
import type { MockScenario } from "./mock";
import { ApiRequestError } from "./types";
import { GA4_SCOPE, GSC_SCOPE } from "../google";

const TITLES: Record<string, { title: string; origin: string; metrics: { key: string; label: string; unit: string }[] }> = {
  search: {
    title: "Показы и клики в Яндексе",
    origin: "Яндекс Вебмастер",
    metrics: [
      { key: "impressions", label: "Показы", unit: "шт." },
      { key: "clicks", label: "Клики", unit: "шт." },
      { key: "avg_position", label: "Средняя позиция по данным Вебмастера", unit: "" },
    ],
  },
  goals: {
    title: "Цели и визиты",
    origin: "Яндекс Метрика",
    metrics: [
      { key: "visits_no_robots", label: "Визиты на сайт без роботов (все источники трафика)", unit: "шт." },
      { key: "visits", label: "Все визиты на сайт без фильтра роботов (все источники трафика)", unit: "шт." },
      { key: "leads", label: "Заявки (достижения целей, отмеченных заявками)", unit: "шт." },
    ],
  },
  google_search: {
    title: "Показы и клики в Google",
    origin: "Google Search Console",
    metrics: [
      { key: "impressions", label: "Показы", unit: "шт." },
      { key: "clicks", label: "Клики", unit: "шт." },
      { key: "ctr", label: "CTR (доля кликов от показов)", unit: "%" },
      { key: "avg_position", label: "Средняя позиция по данным Search Console", unit: "" },
    ],
  },
  google_genai: {
    title: "Показы и клики в генеративном поиске Google",
    origin: "Google Search Console, генеративный поиск",
    metrics: [
      { key: "impressions", label: "Показы", unit: "шт." },
      { key: "clicks", label: "Клики", unit: "шт." },
    ],
  },
  google_traffic: {
    title: "Визиты по данным Google Analytics 4",
    origin: "Google Analytics 4",
    metrics: [
      { key: "sessions", label: "Сеансы", unit: "шт." },
      { key: "users", label: "Пользователи", unit: "шт." },
    ],
  },
  indexing: {
    title: "Индексация статей",
    origin: "Яндекс Вебмастер",
    metrics: [
      { key: "articles_published", label: "Статей опубликовано", unit: "шт." },
      { key: "articles_in_search", label: "Из них в поиске", unit: "шт." },
      { key: "articles_not_in_search_14d", label: "Не в поиске дольше 14 дней", unit: "шт." },
      { key: "pages_in_search", label: "Страниц сайта в поиске", unit: "шт." },
    ],
  },
};

/** Число одного дня (детерминированно): медленный рост и недельная волна. */
function daily(source: string, key: string, dayIndex: number): number {
  const base: Record<string, number> = {
    "search:impressions": 420,
    "search:clicks": 14,
    "google_search:impressions": 260,
    "google_search:clicks": 9,
    "google_genai:impressions": 18,
    "google_genai:clicks": 1,
    "google_traffic:sessions": 21,
    "goals:visits_no_robots": 38,
    "goals:visits": 44,
    "goals:leads": 1,
  };
  const b = base[`${source}:${key}`] ?? 0;
  const growth = 1 + dayIndex / 400;
  const wave = 1 + 0.18 * Math.sin((dayIndex * 2 * Math.PI) / 7);
  const v = b * growth * wave;
  return key === "leads" ? (dayIndex % 3 === 0 ? 1 : 0) + (dayIndex % 11 === 0 ? 1 : 0) : Math.round(v);
}

const DAY_MS = 86_400_000;
const iso = (d: Date) => d.toISOString().slice(0, 10);
/** Последний собранный день: вчера по Москве (как у сервера, сбор раз в сутки). */
function lastDay(): Date {
  const now = new Date(Date.now() + 3 * 3_600_000);
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()) - DAY_MS);
}
/** Индекс дня от начала демо-истории (200 дней назад). */
const START_BACK = 200;

function windowSum(source: MetricDaySource, endIndex: number, length: number): Record<string, number | null> {
  const meta = TITLES[source];
  const out: Record<string, number | null> = {};
  for (const m of meta.metrics) {
    if (m.key === "avg_position") {
      out[m.key] = source === "search" ? 11.4 - endIndex / 100 : 17.2 - endIndex / 120;
      out[m.key] = Math.round((out[m.key] as number) * 100) / 100;
      continue;
    }
    if (m.key === "users" || m.key === "ctr") {
      out[m.key] = null;
      continue;
    }
    let s = 0;
    for (let i = endIndex - length + 1; i <= endIndex; i++) s += daily(source, m.key, i);
    out[m.key] = s;
  }
  if (source === "google_search") {
    const shows = out.impressions ?? 0;
    out.ctr = shows ? Math.round(((out.clicks ?? 0) * 10000) / shows) / 100 : null;
  }
  return out;
}

function changes(source: string, cur: MetricWindow, prev: MetricWindow) {
  const out: Record<string, { delta: number | null; pct: number | null }> = {};
  for (const m of TITLES[source].metrics) {
    const a = cur.values[m.key];
    const b = prev.values[m.key];
    if (a == null || b == null) {
      out[m.key] = { delta: null, pct: null };
      continue;
    }
    const integer = m.key !== "avg_position" && m.key !== "ctr";
    out[m.key] = { delta: integer ? a - b : Math.round((a - b) * 100) / 100, pct: integer && b > 0 ? Math.round(((a - b) * 1000) / b) / 10 : null };
  }
  return out;
}

export interface MockAnalyticsState {
  scenario: MockScenario;
  site: Site | null;
  connection: Connection["status"];
  google: Connection | null;
  /** support: режим поддержки, числа Google скрыты (решение 110). */
  support?: boolean;
}

/** Закрыто ли (как site_health.gate): статус и причина или null, если числа можно показывать. */
function gate(st: MockAnalyticsState, source: string): { status: MetricPeriods["status"]; reason: string } | null {
  if (!st.site) return { status: "no_data", reason: "site_missing" };
  const google = source.startsWith("google_");
  if (google) {
    const g = st.google;
    if (!g || g.status === "revoked" || g.status === "not_connected") return { status: "no_data", reason: "google_not_connected" };
    if (g.status === "action_required") return { status: "action_required", reason: `google_${g.reason ?? "unknown"}` };
    const scope = source === "google_traffic" ? GA4_SCOPE : GSC_SCOPE;
    if (!g.scopes.includes(scope)) return { status: "no_data", reason: "google_scope_not_granted" };
  } else if (st.connection === "revoked") return { status: "not_connected", reason: "yandex_revoked" };
  if (st.scenario === "expired" && !google) return { status: "action_required", reason: "refresh_rejected" };
  if (st.scenario === "fresh" || st.scenario === "empty") return { status: "no_data", reason: "not_collected_yet" };
  if (st.scenario === "failing") return { status: "error", reason: "yandex_unavailable" };
  if (google && st.support) return { status: "no_data", reason: "support_hidden" };
  return null;
}

/** Ряд графика за период (Issue #808): числа каждого дня, как у сервера; позиция и CTR дня, пользователи GA4 дня. */
function demoDays(source: MetricDaySource, from: string, endIndex: number, length: number): MetricDay[] {
  const start = new Date(`${from}T00:00:00Z`).getTime();
  return Array.from({ length }, (_, i) => {
    const values = windowSum(source, endIndex - length + 1 + i, 1);
    if ("users" in values) values.users = null;
    return { day: iso(new Date(start + i * DAY_MS)), state: "ok" as const, values };
  });
}

/** Индекс дня даты YYYY-MM-DD в демо-истории (последний собранный день = START_BACK). */
function dayIndex(day: string): number {
  return START_BACK - Math.round((lastDay().getTime() - Date.parse(`${day}T00:00:00Z`)) / DAY_MS);
}

const SCOPE_TEXT: Record<string, string> = {
  other_basis: "Для остальных страниц это число не считается: у сайта и у статей оно считается по-разному.",
  monitoring_not_enabled: "Показы и клики Яндекса по адресам статей пока не собираются.",
  custom_range: "Для своего диапазона дат числа по группам материалов не собираются: доступны 28 дней, 90 дней и период с начала работы.",
  no_page_split: "Этот показатель по страницам сайта не собирается, поэтому для выбранной группы его нет.",
};

/** Ответ под фильтром групп, как analytics_scope.apply_scope: чисел всего сайта нет, неподдерживаемое сказано явно. */
function demoScoped(st: MockAnalyticsState, body: MetricPeriods, source: MetricDaySource, period: AnalyticsPeriod, scope: Exclude<MetricScope, "all">): MetricPeriods {
  const info: MetricScopeInfo = { key: scope, supported: true, reason: null, text: null, basis: null, unsupported_metrics: [] };
  const out: MetricPeriods = { ...body, status: "no_data", reason: null, metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null, days: [], previous_days: [], baseline: null, scope: info };
  const unsupported = (reason: string): MetricPeriods => ({ ...out, reason: "scope_unsupported", scope: { ...info, supported: false, reason, text: SCOPE_TEXT[reason] ?? null } });
  const empty = (reason: string): MetricPeriods => ({ ...out, reason, scope: { ...info, reason, text: SCOPE_TEXT[reason] ?? null } });
  if (source === "google_genai" || source === "google_traffic") return unsupported("no_page_split");
  // Яндекс по адресам статей: флаг сбора выключен (решение 154), как на рабочем сервере сейчас
  if (source === "search") return scope === "rest" ? unsupported("other_basis") : empty("monitoring_not_enabled");
  if (period === "custom") return unsupported("custom_range");
  const closed = gate(st, source);
  if (closed) return { ...out, ...closed };
  const c = demoContribution({ ...st, support: false }, period);
  const b = source === "google_search" ? c.google_search : c.metrika;
  if (!b || b.status !== "ok") return empty(b?.reason ?? c.reason ?? "not_collected_yet");
  const part = (k: string) => (scope === "echo" ? b.values[k] ?? null : b.site[k] != null && b.values[k] != null ? (b.site[k] as number) - (b.values[k] as number) : null);
  const values: Record<string, number | null> = source === "google_search"
    ? scope === "echo" ? { impressions: part("impressions"), clicks: part("clicks") } : { clicks: part("clicks") }
    : { visits_organic: part("visits"), leads: part("leads") };
  return { ...out, status: "ok", current: { from: b.from!, to: b.to!, days: Math.round((Date.parse(b.to!) - Date.parse(b.from!)) / DAY_MS) + 1, values }, compare_reason: "no_previous_snapshot", scope: { ...info, basis: source === "google_search" ? "search_console_by_page" : "metrika_search_visits" } };
}

/** Сравнение с исходным срезом (analytics_scope.baseline_block): средний месяц периода против среза до начала работы. */
function demoBaseline(source: MetricDaySource, cur: MetricWindow, base: MetricWindow | null): MetricBaseline {
  const out: MetricBaseline = { status: "no_data", reason: null, from: null, to: null, values: null, current: null, changes: null };
  if (source !== "search" && source !== "goals") return { ...out, reason: "no_baseline_source" };
  if (cur.days < 28) return { ...out, reason: "too_short" };
  if (!base) return { ...out, reason: "no_baseline" };
  const month: MetricWindow = { ...cur, values: Object.fromEntries(Object.entries(cur.values).map(([k, v]) => [k, v == null || k === "avg_position" || k === "ctr" ? v : Math.round((v * 30) / cur.days)])) };
  return { status: "ok", reason: null, from: base.from, to: base.to, values: base.values, current: month.values, changes: changes(source, month, base) };
}

export function demoPeriods(st: MockAnalyticsState, source: MetricDaySource, period: AnalyticsPeriod, opts: { range?: DateRange; scope?: MetricScope } = {}): MetricPeriods {
  const meta = TITLES[source];
  const body: MetricPeriods = {
    source, title: meta.title, origin: meta.origin, period, status: "no_data", reason: null, metrics: meta.metrics,
    current: null, previous: null, changes: null, compare_reason: null, no_control: null, days: [], previous_days: [],
  };
  if (opts.scope && opts.scope !== "all") return demoScoped(st, body, source, period, opts.scope);
  const closed = gate(st, source);
  if (closed) return { ...body, ...closed };
  const last = lastDay();
  const win = (end: number, len: number): MetricWindow => ({
    from: iso(new Date(last.getTime() - (START_BACK - end + len - 1) * DAY_MS)),
    to: iso(new Date(last.getTime() - (START_BACK - end) * DAY_MS)),
    days: len,
    values: windowSum(source, end, len),
  });
  // исходный срез: 28 дней до начала работы (120 дней назад), на средний месяц; есть только у Яндекса и Метрики
  const startLen = 120;
  const baseWin = (): MetricWindow => {
    const base = win(START_BACK - startLen, 28);
    for (const k of Object.keys(base.values)) {
      const v = base.values[k];
      if (v != null && k !== "avg_position" && k !== "ctr") base.values[k] = Math.round((v * 30) / 28 * 0.7);
    }
    return base;
  };
  const hasBase = source === "search" || source === "goals";
  if (period === "start") {
    const cur = win(START_BACK, startLen);
    for (const k of Object.keys(cur.values)) {
      const v = cur.values[k];
      if (v != null && k !== "avg_position" && k !== "ctr") cur.values[k] = Math.round((v * 30) / startLen);
    }
    const scaled: MetricWindow = { ...cur, scale: "month", days_missing: 0, days_empty: 0, days_backfilled: 30 };
    body.days = demoDays(source, cur.from, START_BACK, startLen);
    if (!hasBase) return { ...body, status: "ok", current: scaled, compare_reason: "no_baseline", no_control: true, baseline: demoBaseline(source, scaled, null) };
    const base = baseWin();
    return { ...body, status: "ok", current: scaled, previous: base, changes: changes(source, scaled, base), no_control: true, baseline: { status: "ok", reason: null, from: base.from, to: base.to, values: base.values, current: scaled.values, changes: changes(source, scaled, base) } };
  }
  let n: number;
  let end: number;
  if (period === "custom") {
    if (!opts.range) throw new ApiRequestError("bad_range", 422);
    end = dayIndex(opts.range.to);
    n = dayIndex(opts.range.to) - dayIndex(opts.range.from) + 1;
    if (n < 1 || n > 366 || end > START_BACK + 1) throw new ApiRequestError(n > 366 ? "range_too_long" : "bad_range", 422);
    // дни раньше демо-истории или еще не собранные: итога нет (incomplete_period), дни пропуском, не нулем
    if (end - n + 1 < 1 || end > START_BACK) {
      const from = opts.range.from;
      const days: MetricDay[] = Array.from({ length: n }, (_, i) => {
        const idx = end - n + 1 + i;
        const day = iso(new Date(Date.parse(`${from}T00:00:00Z`) + i * DAY_MS));
        return idx < 1 || idx > START_BACK ? { day, state: "missing" as const, values: null } : demoDays(source, day, idx, 1)[0];
      });
      return { ...body, status: "no_data", reason: "incomplete_period", days, baseline: null };
    }
  } else {
    n = period === "90" ? 90 : 28;
    end = START_BACK;
  }
  const cur = { ...win(end, n), days_missing: 0, days_empty: 0, days_backfilled: n === 90 ? 40 : 0 };
  const prevOk = end - 2 * n + 1 >= 1;
  const prev = prevOk ? win(end - n, n) : null;
  const curStart = end - n + 1;
  const base = hasBase && curStart >= START_BACK - startLen ? baseWin() : null;
  const bl = hasBase && !base ? { status: "no_data" as const, reason: "before_baseline", from: null, to: null, values: null, current: null, changes: null } : demoBaseline(source, cur, base);
  return {
    ...body, status: "ok", current: cur, previous: prev, changes: prev ? changes(source, cur, prev) : null, compare_reason: prev ? null : "no_previous_period",
    days: demoDays(source, cur.from, end, n), previous_days: prev ? demoDays(source, prev.from, end - n, n) : [], baseline: bl,
  };
}

/** Отметки графика (GET /api/site/health/markers): выход статей и одна проверенная правка заголовка. */
export function demoMarkers(st: MockAnalyticsState, period: AnalyticsPeriod, range?: DateRange): ChartMarkers {
  const last = lastDay();
  const body: ChartMarkers = { status: "ok", reason: null, from: null, to: null, markers: [], truncated: false };
  if (!st.site || st.scenario === "fresh" || st.scenario === "empty") return body;
  const n = period === "90" ? 90 : period === "start" ? 120 : 28;
  const from = period === "custom" && range ? range.from : iso(new Date(last.getTime() - (n - 1) * DAY_MS));
  const to = period === "custom" && range ? range.to : iso(last);
  const titles = ["Сколько стоит ремонт кухни под ключ", "Как выбрать подрядчика: чек-лист", "Сроки ремонта ванной по этапам", "Смета на ремонт: образец", "Ошибки при приемке ремонта"];
  const all: ChartMarkers["markers"] = titles.map((title, i) => ({
    kind: "publication", day: iso(new Date(last.getTime() - (20 + i * 9) * DAY_MS)), title, url: `https://example.ru/blog/statya-${i + 1}`, article_id: `demo-art-${i + 1}`, field: null,
  }));
  all.push({ kind: "optimization", day: iso(new Date(last.getTime() - 12 * DAY_MS)), title: titles[1], url: "https://example.ru/blog/statya-2", article_id: "demo-art-2", field: "title" });
  return { ...body, from, to, markers: all.filter((m) => m.day >= from && m.day <= to).sort((a, b) => (a.day < b.day ? -1 : 1)) };
}

export function demoSeries(st: MockAnalyticsState, source: string, weeks: number): MetricSeries {
  const meta = TITLES[source];
  if (!meta) throw new ApiRequestError("unknown_source", 422);
  const last = new Date(lastDay().getTime() + DAY_MS);
  const days = weeks * 7;
  const first = new Date(last.getTime() - (days - 1) * DAY_MS);
  const empty = (i: number) => ({ day: iso(new Date(first.getTime() + i * DAY_MS)), values: null, period: null, fetched_at: null, origin: null });
  const body: MetricSeries = {
    source, title: meta.title, origin: meta.origin, status: "no_data", reason: null, kind: source === "indexing" ? "snapshot" : "window", weeks,
    from: iso(first), to: iso(last), metrics: meta.metrics, points: Array.from({ length: days }, (_, i) => empty(i)),
  };
  const closed = gate(st, source);
  if (closed) return { ...body, ...closed };
  body.status = "ok";
  body.points = body.points.map((p, i) => {
    const endIndex = START_BACK - (days - 1 - i) - 1;
    // пропуски сбора: два дня без точки (линия графика рвется), последний день еще не собран
    if (i === days - 1 || i === Math.floor(days * 0.6) || i === Math.floor(days * 0.6) + 1) return p;
    if (source === "indexing") {
      const pages_in_search = 280 + Math.floor(i / 3);
      // до первого сбора: дни из истории Вебмастера (Issue #940), по статьям чисел нет
      if (i < Math.floor(days * 0.3)) return { ...p, values: { pages_in_search }, fetched_at: `${iso(new Date())}T03:00:00Z`, origin: "backfilled" };
      const published = 10 + Math.floor(i / 9);
      return { ...p, values: { articles_published: published, articles_in_search: published - 2, articles_not_in_search_14d: 1, pages_in_search }, fetched_at: `${p.day}T03:00:00Z`, origin: "observed" };
    }
    if (source === "google_traffic") {
      return { ...p, values: { sessions: windowSum("google_traffic", endIndex, 28).sessions ?? null }, fetched_at: `${p.day}T03:00:00Z`, origin: "observed" };
    }
    const values = windowSum(source as MetricDaySource, endIndex, 28);
    const to = new Date(new Date(`${p.day}T00:00:00Z`).getTime() - DAY_MS);
    return { ...p, values, period: { from: iso(new Date(to.getTime() - 27 * DAY_MS)), to: iso(to) }, fetched_at: `${p.day}T03:00:00Z`, origin: "observed" };
  });
  return body;
}

const TRAFFIC_ROWS: [string, string, number, number][] = [
  ["search_yandex", "Поиск Яндекса", 410, 9],
  ["search_google", "Поиск Google", 230, 5],
  ["search_other", "Другие поисковые системы", 12, 0],
  ["ai", "Нейросети (переход по ссылке из ответа)", 9, 1],
  ["ads", "Реклама", 180, 6],
  ["direct", "Прямые заходы", 260, 4],
  ["links", "Ссылки и соцсети", 75, 1],
  ["other", "Прочее (рассылки, внутренние переходы, не определено)", 30, 0],
];
const AI_ROWS: [string, string, number][] = [
  ["chatgpt", "ChatGPT", 5],
  ["perplexity", "Perplexity", 2],
  ["alice", "Алиса (отдельное приложение)", 1],
  ["deepseek", "DeepSeek", 1],
];

export function demoTrafficSources(st: MockAnalyticsState, win: 28 | 90, opts: { range?: DateRange; source?: "all" | "yandex" | "google" } = {}): TrafficSources {
  const days = opts.range ? dayIndex(opts.range.to) - dayIndex(opts.range.from) + 1 : win;
  const engine = opts.source ?? "all";
  const body: TrafficSources = {
    status: "no_data", reason: null, days, engine, period: null, previous_period: null, previous_reason: null, data_from: null, fetched_at: null,
    leads: null, leads_text: null, rows: [], ai: [], total: null,
    notes: ["Заявка считается один раз, по источнику визита, в котором она случилась.", "Только цели, отмеченные как заявки."],
  };
  const closed = gate(st, "goals");
  if (closed) return { ...body, ...closed };
  const k = days / 28;
  const line = (key: string, label: string, v: number, l: number | null): TrafficLine => {
    const visits = Math.round(v * k);
    const leads = l === null ? null : Math.round(l * k);
    const pv = Math.round(visits * 0.86);
    const pl = leads === null ? null : Math.max(0, leads - 1);
    const ch = (a: number | null, b: number | null) => (a === null || b === null ? { delta: null, pct: null } : { delta: a - b, pct: b > 0 ? Math.round(((a - b) * 1000) / b) / 10 : null });
    return { key, label, visits, leads, previous: { visits: pv, leads: pl }, change: { visits: ch(visits, pv), leads: ch(leads, pl) } };
  };
  const last = opts.range ? new Date(`${opts.range.to}T00:00:00Z`) : lastDay();
  // окно со днями, которых нет в собранных: incomplete_window без чисел, не частичная сумма (как у сервера)
  if (opts.range && (dayIndex(opts.range.to) > START_BACK || dayIndex(opts.range.from) < 1)) return { ...body, reason: "incomplete_window" };
  const first = new Date(last.getTime() - (days - 1) * DAY_MS);
  const prevLast = new Date(first.getTime() - DAY_MS);
  const rows = TRAFFIC_ROWS.map(([key, label, v, l]) => line(key, label, v, l));
  const totalV = TRAFFIC_ROWS.reduce((s, r) => s + r[2], 0);
  const totalL = TRAFFIC_ROWS.reduce((s, r) => s + r[3], 0);
  const full: TrafficSources = {
    ...body,
    status: "ok",
    period: { from: iso(first), to: iso(last) },
    previous_period: { from: iso(new Date(prevLast.getTime() - (days - 1) * DAY_MS)), to: iso(prevLast) },
    fetched_at: `${iso(new Date(lastDay().getTime() + DAY_MS))}T03:00:00Z`,
    leads: "ok",
    rows,
    ai: AI_ROWS.map(([key, label, v]) => line(key, label, v, key === "chatgpt" ? 1 : 0)),
    total: line("total", "Все источники", totalV, totalL),
  };
  if (engine === "all") return full;
  // фильтр системы (решение 879): только строка поиска этой системы, итог это она же
  const mine = rows.filter((r) => r.key === (engine === "yandex" ? "search_yandex" : "search_google"));
  return { ...full, rows: mine, ai: [], total: mine[0] ?? null };
}

/**
 * Вклад статей Echo AI (решение 864): доля статей от сайта на той же основе. Google только при подключенном Search
 * Console; режим поддержки маршрут не видит (403, как у сервера).
 */
export function demoContribution(st: MockAnalyticsState, period: AnalyticsPeriod, range?: DateRange): ArticlesContribution {
  if (st.support) throw new ApiRequestError("support_forbidden", 403);
  const custom = period === "custom" && range ? range : null;
  const body: ArticlesContribution = { period, status: "no_data", reason: null, google_search: null, metrika: null, top: [], ...(custom ? { range: custom, data_from: null } : {}) };
  if (!st.site) return { ...body, reason: "site_missing" };
  if (st.scenario === "fresh" || st.scenario === "empty") return { ...body, reason: "no_articles" };
  // свои даты: сумма дней, как у сервера (article_days, решение 934); конец позже последнего окончательного дня
  // обрезается по нему с пометкой data_to; демо-числа той же формулы, что у периодов
  const final = lastDay();
  const asked = custom ? new Date(`${custom.to}T00:00:00Z`) : final;
  const last = asked > final ? final : asked;
  if (custom && last < new Date(`${custom.from}T00:00:00Z`)) return { ...body, reason: "range_not_final" };
  if (custom && last < asked) body.data_to = iso(last);
  const n = custom ? dayIndex(iso(last)) - dayIndex(custom.from) + 1 : period === "90" ? 90 : period === "start" ? 120 : 28;
  const from = iso(new Date(last.getTime() - (n - 1) * DAY_MS));
  const to = iso(last);
  const block = (source: "google_search" | "metrika", site: Record<string, number | null>, share: number): ContributionBlock => {
    const values: Record<string, number | null> = {};
    const sh: Record<string, number | null> = {};
    for (const [k, v] of Object.entries(site)) {
      values[k] = v === null ? null : Math.round(v * share);
      sh[k] = v === null || v === 0 ? null : Math.round(((values[k] as number) * 1000) / v) / 10;
    }
    return {
      source: source === "google_search" ? "Google Search Console" : "Яндекс Метрика", status: "ok", reason: null, from, to,
      fetched_at: new Date(last.getTime() + DAY_MS).toISOString(), stale: false, articles: 6, values, site, share: sh,
    };
  };
  const gm = windowSum("goals", START_BACK, n);
  const metrika = st.scenario === "failing"
    ? { source: "Яндекс Метрика", status: "error" as const, reason: "error", from: null, to: null, fetched_at: null, stale: null, articles: null, values: {}, site: {}, share: {} }
    : block("metrika", { visits: Math.round((gm.visits_no_robots ?? 0) * 0.55), leads: gm.leads ?? null }, 0.14);
  let google: ContributionBlock | null = null;
  const g = st.google;
  if (g && g.status === "connected" && g.scopes.includes(GSC_SCOPE)) {
    const gs = windowSum("google_search", START_BACK, n);
    google = block("google_search", { impressions: gs.impressions ?? null, clicks: gs.clicks ?? null }, 0.11);
  } else {
    google = { source: "Google Search Console", status: "no_data", reason: "not_connected", from: null, to: null, fetched_at: null, stale: null, articles: null, values: {}, site: {}, share: {} };
  }
  const titles = ["Сколько стоит ремонт кухни под ключ", "Как выбрать подрядчика: чек-лист", "Сроки ремонта ванной по этапам", "Смета на ремонт: образец", "Ошибки при приемке ремонта"];
  const top = titles.map((title, i) => ({
    publication_id: `demo-pub-${i + 1}`, title, url: `https://example.ru/blog/statya-${i + 1}`, published_on: iso(new Date(last.getTime() - (20 + i * 9) * DAY_MS)),
    impressions: google.status === "ok" ? 900 - i * 140 : null, clicks: google.status === "ok" ? 41 - i * 7 : null,
    visits: metrika.status === "ok" ? 38 - i * 6 : null, leads: metrika.status === "ok" ? Math.max(0, 3 - i) : null,
  }));
  return { ...body, status: metrika.status === "ok" || google.status === "ok" ? "ok" : "no_data", reason: null, google_search: google, metrika, top };
}

/** Статьи в ответах ИИ Google (Issue #2036): три статьи из шести показаны. Правила закрытого доступа как у вклада статей. */
export function demoArticlesAi(st: MockAnalyticsState): ArticlesAi {
  if (st.support) throw new ApiRequestError("support_forbidden", 403);
  const body: ArticlesAi = { status: "no_data", reason: null, from: null, to: null, fetched_at: null, stale: null, articles: null, shown: null, items: [], last_error: null };
  if (!st.site) return { ...body, reason: "site_missing" };
  const g = st.google;
  if (!g || g.status !== "connected" || !g.scopes.includes(GSC_SCOPE)) return { ...body, reason: "not_connected" };
  if (!st.site.gsc_site_url) return { ...body, reason: "gsc_not_selected" };
  if (st.scenario === "fresh" || st.scenario === "empty") return { ...body, reason: "no_articles" };
  const last = lastDay();
  const rows: [string, number, number][] = [["Сколько стоит ремонт кухни под ключ", 96, 3], ["Как выбрать подрядчика: чек-лист", 41, 1], ["Сроки ремонта ванной по этапам", 12, 0]];
  return {
    ...body, status: "ok", from: iso(new Date(last.getTime() - 27 * DAY_MS)), to: iso(last), fetched_at: new Date(last.getTime() + DAY_MS).toISOString(), stale: false,
    articles: 6, shown: rows.length,
    items: rows.map(([title, impressions, clicks], i) => ({ publication_id: `demo-pub-${i + 1}`, title, url: `https://example.ru/blog/statya-${i + 1}`, published_on: iso(new Date(last.getTime() - (20 + i * 9) * DAY_MS)), impressions, clicks })),
  };
}

const INSIGHT_SOURCES: { source: MetricDaySource; system: "yandex" | "google"; metric: string; label: string }[] = [
  { source: "search", system: "yandex", metric: "clicks", label: "Переходы из поиска Яндекса" },
  { source: "goals", system: "yandex", metric: "visits_no_robots", label: "Визиты на сайт без роботов" },
  { source: "google_search", system: "google", metric: "clicks", label: "Переходы из поиска Google" },
];

/** Демо «Что изменилось и что делать»: те же демо-числа периода, упрощенные правила сервера (порог 10%, база 20). */
export function demoInsights(st: MockAnalyticsState, period: AnalyticsPeriod, range?: DateRange): Insights {
  const changes: InsightChange[] = [];
  const opts = period === "custom" && range ? { range } : {};
  for (const s of INSIGHT_SOURCES) {
    const p = demoPeriods(st, s.source, period, opts);
    const now = p.current?.values[s.metric];
    const before = p.previous?.values[s.metric];
    if (p.status !== "ok" || now == null || before == null) continue;
    const pct = before >= 20 ? Math.round(((now - before) * 1000) / before) / 10 : null;
    const trend = pct === null ? "small_base" : Math.abs(pct) < 10 ? "flat" : now > before ? "up" : "down";
    const n = (v: number) => Math.round(v).toLocaleString("ru-RU");
    const text = trend === "flat"
      ? `${s.label}: без заметных изменений (было ${n(before)}, стало ${n(now)}).`
      : trend === "small_base"
        ? `${s.label}: было ${n(before)}, стало ${n(now)}. Для процента мало данных.`
        : `${s.label} ${trend === "up" ? "выросли" : "снизились"} на ${Math.abs(pct!).toLocaleString("ru-RU")}%: было ${n(before)}, стало ${n(now)}.`;
    changes.push({ code: "volume", source: s.source, system: s.system, metric: s.metric, label: s.label, now, before, delta: now - before, pct, trend, text, from: p.current?.from ?? null, to: p.current?.to ?? null });
  }
  const order = { down: 0, up: 1, small_base: 2, flat: 3 } as const;
  changes.sort((a, b) => order[a.trend] - order[b.trend]);
  const goals = demoPeriods(st, "goals", period, opts);
  // как у сервера: просим отметить цели-заявки, только если Метрика дает визиты, а заявок нет
  const actions: Insights["actions"] = goals.status === "ok" && goals.current?.values.leads == null
    ? [{ code: "lead_goals", kind: "client", system: "yandex", text: "Отметьте в Метрике цели, которые считаются заявками: без этого заявки не считаются и не сравниваются.", link: "/settings#lead-goals", link_text: "Выбрать цели-заявки" }]
    : [];
  return {
    period,
    ...(period === "custom" && range ? { range } : {}),
    caption: period === "start" ? "в среднем за месяц с начала работы к исходному срезу, без контрольного сравнения"
      : period === "custom" ? "за выбранные даты к прошлому периоду той же длины сразу перед ними"
      : `за ${period} дней к прошлым ${period} дням`,
    status: changes.length ? "ok" : "no_data",
    changes,
    not_compared: [],
    context: period === "start" ? null : { articles_published: 2, text: "В эти даты: вышло статей Echo AI: 2. Совпадение по времени не доказывает причину." },
    actions,
    google_hidden: Boolean(st.support),
    nothing_to_do: changes.length > 0 && actions.length === 0,
  };
}

/** Страницы сайта в демо (решение 872): главная, услуги, статьи блога клиента и одна статья Echo AI. Визиты за 28 дней. */
const PAGE_ROWS: [string, string | null, PageGroup, number, number, number][] = [
  ["/", "Главная", "pages", 412, 236, 9],
  ["/blog/kak-vybrat-crm", "Как выбрать CRM для отдела продаж", "blog", 188, 171, 3],
  ["/ceny", "Цены", "pages", 96, 31, 4],
  ["/blog/skripty-prodazh", "Скрипты продаж: 12 примеров", "blog", 74, 69, 1],
  ["/blog/kpi-menedzhera", null, "blog", 41, 38, 0],
  ["/blog/integraciya-s-telefoniej", "Интеграция CRM с телефонией: пошагово", "echo", 23, 21, 1],
  ["/kontakty", "Контакты", "pages", 18, 2, 2],
  ["/blog/otchety-v-crm", "Отчеты в CRM: что смотреть каждую неделю", "echo", 0, 0, 0],
];

export function demoSitePages(st: MockAnalyticsState, period: AnalyticsPeriod, range?: DateRange): SitePages {
  const body: SitePages = {
    status: "no_data", reason: null, period, origin: "Яндекс Метрика", range: null, previous_range: null, previous_reason: null, fetched_at: null,
    leads: null, leads_text: null, total: null, groups: [], rows: [], rest: null, other: null, no_page: null, cut: null, blog_url: null, blog_by: null, days: null, data_from: null,
    notes: ["Визит учтен один раз, на странице, с которой он начался (страница входа Метрики). Визиты без роботов."],
  };
  const closed = gate(st, "goals");
  if (closed) return { ...body, ...closed };
  if (period === "start") return { ...body, reason: "start_unknown" };
  const own = period === "custom" && range ? range : null;
  if (own) {
    const known = { from: iso(new Date(lastDay().getTime() - 181 * DAY_MS)), to: iso(lastDay()) };
    if (own.from < known.from || own.to > known.to) return { ...body, reason: "incomplete_window", days: known };
  }
  const ownDays = own ? dayIndex(own.to) - dayIndex(own.from) + 1 : 28;
  const k = period === "90" ? 3.1 : ownDays / 28;
  const host = (st.site?.url ?? "").replace(/^https?:\/\//, "").replace(/\/$/, "") || "example.ru";
  const last = own ? new Date(Date.parse(`${own.to}T00:00:00Z`)) : lastDay();
  const days = period === "90" ? 90 : ownDays;
  const first = new Date(last.getTime() - (days - 1) * DAY_MS);
  const prevLast = new Date(first.getTime() - DAY_MS);
  const rows: SitePageRow[] = PAGE_ROWS.map(([path, title, group, v, s, l]) => {
    const visits = Math.round(v * k);
    const search = Math.round(s * k);
    const leads = Math.round(l * k);
    const prev = group === "echo" && v === 0 ? { visits: 0, search: 0, leads: 0 } : { visits: Math.round(visits * 0.82), search: Math.round(search * 0.78), leads: Math.max(0, leads - 1) };
    return { key: host + path, path, url: `https://${host}${path}`, title, group, visits, search, leads, previous: prev, published_on: group === "echo" ? iso(new Date(last.getTime() - 40 * DAY_MS)) : null };
  });
  const sum = (g: PageGroup | null, f: "visits" | "search" | "leads") => rows.filter((r) => g === null || r.group === g).reduce((a, r) => a + (r[f] ?? 0), 0);
  const prevSum = (f: "visits" | "search" | "leads") => rows.reduce((a, r) => a + (r.previous?.[f] ?? 0), 0);
  const labels: Record<PageGroup, string> = { echo: "Статьи Echo AI", blog: "Статьи блога", pages: "Страницы" };
  return {
    ...body,
    status: "ok",
    range: { from: iso(first), to: iso(last) },
    previous_range: { from: iso(new Date(prevLast.getTime() - (days - 1) * DAY_MS)), to: iso(prevLast) },
    fetched_at: `${iso(new Date(last.getTime() + DAY_MS))}T03:00:00Z`,
    leads: "ok",
    rows,
    groups: (["echo", "blog", "pages"] as PageGroup[]).map((g) => ({ key: g, label: labels[g], pages: rows.filter((r) => r.group === g).length, visits: sum(g, "visits"), search: sum(g, "search"), leads: sum(g, "leads") })),
    total: { visits: sum(null, "visits") + 7, search: sum(null, "search") + 2, leads: sum(null, "leads"), previous: { visits: prevSum("visits") + 6, search: prevSum("search") + 2, leads: prevSum("leads") } },
    other: { visits: 7, search: 2, leads: 0 },
    blog_url: `https://${host}/blog`,
    blog_by: "site",
  };
}

/** Оперативные числа демо (решение 937): последние 7 дней, сегодня неполный; Вебмастер свежих чисел не отдает. */
export function demoFresh(st: MockAnalyticsState): FreshNumbers {
  const today = new Date(lastDay().getTime() + DAY_MS);
  const lags: Record<string, number> = { goals: 3, search: 3, google_search: 3, google_traffic: 1 };
  const sources: FreshSource[] = (["goals", "search", "google_search", "google_traffic"] as MetricDaySource[]).map((source) => {
    const meta = TITLES[source];
    const lag = lags[source];
    const base: FreshSource = {
      source, title: meta.title, origin: meta.origin, status: "no_data", reason: null, preliminary: true, fetched_at: null, lag_days: lag,
      settled_through: iso(new Date(today.getTime() - lag * DAY_MS)), latest_settled_day: iso(new Date(today.getTime() - lag * DAY_MS)),
      metrics: meta.metrics, today: null, yesterday: null, week: null, days: [], last_error: null,
    };
    const closed = gate(st, source);
    if (closed) return { ...base, ...closed, latest_settled_day: null };
    if (source === "search") return { ...base, status: "not_supported", reason: "webmaster_delay" };
    if (st.support && source.startsWith("google_")) return { ...base, reason: "support_hidden", latest_settled_day: null };
    const days: MetricDay[] = [];
    for (let i = 6; i >= 0; i--) {
      const part = i === 0 ? 0.4 : 1; // сегодня день еще идет
      const values: Record<string, number | null> = {};
      for (const m of meta.metrics) {
        values[m.key] = m.key === "avg_position" ? 14.2 : m.key === "ctr" ? 2.1 : m.key === "leads" ? Math.round(2 * part) : Math.round((source === "goals" ? 60 : 300) * part + i * 3);
      }
      days.push({ day: iso(new Date(today.getTime() - i * DAY_MS)), state: "ok", values });
    }
    const sum: Record<string, number | null> = {};
    for (const m of meta.metrics) {
      sum[m.key] = m.key === "avg_position" ? 14.2 : m.key === "ctr" ? 2.1 : m.key === "users" ? null : days.reduce((a, d) => a + (d.values?.[m.key] ?? 0), 0);
    }
    return {
      ...base, status: "ok", fetched_at: new Date(Date.now() - 7 * 60_000).toISOString(),
      today: days[6], yesterday: days[5], week: { values: sum, days: 7, days_with_data: 7, from_day: days[0].day }, days,
    };
  });
  return { today: iso(today), generated_at: new Date().toISOString(), refreshing: false, sources };
}
