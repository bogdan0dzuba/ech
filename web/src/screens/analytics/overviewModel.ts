import type { AnalyticsPeriod, ArticlesContribution, ChartMarker, ContributionBlock, MetricBaseline, MetricDaySource, MetricPeriods } from "../../api/types";
import { deltaView, type DeltaView } from "../../change";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "../../unnamed";
import type { DayMarker } from "../../ui/DayChart";
import { fmtDay, fmtValue, NO_DATA, periodNotes, WHY_BELOW, windowValue, type MetricKind, type System } from "../analyticsModel";
import { needsConnectLink, reasonByCode } from "../siteHealthModel";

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

/**
 * Плитки для положения переключателя систем. Визиты и заявки Метрики считаются по всем источникам (в них и Google),
 * поэтому они только при «Все системы»; при «Яндекс» и «Google» экран говорит это словами.
 */
export function siteTileDefs(system: System, google: GoogleShown): TileDef[] {
  return SITE_TILES.filter((t) => (t.source === "goals" ? system === "all" : system === "all" || t.system === system) && (t.source === "google_search" ? google.gsc : t.source === "google_traffic" ? google.ga4 : true));
}

/** Строки источников визитов Метрики для положения переключателя систем (как source=yandex|google у сервера, решение 879). */
export const ENGINE_ROW: Record<Exclude<System, "all">, string> = { yandex: "search_yandex", google: "search_google" };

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

/**
 * Сумма с первого дня данных, когда сервис начал считать внутри периода (history_short: все дни прочитаны, дальше пропусков нет).
 * Это не итог периода: плитка подписывает дату начала, сравнения нет. Среднюю позицию дни без веса не дают; день без числа: суммы нет.
 */
export function sinceTotal(def: Pick<TileDef, "key" | "kind">, p: MetricPeriods): number | null {
  if (p.reason !== "history_short" || !p.data_from || def.kind !== "int") return null;
  const from = p.data_from;
  const days = (p.days ?? []).filter((d) => d.day >= from).map((d) => (d.state === "ok" ? d.values?.[def.key] : null));
  return days.length && days.every((v) => typeof v === "number" && Number.isFinite(v)) ? (days as number[]).reduce((a, b) => a + b, 0) : null;
}

/** Все плитки источника уже говорят «с такого-то числа»: строка о том же под ними лишняя. */
export const saidByTiles = (defs: Pick<TileDef, "key" | "kind">[], p: MetricPeriods): boolean => defs.length > 0 && defs.every((d) => sinceTotal(d, p) !== null);

/** Плитка всего сайта по ответу /periods. Нет ответа: загрузка или сбой решает экран. */
export function siteTile(def: TileDef, p: MetricPeriods): TileModel {
  const base = { id: def.id, label: def.label, lowerIsBetter: def.lowerIsBetter, source: def.source, metric: def.key };
  const notes = periodNotes(p);
  const chartable = okDays(p).some((d) => d.values?.[def.key] !== null && d.values?.[def.key] !== undefined);
  const spark = chartable ? seriesOf(p, def.key).current : undefined;
  const since = sinceTotal(def, p);
  if (since !== null) return { ...base, value: fmtValue(since, def.kind), delta: null, spark, foot: `${def.origin}, с ${fmtDay(p.data_from!)}`, warn: null, chartable };
  if (notes.blocked) return { ...base, value: NO_DATA, delta: null, spark, foot: def.origin, warn: WHY_BELOW, chartable, blocked: !chartable };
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
  /** Числа ждут настройку сайта: ее шаг вместо «Подключений». */
  lead?: { to: string; label: string };
}

/**
 * Пояснения к Яндексу по адресам статей (ответ periods под фильтром, решение 879, ANALYTICS-FILTERS п. 2). Числа есть:
 * охват (not_covered: статьи хотя бы с одним окончательным днем периода без строки, как analytics_scope._yandex_echo) и с какого дня данные. Чисел нет: текст сервера (scope.text),
 * иначе причина источника по коду, как у плиток сайта, со ссылкой на «Подключения», если ее решают там; сбой фильтра
 * (status error) это сбой, а не «нет данных».
 */
