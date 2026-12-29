// Главная: экран владельца бизнеса (решение 134, docs/SERVICE-CABINET.md, B14.11). Чистые функции, каждый случай проверяется тестом.
// Правила чисел (AGENTS.md, «Честность» и «Отчеты клиентам»): null = «нет данных», не ноль; Яндекс и Google не складываются;
// изменение «с начала работы» это наблюдение без контрольного сравнения, нашим результатом не называется.
import type { AiResults, HomeDone, HomeResults, Me, MetricPeriod, MetricPeriods, SiteSetup, StrategyState } from "./api/types";
import { metrikaLead } from "./setupLead";
import type { SetupStep } from "./setup";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "./unnamed";
import type { ChartPoint } from "./ui/LineChart";
import { NUMBERS_WAIT_SHORT } from "./ui/status";
import { reasonText } from "./screens/siteHealthModel";
import { systemTitle } from "./screens/aiVisibilityModel";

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


export const PERIOD_LABEL: Record<MetricPeriod, string> = { "28": "28 дней", "90": "90 дней", start: "С начала работы" };
/** Короткая причина, почему у плитки нет числа. Остальное берется из текстов «Здоровья сайта». */
const SHORT_REASON: Record<string, string> = {
  google_not_connected: "Google не подключен",
  not_collected_yet: "Числа появятся после первого сбора",
  first_collect: "Собираем первые числа, несколько минут",
  start_unknown: "Дата начала работы не назначена",
  too_early: "Меньше 28 дней с начала работы",
  start_before_history: "Начало работы раньше собранной истории: средний месяц не посчитать",
  incomplete_period: "За этот период чисел нет",
  metrika_no_visits: "За дни для анализа визитов нет; свежие визиты в блоке «Сейчас на сайте»",
  wm_not_loaded: "Яндекс еще собирает данные по сайту, от вас ничего не нужно",
  wm_not_indexed: "Яндекс отвечает, что сайта нет в поиске",
  google_no_rows: "Google пока не вернул данных",
  support_hidden: "Числа Google видит только тот, кто ведет сайт",
  site_missing: "Адрес сайта не указан",
  google_scope_not_granted: "Доступ к Search Console не выдан",
  gsc_not_selected: "Не выбран сайт в Search Console",
  host_not_selected: "Не выбран сайт в Вебмастере",
  counter_not_selected: "Не выбран счетчик Метрики",
};

/** Нужна ли ссылка на «Подключения» рядом с причиной. */
const CONNECT_REASONS = ["google_not_connected", "site_missing", "google_scope_not_granted", "gsc_not_selected", "host_not_selected", "counter_not_selected"];

/** Чисел у источника еще не было ни разу: он не подключен, не выбран или первый сбор впереди. Сбой и отказ сюда не входят. */
const NEVER = ["not_collected_yet", "wm_not_loaded", "wm_not_indexed", "counter_not_selected", "host_not_selected", "google_not_connected", "google_scope_not_granted", "gsc_not_selected"];
export const neverCollected = (s: { status: string; reason: string | null }): boolean =>
  s.status === "not_connected" || s.reason === "first_collect" || ((s.status === "no_data" || s.status === "action_required") && NEVER.includes(s.reason ?? ""));

/** Яндекс отвалился (broken): это неполадка, а не ожидание первых чисел, экран говорит о ней сам. */
export const yandexState = (me: Pick<Me, "connections">): "on" | "none" | "broken" => {
  const status = me.connections.find((c) => c.provider === "yandex")?.status ?? "not_connected";
  return status === "connected" ? "on" : status === "not_connected" ? "none" : "broken";
};
/** Чего ждут первые числа (Issue #1206). setup: ход настройки сайта, null: его не прочитать или она не идет. */
export type NumbersWait = "collecting" | "yandex" | "setup" | "choose" | "counter" | "collect";
export function numbersWait(me: Me, setup: SiteSetup | null): NumbersWait {
  if (yandexState(me) !== "on") return "yandex";
  // Счетчик не выбран: на сайте он может давно стоять, шаг «код» без выбора ничего о нем не знает. Об установке молчим, иначе
  // поставят второй. Пока счетчик находит или создает идущая настройка, выбирать нечего; иначе выбирает человек.
  if (!me.site?.metrika_counter_id) return setup?.status === "active" && metrikaLead(me, setup) ? "setup" : "choose";
  // счетчик, выбранный руками, мог стоять на сайте и раньше: о коде судим только по идущей настройке
  const missing = setup !== null && (setup.status === "active" || setup.status === "expired") && !setup.steps.code && !setup.steps.data;
  return missing ? "counter" : "collect";
}
export const NUMBERS_WAIT: Record<NumbersWait, string> = {
  collecting: "Собираем первые числа, обычно это несколько минут.",
  yandex: "Числа появятся после подключения Яндекса.",
  setup: "Числа появятся после настройки счетчика.",
  choose: "Числа появятся, когда вы выберете счетчик Метрики.",
  counter: "Числа появятся, когда счетчик заработает на сайте.",
  collect: "Числа появятся после первого сбора, он идет раз в сутки.",
};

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

