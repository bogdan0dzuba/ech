import type { PublishedResultItem, PublishedResults, ResultWindow, YandexWindow } from "../../api/types";

/**
 * Подписи и расчеты раздела «Статьи» (карточка и список). Без обращений к серверу.
 * Правила честности (AGENTS.md, «Отчеты клиентам»): нет данных не ноль, Яндекс и Google не складываются,
 * на каждое число свой отрезок дат и источник, причина «нет данных» словами.
 */
export type System = "google" | "yandex";
export type Span = "after7" | "after28";
export type Field = "impressions" | "clicks" | "position";

export const SYSTEM_LABEL: Record<System, string> = { google: "Google", yandex: "Яндекс" };
export const SPAN_TEXT: Record<Span, string> = { after7: "первые 7 дней после выхода", after28: "первые 28 дней после выхода" };

type AnyWindow = ResultWindow | YandexWindow;

/** Значение одной клетки: число или слово, почему числа нет. Ноль сюда не попадает, пока источник сам его не прислал. */
export interface Cell {
  value: number | null;
  /** Почему числа нет (для value null). */
  note: string;
  /** Короткая пометка для пояснения при наведении. */
  title?: string;
}

const NO_DATA: Cell = { value: null, note: "нет данных" };

const REASON: Record<string, string> = {
  not_connected: "не подключено",
  action_required: "подключение требует действия",
  no_permission: "нет права на Search Console",
  no_site: "сайт не выбран",
  other_site: "адрес вне подключенного сайта",
  unsupported_url: "адрес нельзя проверить",
  not_collected: "сбор еще не включен",
  threshold_unset: "Яндекс еще уточняет числа",
};

/** Число окна или слово: «рано судить», «ждем данных до 20.12.2026», «видит только тот, кто ведет сайт», «нет данных». */
export function cell(w: AnyWindow | undefined, field: Field, fmtDate: (iso: string | null | undefined) => string, off = false): Cell {
  // сайт отключен: сроков и причин не называем (№1206, замечание 46)
  if (!w || (off && w.status !== "ok" && w.status !== "support_hidden")) return NO_DATA;
  switch (w.status) {
    case "ok": {
      const v = w[field];
      return typeof v === "number" ? { value: v, note: "" } : NO_DATA;
    }
    case "too_early": return { value: null, note: "рано судить" };
    case "pending": return { value: null, note: w.ready_on ? `ждем до ${fmtDate(w.ready_on)}` : "еще не собрано" };
    case "support_hidden": return { value: null, note: "видит только тот, кто ведет сайт" };
    case "unavailable": return { value: null, note: REASON[w.reason ?? ""] ?? "нет данных", title: w.reason };
    case "error": return { value: null, note: "не получилось собрать, повторим" };
    default: return NO_DATA; // no_rows, gap: источник данных не дал
  }
}

export const fmtInt = (n: number) => n.toLocaleString("ru-RU");
export const fmtPos = (n: number) => n.toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** Окно системы по статье. У Яндекса есть только отрезки «после выхода». */
export function windowOf(item: PublishedResultItem, system: System, span: Span): AnyWindow | undefined {
  return system === "google" ? item.windows[span] : item.yandex_windows?.[span];
}

/** Можно ли показывать числа системы вообще: подключена и собирается. Иначе экран говорит причину один раз. */
export function systemState(results: PublishedResults | undefined, system: System): { ok: boolean; reason: string } {
  if (!results) return { ok: false, reason: "результаты не загрузились" };
  const raw = system === "google" ? results.google : (results.yandex ?? "not_collected");
  return raw === "ok" ? { ok: true, reason: "" } : { ok: false, reason: REASON[raw] ?? "нет данных" };
}

export interface Totals {
  impressions: number | null;
  clicks: number | null;
  /** Сколько статей вошло в сумму и сколько всего. */
  counted: number;
  total: number;
}

/** Сумма по статьям, у которых окно системы готово. Нет ни одной готовой статьи: null, а не ноль. Системы не складываются. */
export function totals(items: PublishedResultItem[], system: System, span: Span): Totals {
  let impressions = 0, clicks = 0, counted = 0;
  for (const it of items) {
    const w = windowOf(it, system, span);
    if (w?.status === "ok" && typeof w.impressions === "number" && typeof w.clicks === "number") {
      impressions += w.impressions;
      clicks += w.clicks;
      counted += 1;
    }
  }
  return counted ? { impressions, clicks, counted, total: items.length } : { impressions: null, clicks: null, counted: 0, total: items.length };
}

/** Состояние страницы в Яндексе одной строкой. */
export function yandexIndexText(item: PublishedResultItem, fmtDate: (iso: string | null | undefined) => string): string {
  const y = item.indexing;
  if (y.state === "in_search") return `в поиске, проверено ${fmtDate(y.checked_at)}`;
  if (y.state === "not_in_search") return `в поиске не найдена, проверено ${fmtDate(y.checked_at)}${item.too_early ? "; у новой страницы первые дни это обычно" : ""}`;
  return "нет данных о странице в поиске";
}

/** В Google отдельной проверки нет: показы страницы значит, что она в поиске, а нет показов не значит «не в поиске». */
export function googleIndexText(item: PublishedResultItem, google: PublishedResults["google"] | undefined): string {
  const hidden = Object.values(item.windows).some((w) => w.status === "support_hidden");
  if (hidden) return "видит только тот, кто ведет сайт";
  if (Object.values(item.windows).some((w) => w.status === "ok" && (w.impressions ?? 0) > 0)) return "страница получала показы";
  return google === "ok" ? "показов по странице пока нет данных" : "нет данных";
}

/** Короткий вид для списка: в поиске Яндекса да, нет или неизвестно. */
export function indexShort(item: PublishedResultItem): "yes" | "no" | "unknown" {
  return item.indexing.state === "in_search" ? "yes" : item.indexing.state === "not_in_search" ? "no" : "unknown";
}

/** Причина «нет данных» у блока карточки словами. */
export const BLOCK_REASON: Record<string, string> = {
  not_collected_yet: "еще не собрано: данные появятся после ближайшего суточного сбора",
  published_after_period: "статья вышла позже этого периода",
  start_unknown: "дата начала работы не определена",
  too_early: "с начала работы прошло слишком мало дней",
  start_before_history: "период длиннее истории Search Console",
  support_hidden: "видит только тот, кто ведет сайт",
  not_connected: "источник не подключен",
  action_required: "подключение требует действия",
  no_permission: "нет права на Search Console",
  no_site: "сайт не выбран",
  error: "не получилось собрать, повторим",
  counter_not_selected: "счетчик Метрики не выбран",
  other_site: "адрес статьи не входит в выбранный сайт Search Console",
  shared_address: "тот же адрес у другой статьи: числа показаны у нее",
};

export const PERIOD_TEXT: Record<"28" | "90" | "start", string> = { "28": "28 дней", "90": "90 дней", start: "с начала работы" };
