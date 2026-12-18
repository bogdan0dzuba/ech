/**
 * Демо-данные Главной и Аналитики: числа за период, ряд по дням, визиты по источникам. Числа выдуманы и детерминированы
 * (одинаковы при каждой загрузке), чтобы экраны и тесты видели одно и то же. Правила те же, что у сервера: нет данных
 * = null, а не ноль; Google отдельно от Яндекса и только при подключенном Google.
 */
import type { ArticlesContribution, ContributionBlock, Connection, InsightChange, Insights, MetricDay, MetricDaySource, MetricPeriod, MetricPeriods, MetricSeries, MetricWindow, PageGroup, Site, SitePageRow, SitePages, TrafficLine, TrafficSources } from "./types";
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

export function demoPeriods(st: MockAnalyticsState, source: MetricDaySource, period: MetricPeriod): MetricPeriods {
  const meta = TITLES[source];
  const body: MetricPeriods = {
    source, title: meta.title, origin: meta.origin, period, status: "no_data", reason: null, metrics: meta.metrics,
    current: null, previous: null, changes: null, compare_reason: null, no_control: null, days: [], previous_days: [],
  };
  const closed = gate(st, source);
  if (closed) return { ...body, ...closed };
  const last = lastDay();
  const endIndex = START_BACK;
  const win = (end: number, len: number): MetricWindow => ({
    from: iso(new Date(last.getTime() - (endIndex - end + len - 1) * DAY_MS)),
    to: iso(new Date(last.getTime() - (endIndex - end) * DAY_MS)),
    days: len,
    values: windowSum(source, end, len),
  });
  if (period === "start") {
    // работа началась 120 дней назад; исходный срез есть только у Яндекса и Метрики (как у сервера)
    const len = 120;
    const cur = win(endIndex, len);
    for (const k of Object.keys(cur.values)) {
      const v = cur.values[k];
      if (v != null && k !== "avg_position" && k !== "ctr") cur.values[k] = Math.round((v * 30) / len);
    }
    const scaled: MetricWindow = { ...cur, scale: "month", days_missing: 0, days_empty: 0, days_backfilled: 30 };
    body.days = demoDays(source, cur.from, endIndex, len);
    if (source !== "search" && source !== "goals") return { ...body, status: "ok", current: scaled, compare_reason: "no_baseline", no_control: true };
    const base = win(endIndex - len, 28);
    for (const k of Object.keys(base.values)) {
      const v = base.values[k];
      if (v != null && k !== "avg_position" && k !== "ctr") base.values[k] = Math.round((v * 30) / 28 * 0.7);
    }
    return { ...body, status: "ok", current: scaled, previous: base, changes: changes(source, scaled, base), no_control: true };
  }
  const n = period === "90" ? 90 : 28;
  const cur = { ...win(endIndex, n), days_missing: 0, days_empty: 0, days_backfilled: n === 90 ? 40 : 0 };
  const prev = win(endIndex - n, n);
  return {
    ...body, status: "ok", current: cur, previous: prev, changes: changes(source, cur, prev),
    days: demoDays(source, cur.from, endIndex, n), previous_days: demoDays(source, prev.from, endIndex - n, n),
  };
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
      const published = 10 + Math.floor(i / 9);
      return { ...p, values: { articles_published: published, articles_in_search: published - 2, articles_not_in_search_14d: 1, pages_in_search: 280 + Math.floor(i / 3) }, fetched_at: `${p.day}T03:00:00Z`, origin: "observed" };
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

export function demoTrafficSources(st: MockAnalyticsState, days: 28 | 90): TrafficSources {
  const body: TrafficSources = {
    status: "no_data", reason: null, days, period: null, previous_period: null, previous_reason: null, data_from: null, fetched_at: null,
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
  const last = lastDay();
  const first = new Date(last.getTime() - (days - 1) * DAY_MS);
  const prevLast = new Date(first.getTime() - DAY_MS);
  const rows = TRAFFIC_ROWS.map(([key, label, v, l]) => line(key, label, v, l));
  const totalV = TRAFFIC_ROWS.reduce((s, r) => s + r[2], 0);
  const totalL = TRAFFIC_ROWS.reduce((s, r) => s + r[3], 0);
  return {
    ...body,
    status: "ok",
    period: { from: iso(first), to: iso(last) },
    previous_period: { from: iso(new Date(prevLast.getTime() - (days - 1) * DAY_MS)), to: iso(prevLast) },
    fetched_at: `${iso(new Date(last.getTime() + DAY_MS))}T03:00:00Z`,
    leads: "ok",
    rows,
    ai: AI_ROWS.map(([key, label, v]) => line(key, label, v, key === "chatgpt" ? 1 : 0)),
    total: line("total", "Все источники", totalV, totalL),
  };
}

/**
 * Вклад статей Echo AI (решение 864): доля статей от сайта на той же основе. Google только при подключенном Search
 * Console; режим поддержки маршрут не видит (403, как у сервера).
 */
export function demoContribution(st: MockAnalyticsState, period: MetricPeriod): ArticlesContribution {
  if (st.support) throw new ApiRequestError("support_forbidden", 403);
  const body: ArticlesContribution = { period, status: "no_data", reason: null, google_search: null, metrika: null, top: [] };
  if (!st.site) return { ...body, reason: "site_missing" };
  if (st.scenario === "fresh" || st.scenario === "empty") return { ...body, reason: "no_articles" };
  const last = lastDay();
  const n = period === "90" ? 90 : period === "start" ? 120 : 28;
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

const INSIGHT_SOURCES: { source: MetricDaySource; system: "yandex" | "google"; metric: string; label: string }[] = [
  { source: "search", system: "yandex", metric: "clicks", label: "Переходы из поиска Яндекса" },
  { source: "goals", system: "yandex", metric: "visits_no_robots", label: "Визиты на сайт без роботов" },
  { source: "google_search", system: "google", metric: "clicks", label: "Переходы из поиска Google" },
];

/** Демо «Что изменилось и что делать»: те же демо-числа периода, упрощенные правила сервера (порог 10%, база 20). */
export function demoInsights(st: MockAnalyticsState, period: MetricPeriod): Insights {
  const changes: InsightChange[] = [];
  for (const s of INSIGHT_SOURCES) {
    const p = demoPeriods(st, s.source, period);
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
  const goals = demoPeriods(st, "goals", period);
  // как у сервера: просим отметить цели-заявки, только если Метрика дает визиты, а заявок нет
  const actions: Insights["actions"] = goals.status === "ok" && goals.current?.values.leads == null
    ? [{ code: "lead_goals", kind: "client", system: "yandex", text: "Отметьте в Метрике цели, которые считаются заявками: без этого заявки не считаются и не сравниваются.", link: "/settings", link_text: "Выбрать цели-заявки" }]
    : [];
  return {
    period,
    caption: period === "start" ? "в среднем за месяц с начала работы к исходному срезу, без контрольного сравнения" : `за ${period} дней к прошлым ${period} дням`,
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

export function demoSitePages(st: MockAnalyticsState, period: MetricPeriod): SitePages {
  const body: SitePages = {
    status: "no_data", reason: null, period, origin: "Яндекс Метрика", range: null, previous_range: null, previous_reason: null, fetched_at: null,
    leads: null, leads_text: null, total: null, groups: [], rows: [], rest: null, other: null, no_page: null, cut: null, blog_url: null, blog_by: null,
    notes: ["Визит учтен один раз, на странице, с которой он начался (страница входа Метрики). Визиты без роботов."],
  };
  const closed = gate(st, "goals");
  if (closed) return { ...body, ...closed };
  if (period === "start") return { ...body, reason: "start_unknown" };
  const k = period === "90" ? 3.1 : 1;
  const host = (st.site?.url ?? "").replace(/^https?:\/\//, "").replace(/\/$/, "") || "example.ru";
  const last = lastDay();
  const days = period === "90" ? 90 : 28;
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