export function yandexScopeNotes(y: MetricPeriods, fmtDate: (iso: string) => string): SourceNote[] {
  const source = "Яндекс Вебмастер";
  const sc = y.scope;
  if (y.status === "ok") {
    const out: SourceNote[] = [];
    const nc = sc?.not_covered ?? null;
    if (nc && sc?.articles && nc >= sc.articles) {
      out.push({ source, text: `у каждой из ${sc.articles} статей есть хотя бы один окончательный день периода, за который Яндекс не прислал ее строк (вне охвата чтения). Полной суммы нет, поэтому итог «нет данных», это не ноль; дни, которые прочитаны, видны на графике.`, connect: false });
    } else if (nc && nc > 0) {
      const of = sc?.articles ? ` из ${sc.articles}` : "";
      out.push({ source, text: `не вошло статей: ${nc}${of}. У каждой из них есть хотя бы один окончательный день периода, за который Яндекс не прислал ее строк (вне охвата чтения): сумма ниже без их дней вне охвата. Для этих дней это не ноль, а отсутствие данных.`, connect: false });
    }
    if (sc?.data_from) out.push({ source, text: `данные по статьям с ${fmtDate(sc.data_from)}: со дня выхода первой статьи, раньше дни не наши.`, connect: false });
    if (sc?.data_to) out.push({ source, text: `числа по статьям по ${fmtDate(sc.data_to)}: данные последних дней Яндекс еще уточняет.`, connect: false });
    return out;
  }
  if (sc?.text) return [{ source, text: sc.text, connect: false }];
  if (y.status === "error") {
    return [{ source, text: "числа по статьям не собрались из-за сбоя на нашей стороне. Это сбой, а не ноль: попробуйте обновить страницу позже.", connect: false }];
  }
  const reason = sc?.reason ?? y.reason;
  const text = periodNotes({ ...y, reason }).blocked ?? "чисел по статьям пока нет.";
  return [{ source, text, connect: needsConnectLink({ status: y.status, reason }) }];
}

/**
 * Показатели вклада статей по источнику. У Метрики визиты из поиска считаются по всем поисковым системам вместе
 * (lastTrafficSource organic), поэтому они видны только при «Все системы»: при «Яндекс» в них были бы визиты из Google.
 * У «Остальных страниц» в Google только переходы (решение 879): сумма показов по страницам больше показов сайта.
 */
interface EchoKey {
  key: string;
  label: Record<Exclude<Scope, "site">, string>;
  /** Какие положения переключателя систем показывают число. */
  systems: System[];
  /** Основа доли (решение 864): «N% от <число> <основа>». */
  basis: string;
  scopes: Exclude<Scope, "site">[];
}
const ECHO_KEYS: Record<"google_search" | "metrika", EchoKey[]> = {
  google_search: [
    { key: "impressions", label: { echo: "Показы статей в Google", rest: "" }, systems: ["all", "google"], basis: "показов страниц сайта в Google", scopes: ["echo"] },
    { key: "clicks", label: { echo: "Переходы на статьи из Google", rest: "Переходы на остальные страницы из Google" }, systems: ["all", "google"], basis: "переходов на страницы сайта из Google", scopes: ["echo", "rest"] },
  ],
  metrika: [
    { key: "visits", label: { echo: "Визиты из поиска через статьи", rest: "Визиты из поиска через остальные страницы" }, systems: ["all"], basis: "визитов из поиска", scopes: ["echo", "rest"] },
    { key: "leads", label: { echo: "Заявки в этих визитах", rest: "Заявки в этих визитах" }, systems: ["all"], basis: "заявок из поиска", scopes: ["echo", "rest"] },
  ],
};

/** Доля в процентах с той же точностью, что у сервера (round(part*100/whole, 1), решение 864). */
export const pct = (v: number) => `${v.toLocaleString("ru-RU", { maximumFractionDigits: 1 })}%`;

