import updates from "../generated/search-updates.json";
import type { PublishedResultItem, PublishedResults, ResultSpan, ResultWindow } from "../api/types";

export interface SearchUpdate { id: string; platform: "google" | "yandex"; title: string; from: string; to: string; importance: string }

export const SPAN_LABEL: Record<ResultSpan, string> = {
  before7: "До выхода, 7 дней",
  after7: "После выхода, 7 дней",
  before28: "До выхода, 28 дней",
  after28: "После выхода, 28 дней",
};
export const SPAN_ORDER: ResultSpan[] = ["before7", "after7", "before28", "after28"];

const REASON: Record<string, string> = {
  not_connected: "Google не подключен",
  action_required: "Подключение Google требует действия",
  no_permission: "Нет права на Search Console",
  no_site: "Не выбран сайт Search Console",
  other_site: "Адрес статьи не относится к выбранному сайту Search Console",
  unsupported_url: "Адрес статьи нельзя проверить в Search Console (якорь или нестандартная запись)",
};

const num = (n: number) => n.toLocaleString("ru-RU");
const dec = (n: number, digits: number) => n.toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });

/** Подпись значения одного отрезка. «Нет данных» и «рано судить» это слова, а не нули. */
export function windowText(w: ResultWindow, fmtDate: (iso: string | null | undefined) => string): string {
  switch (w.status) {
    case "ok": {
      const part = (label: string, v: number | null) => (v == null ? `${label} нет данных` : `${label} ${num(v)}`);
      return [
        part("показы", w.impressions), part("клики", w.clicks),
        w.ctr == null ? "доля кликов нет данных" : `доля кликов ${dec(w.ctr, 2)}%`,
        w.position == null ? "средняя позиция нет данных" : `средняя позиция ${dec(w.position, 1)}`,
      ].join(" · ");
    }
    case "no_rows": return "Google не вернул данных за этот период";
    case "pending": return w.ready_on ? `Ждем окончательных данных, будут с ${fmtDate(w.ready_on)}` : "Еще не получено, собираем раз в сутки";
    case "error": return "Не удалось получить данные, повторим";
    case "too_early": return "Рано судить";
    case "support_hidden": return "Видит только тот, кто ведет сайт";
    default: return REASON[w.reason ?? ""] ?? "Нет данных";
  }
}

/** Страница получала показы в Google: хотя бы в одном отрезке показы больше нуля. Иначе ничего не утверждаем. */
export function googleHadImpressions(item: PublishedResultItem): boolean {
  return Object.values(item.windows).some((w) => w.status === "ok" && (w.impressions ?? 0) > 0);
}

/** Самая свежая дата получения чисел Google по статье или null. */
export function latestFetch(item: PublishedResultItem): string | null {
  const dates = Object.values(item.windows).map((w) => w.fetched_at).filter((d): d is string => !!d);
  return dates.length ? dates.sort().at(-1)! : null;
}

export const MAX_UPDATES = 4;

/** Обновления поиска (справочник /obnovleniya/), пересекающиеся с периодом: от начала 28 дней до выхода до конца 28 дней
 * после. Сначала значимые, затем по дате; сколько не поместилось, говорит `more`. */
export function updatesDuring(item: PublishedResultItem, list: SearchUpdate[] = updates as SearchUpdate[]): { shown: SearchUpdate[]; more: number } {
  return updatesBetween(item.windows.before28.from, item.windows.after28.to, list);
}

/** Обновления поиска, пересекающиеся с отрезком дат from..to (ГГГГ-ММ-ДД): сначала значимые, затем по дате. */
export function updatesBetween(from: string, to: string, list: SearchUpdate[] = updates as SearchUpdate[]): { shown: SearchUpdate[]; more: number } {
  const hit = list
    .filter((u) => u.from <= to && u.to >= from)
    .sort((a, b) => Number(b.importance === "major") - Number(a.importance === "major") || a.from.localeCompare(b.from));
  return { shown: hit.slice(0, MAX_UPDATES), more: Math.max(0, hit.length - MAX_UPDATES) };
}

export function resultsByArticle(r: PublishedResults | undefined): Map<string, PublishedResultItem> {
  return new Map((r?.items ?? []).map((i) => [i.article_id, i]));
}
