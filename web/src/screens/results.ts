import updates from "../generated/search-updates.json";
import type { PublishedResultItem } from "../api/types";

export interface SearchUpdate { id: string; platform: "google" | "yandex"; title: string; from: string; to: string; importance: string }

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