const CONTRIB_REASON: Record<string, string> = {
  no_articles: "Статей Echo AI на сайте за этот период еще нет.",
  not_collected_yet: "Числа по статьям еще не собраны: первый сбор идет раз в сутки.",
  start_unknown: "Дата начала работы не задана: период «С начала» не считается.",
  too_early: "С начала работы прошло слишком мало дней.",
  error: "Последний сбор не удался, повторим автоматически.",
  site_missing: "Адрес сайта не указан.",
  days_missing: "Числа статей за эти даты еще собираются по дням: недостающие дни добавятся в ближайшие запуски сбора. Неполную сумму не показываем.",
  range_not_final: "Данные последних трех дней сервисы еще уточняют: числа по статьям за эти даты появятся, когда дни станут окончательными.",
};
/** Причины закрытого блока у сервера (site_health.gsc_closed и _metrika_gate): у каждого источника свои. */
const SOURCE_REASON: Record<"google_search" | "metrika", Record<string, string>> = {
  google_search: {
    not_connected: "Google не подключен.",
    action_required: "Нужно заново войти в Google.",
    no_permission: "Нет права читать Search Console: выдайте его при входе в Google.",
    no_site: "Сайт в Search Console не выбран.",
    other_site: "Адреса статей не входят в сайт, выбранный в Search Console: их показы и клики Google там не видны.",
    start_before_history: "Search Console хранит около 16 месяцев: «С начала» длиннее не читается.",
    support_hidden: "Числа Google видит только тот, кто ведет сайт.",
  },
  metrika: {
    not_connected: "Яндекс не подключен.",
    action_required: "Нужно заново войти в Яндекс.",
    counter_not_selected: "Счетчик Метрики не выбран.",
  },
};
/** Эти причины снимаются на странице «Подключения»: рядом с текстом ссылка туда. */
const CONNECT_REASONS = new Set(["not_connected", "action_required", "no_permission", "no_site", "counter_not_selected", "site_missing"]);
export const contribReason = (r: string | null | undefined, src?: "google_search" | "metrika"): string =>
  (r && src && SOURCE_REASON[src][r]) || (r && CONTRIB_REASON[r]) || reasonByCode(r ?? null) || "Данных пока нет.";
export const contribConnect = (r: string | null | undefined): boolean => Boolean(r && CONNECT_REASONS.has(r));

/**
 * Плитки охвата «Материалы Echo AI» и «Остальные страницы» по вкладу статей (решение 864): итог периода без ряда по
 * дням и без сравнения. «Остальные» это итог сайта минус статьи на той же основе (у Google страницы, у Метрики визиты
 * из поиска по странице входа); нет одного из чисел: нет данных.
 */