// ---------- график ----------

/** Точки одного показателя ряда: день без сбора или битое число = null (линия рвется), не ноль. */
/** Точки ряда по дням периода (Issue #808): день без чисел (пустой, не собран) = null, а не ноль. */
export function dayPoints(p: MetricPeriods, key: string): ChartPoint[] {
  return (p.days ?? []).map((d) => {
    const v = d.state === "ok" ? d.values?.[key] : null;
    return { x: d.day, y: typeof v === "number" && Number.isFinite(v) ? v : null };
  });
}

// ---------- план ----------

export type PlanSummary =
  | { kind: "none"; reason: string | null }
  | { kind: "ok"; topics: number; approved: boolean; approvedAt: string | null; stale: boolean; auto: boolean };

export function planSummary(s: StrategyState): PlanSummary {
  const st = s.strategy;
  if (!st) return { kind: "none", reason: null };
  const mp = st.result.month_plan;
  if (mp.status !== "ok") return { kind: "none", reason: mp.reason };
  const keys = new Set(st.result.topics.map((t) => t.key));
  return { kind: "ok", topics: mp.topics.filter((k) => keys.has(k)).length, approved: st.approved, approvedAt: st.approved_at, stale: s.stale.length > 0, auto: s.auto_approve === true };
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
  /** замеры есть, но только без поиска: сводка Главной считается по ответам с поиском */
  | { kind: "no_search"; date: string }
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
  if (last.length === 0) {
    // замеры есть, но не с поиском: «замеры не запущены» было бы неверно
    const any = r.systems.map((s) => s.history[0]?.measured_on).filter((d): d is string => Boolean(d)).sort().at(-1);
    return any ? { kind: "no_search", date: any } : { kind: "none" };
  }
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

// ---------- сводка результатов Echo AI (решение 880, docs/HOME-RESULTS.md) ----------

/** Плитка сводки: число или причина словами со ссылкой. value null значит «нет данных» (не ноль). */
export interface SummaryTile {
  id: string;
  label: string;
  value: string | null;
  foot: string;
  /** Причина, почему числа нет; с link: где исправить. */
  why?: { text: string; link?: string; linkText?: string };
  hint?: string;
}

const REASON_TEXT: Record<string, { text: string; link?: string; linkText?: string }> = {
  no_articles: { text: "Статей на сайте пока нет" },
  not_checked_yet: { text: "Поиск еще не проверял наши статьи" },
  not_connected: { text: "Сервис не подключен", link: "/connect", linkText: "Подключения" },
  action_required: { text: "Нужно подключить заново", link: "/connect", linkText: "Подключения" },
  no_permission: { text: "Нет доступа к Search Console", link: "/connect?step=google", linkText: "Подключения" },
  no_site: { text: "Не выбран сайт в сервисе", link: "/connect", linkText: "Подключения" },
  site_missing: { text: "Сайт не указан", link: "/connect?step=site", linkText: "Указать сайт" },
  counter_not_selected: { text: "Не выбран счетчик Метрики", link: "/connect", linkText: "Подключения" },
  not_collected_yet: { text: "Числа появятся после ночного сбора" },
  support_hidden: { text: "Числа Google видит только тот, кто ведет сайт" },
  start_unknown: { text: "Дата начала работы еще не назначена" },
  too_early: { text: "Работа только началась, чисел пока нет" },
  other_site: { text: "Адреса статей не входят в сайт, выбранный в Search Console" },
  start_before_history: { text: "Google хранит историю только за 16 месяцев" },
  not_enabled: { text: "Правка страниц не включена", link: "/edit", linkText: "Включить" },
  not_available: { text: "Для вашего сайта пока недоступно" },
  not_collected: { text: "Яндекс по адресам статей пока не собираем" },
  threshold_unset: { text: "Яндекс по адресам статей пока не собираем" },
  not_final_yet: { text: "Яндекс окончательно отдает дни через 2 недели" },
  error: { text: "Сервис не ответил, повторим ночью" },
};

/** Причина без числа простыми словами: неизвестный код не превращается в ноль, а пишется «нет данных». */
export function reasonWhy(reason: string | null | undefined, service?: "yandex" | "google" | "metrika"): { text: string; link?: string; linkText?: string } {
  if (reason === "not_connected" && service) return { text: `${service === "google" ? "Google" : "Яндекс"} не подключен`, link: service === "google" ? "/connect?step=google" : "/connect", linkText: "Подключения" };
  return REASON_TEXT[reason ?? ""] ?? { text: "Нет данных" };
}

const n0 = (n: number) => n.toLocaleString("ru-RU");
const ddmm = (iso: string | null | undefined) => (iso && /^\d{4}-\d{2}-\d{2}/.test(iso) ? `${iso.slice(8, 10)}.${iso.slice(5, 7)}` : "");
export const spanText = (from: string | null, to: string | null) => (from && to ? `${ddmm(from)} – ${ddmm(to)}` : "");

/** «Что сделал Echo AI»: статьи периода, статьи в поиске (Яндекс, Google), улучшенные страницы. */
export function workTiles(r: HomeResults, google: boolean, team = true): SummaryTile[] {
  const w = r.work;
  const out: SummaryTile[] = [];
  const pub = w.published;
  out.push({
    id: "published",
    label: "Опубликовано статей",
    value: pub.period === null ? null : n0(pub.period),
    foot: `всего ${n0(pub.total)}${pub.site !== null && pub.period !== null && pub.site !== pub.period ? `, на сайте ${n0(pub.site)}` : ""}`,
    why: pub.period === null ? reasonWhy(r.reason) : undefined,
    hint: "Статья считается один раз, даже если вышла и на сайте, и в соцсетях. Снятые статьи не считаются.",
  });
  const ya = w.in_search.yandex;
  out.push({
    id: "in_search_yandex",
    label: "В поиске Яндекса",
    value: ya.status === "ok" && ya.in_search !== null && ya.checked !== null ? `${n0(ya.in_search)} из ${n0(ya.checked)}` : null,
    foot: ya.status === "ok" && ya.checked !== null && ya.checked < ya.total ? `Вебмастер, проверено ${n0(ya.checked)} из ${n0(ya.total)}` : "Вебмастер, сейчас",
    why: ya.status === "ok" ? undefined : reasonWhy(ya.reason, "yandex"),
    hint: "Сколько наших статей на сайте Яндекс сейчас показывает в поиске, по последней проверке Вебмастера.",
  });
  const g = w.in_search.google;
  if (google) {
    out.push({
      id: "in_search_google",
      label: "Показывались в Google",
      value: g.status === "ok" && g.shown !== null && g.checked !== null ? `${n0(g.shown)} из ${n0(g.checked)}` : null,
      foot: "Search Console, первые 7 или 28 дней",
      why: g.status === "ok" ? undefined : g.reason === "not_checked_yet" ? { text: "Проверяем через 2 недели после выхода статьи" } : reasonWhy(g.reason, "google"),
      hint: "Статья хоть раз показывалась в поиске Google за первые 7 или 28 дней после выхода. Статьи моложе двух недель еще не проверены.",
    });
  }
  const imp = w.improved;
  // правки не включены или сайту недоступны: клиенту не предлагаем включать наш инструмент
  if (team || imp.status === "ok" || !["not_enabled", "not_available"].includes(imp.reason ?? "")) out.push({
    id: "improved",
    label: "Улучшено статей",
    value: imp.status === "ok" && imp.period !== null ? n0(imp.period) : null,
    foot: imp.status === "ok" && imp.total !== null ? `всего ${n0(imp.total)}` : "заголовки и описания",
    why: imp.status === "ok" && imp.period !== null ? undefined : reasonWhy(imp.reason),
    hint: "Правки заголовка и описания статей, которые опубликовал Echo AI, с вашего согласия. Откаченная правка не считается. Улучшение остальных страниц вашего сайта здесь пока не учитывается.",
  });
  return out;
}

/** «Результат наших статей»: визиты и заявки через статьи (Метрика), переходы из Google и Яндекса по адресам (клики поисковиков) статей. */
export function resultTiles(r: HomeResults, google: boolean): SummaryTile[] {
  const a = r.results.articles;
  const m = a.metrika;
  const out: SummaryTile[] = [];
  const noArticles = a.reason === "no_articles" || a.reason === "start_unknown" || a.reason === "too_early";
  const mOk = m?.status === "ok" && !noArticles;
  const mWhy = noArticles ? reasonWhy(a.reason) : reasonWhy(m?.reason ?? (m?.status === "error" ? "error" : null), "metrika");
  const range = mOk ? spanText(m!.from, m!.to) : "";
  const share = (v: number | null | undefined, what: string, min = false) => (v === null || v === undefined ? "" : `; ${min ? "не меньше " : ""}${n0(v)}% ${what}`);
  const hidden = (key: string) => mOk && hasUnnamed(m!.unnamed, key);
  out.push({
    id: "visits",
    label: "Визиты из поиска через статьи",
    value: mOk && m!.values.visits !== null ? atLeast(n0(m!.values.visits), m!.unnamed, "visits") : null,
    foot: mOk ? `Метрика, ${range}${share(m!.share.visits, "всех визитов из поиска", hidden("visits"))}` : "Метрика",
    why: mOk && m!.values.visits !== null ? undefined : hidden("visits") ? { text: UNNAMED_WHY } : mWhy,
    hint: `Визиты людей из Яндекса, Google и других поисковиков, которые пришли на сайт через страницу нашей статьи. Роботы не считаются.${hidden("visits") ? ` ${UNNAMED_WHY}, поэтому визитов через статьи может быть больше.` : ""}`,
  });
  const leadsWhy = m?.leads_reason === "not_chosen" ? { text: "Цели-заявки не выбраны", link: "/settings#lead-goals", linkText: "Выбрать" } : hidden("leads") ? { text: UNNAMED_WHY } : mWhy;
  out.push({
    id: "leads",
    label: "Заявки через статьи",
    value: mOk && m!.values.leads !== null ? atLeast(n0(m!.values.leads), m!.unnamed, "leads") : null,
    foot: mOk ? `Метрика, цели-заявки, ${range}` : "Метрика, цели-заявки",
    why: mOk && m!.values.leads !== null ? undefined : leadsWhy,
    hint: "Достижения целей, которые вы отметили заявками, в визитах, начавшихся со страницы нашей статьи. Это достижения целей, а не оплаченные заказы.",
  });
  const gs = a.google_search;
  if (google) {
    const gOk = gs?.status === "ok" && !noArticles;
    out.push({
      id: "gclicks",
      label: "Переходы из Google по статьям",
      value: gOk && gs!.values.clicks !== null ? n0(gs!.values.clicks) : null,
      foot: gOk ? `Search Console, ${spanText(gs!.from, gs!.to)}${share(gs!.share.clicks, "кликов сайта")}` : "Search Console",
      why: gOk && gs!.values.clicks !== null ? undefined : noArticles ? reasonWhy(a.reason) : reasonWhy(gs?.reason ?? (gs?.status === "error" ? "error" : null), "google"),
      hint: "Переходы из поиска Google по адресам наших статей (клики по Search Console). С визитами по Метрике не складываются: другая методика.",
    });
  }
  const y = r.results.yandex;
  if (y.status === "ok" || y.status === "partial") {
    out.push({
      id: "yclicks",
      label: "Переходы из Яндекса по статьям",
      value: y.clicks === null ? null : n0(y.clicks),
      foot: `Вебмастер, ${spanText(y.from, y.to)}${y.status === "partial" && y.days !== null && y.days_total !== null ? `, за ${n0(y.days)} из ${n0(y.days_total)} дней` : ""}`,
      hint: "Переходы из поиска Яндекса по адресам наших статей (клики по Вебмастеру). Дни Яндекс отдает окончательно через две недели, поэтому часть дней может еще не входить.",
    });
  }
  return out;
}

/** Сравнение «статьи Echo AI / остальные страницы сайта» на одной основе (решение 864). null: сравнить не на чем. */
export function compareSplit(part: number | null | undefined, whole: number | null | undefined): { ours: number; rest: number; share: number } | null {
  if (part === null || part === undefined || whole === null || whole === undefined || whole <= 0 || part > whole || part < 0) return null;
  return { ours: part, rest: whole - part, share: Math.round((part * 1000) / whole) / 10 };
}

const FIELD_TEXT: Record<string, string> = { title: "заголовок", excerpt: "описание" };
const LEFT_TEXT: Record<string, string> = { merge: "Похожая статья объединена: ее адрес ведет на другую", trash: "Ненужная статья убрана в корзину сайта" };
const CHANNEL_TEXT: Record<string, string> = { tg: "Telegram", vk: "ВКонтакте", ok: "Одноклассники", max: "MAX", dzen: "Дзен", threads: "Threads" };

/** Строка «Выполнено» простыми словами. */
export function doneText(d: HomeDone): { text: string; title?: string | null; href?: string | null } {
  if (d.kind === "published") {
    const other = d.channels.filter((c) => c !== "site").map((c) => CHANNEL_TEXT[c] ?? c);
    const where = d.channels.includes("site") ? (other.length ? `на сайте и в ${other.join(", ")}` : "на сайте") : other.length ? `в ${other.join(", ")}` : "";
    return { text: `Вышла статья ${where}`.trim(), title: d.title, href: d.url };
  }
  if (d.kind === "improved" && LEFT_TEXT[d.field]) return { text: LEFT_TEXT[d.field], title: d.title };
  if (d.kind === "improved") return { text: `Улучшен ${FIELD_TEXT[d.field] ?? "текст"} статьи`, title: d.title };
  return { text: `Согласован план тем, версия ${d.version}` };
}

const QUEUE_TEXT: Record<HomeResults["planned"]["queue"][number]["state"], string> = {
  scheduled: "выйдет по графику",
  awaiting_merge: "ждет слияния в репозитории сайта",
  in_progress: "готовим к выходу",
};

export function queueText(q: HomeResults["planned"]["queue"][number]): string {
  if (q.stopped === "index") return "готова, выпуск приостановлен";
  if (q.stopped && q.stopped !== "merge") return "готова, ждет выпуска";
  if (q.waits_numbers) return NUMBERS_WAIT_SHORT;
  if (q.stopped === "merge" && q.after) return `придет запросом в GitHub ${ddmm(q.after)}`;
  return q.state === "scheduled" && q.after ? `выйдет ${ddmm(q.after)}` : QUEUE_TEXT[q.state];
}

/** Строка о месяце пакета: сколько статей осталось по плану (не обещание: выход зависит и от согласования) или что план выполнен. */
export function monthText(m: HomeResults["planned"]["month"], off = false): string | null {
  if (!m || m.due === null || m.published === null) return null;
  const left = m.remaining ?? Math.max(0, m.due - m.published);
  if (left === 0) return `План месяца выполнен: вышло ${n0(m.published)} из ${n0(m.due)} статей.`;
  if (off) return `Вышло по плану месяца: ${n0(m.published)} из ${n0(m.due)}.`; // сайт отключен: срок не обещаем
  return `По плану до ${ddmm(m.to)} осталось ${n0(left)} ${plural(left, "статья", "статьи", "статей")}: вышло ${n0(m.published)} из ${n0(m.due)}.`;
}

function plural(n: number, one: string, few: string, many: string) {
  const a = n % 10;
  const b = n % 100;
  if (a === 1 && b !== 11) return one;
  if (a >= 2 && a <= 4 && (b < 12 || b > 14)) return few;
  return many;
}

const MONTHS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
export const monthLabel = (ym: string) => (/^\d{4}-\d{2}$/.test(ym) ? MONTHS[Number(ym.slice(5, 7)) - 1] ?? ym : ym);