export function scopeTiles(c: ArticlesContribution, scope: Exclude<Scope, "site">, system: System, google: GoogleShown = { gsc: true, ga4: true }): { tiles: TileModel[]; notes: SourceNote[] } {
  const tiles: TileModel[] = [];
  const notes: SourceNote[] = [];
  for (const src of ["metrika", "google_search"] as const) {
    // Google скрыт у клиента (решение 110 и права аккаунта): ни плиток, ни пояснений
    if (src === "google_search" && !google.gsc) continue;
    const all = ECHO_KEYS[src].filter((d) => d.scopes.includes(scope));
    const defs = all.filter((d) => d.systems.includes(system));
    const origin = src === "google_search" ? "Google Search Console" : "Яндекс Метрика";
    if (src === "metrika" && system !== "all") {
      notes.push({ source: origin, text: "визиты и заявки через страницы считаются по всем поисковым системам вместе, по системам не делятся. Они видны при «Все системы».", connect: false });
      continue;
    }
    if (!defs.length) continue;
    const b: ContributionBlock | null = c[src];
    if (!b || b.status !== "ok") {
      const r = b ? b.reason : c.reason;
      notes.push({ source: origin, text: contribReason(r, b ? src : undefined), connect: contribConnect(r) });
      // закрытый источник одной плиткой, как на «Весь сайт», а не плиткой «нет данных» на каждый показатель
      tiles.push({ id: src, label: origin, value: NO_DATA, delta: null, foot: "числа по страницам сайта", warn: WHY_BELOW, chartable: false, source: src, metric: "", blocked: true });
      continue;
    }
    for (const d of defs) {
      const ok = b?.status === "ok";
      const site = ok ? (b!.site[d.key] ?? null) : null;
      const mine = ok ? (b!.values[d.key] ?? null) : null;
      // Метрика назвала не все страницы: у статей «от N», у остальных страниц разность неизвестна
      const named = !hasUnnamed(b!.unnamed, d.key);
      // статей больше итога сайта (снимки разных дат, сбой): это не ноль, а нет данных
      const v = scope === "echo" ? mine : named && site !== null && mine !== null && site >= mine ? site - mine : null;
      const share = ok ? (b!.share[d.key] ?? null) : null;
      // доля с сервера в процентах с одним знаком: у «остальных» 100 минус доля статей
      const part = share === null || v === null ? null : scope === "echo" ? share : Math.round((100 - share) * 10) / 10;
      const shareText = part === null || site === null ? null : `${atLeast(pct(part), b!.unnamed, d.key)} от ${fmtValue(site)} ${d.basis}`;
      tiles.push({
        id: `${src}:${d.key}`, label: d.label[scope], value: v === null ? fmtValue(v) : atLeast(fmtValue(v), b!.unnamed, d.key), delta: null, foot: shareText ? `${origin}, ${shareText}` : origin,
        warn: !ok ? WHY_BELOW : d.key === "leads" && b?.leads_reason ? (b.leads_reason === "not_chosen" ? "цели-заявки не выбраны" : "нет данных") : !named && v === null ? UNNAMED_WHY : b?.stale ? "данные устарели" : null,
        chartable: false, source: src, metric: d.key,
      });
    }
    if (src === "google_search" && scope === "rest") {
      notes.push({ source: "Показы остальных страниц в Google", text: "не считаем: сумма показов по страницам считается иначе, чем показы всего сайта, и разница была бы неверной.", connect: false });
    }
  }
  return { tiles, notes };
}

/**
 * Отметки графика из /api/site/health/markers (решение 879): выход статьи и проверенная правка, в днях периода.
 * Подпись говорит, что сделано, а не что изменилось из-за этого: отметка это журнал работы.
 */
export function chartMarkers(items: ChartMarker[], days: string[]): DayMarker[] {
  const set = new Set(days);
  const what = (m: ChartMarker) =>
    m.kind === "publication" ? "Вышла статья" : m.field === "title" ? "Правка заголовка" : m.field === "excerpt" ? "Правка описания" : "Правка";
  return items
    .filter((m) => set.has(m.day))
    .map((m) => ({ day: m.day, label: `${what(m)}: ${m.title ?? "без названия"}`, href: `/articles/${encodeURIComponent(m.article_id)}`, kind: m.kind }))
    .sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0));
}

/** Строки сравнения с исходным срезом: показатель, срез и период на средний месяц, изменение. */
export interface BaselineRow {
  key: string;
  label: string;
  before: number | null;
  now: number | null;
}
export function baselineRows(b: MetricBaseline | null | undefined, defs: TileDef[]): BaselineRow[] {
  if (!b || b.status !== "ok" || !b.values || !b.current) return [];
  return defs
    .filter((d) => d.key in b.values! || d.key in b.current!)
    .map((d) => ({ key: d.key, label: d.label, before: b.values![d.key] ?? null, now: b.current![d.key] ?? null }));
}

/** Почему сравнения с исходным срезом нет: словами, без кода. */
export const BASELINE_REASON: Record<string, string> = {
  no_baseline_source: "у Google исходного среза нет: в него входят только Яндекс и Метрика.",
  no_current: "чисел периода еще нет.",
  too_short: "период короче 28 дней, средний месяц из нескольких дней не строим.",
  before_baseline: "период начат раньше, чем сделан исходный срез.",
  no_baseline: "исходного среза на момент подключения нет.",
};

/** Подпись сравнения одной строкой: к чему плашки. */
export function compareLine(period: AnalyticsPeriod): string {
  return period === "start"
    ? "Плашки: средний месяц с начала работы к срезу до начала, без контрольного сравнения; пунктира прошлого периода здесь нет."
    : "Плашки: к прошлому периоду той же длины.";
}
