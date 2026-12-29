// Кто искал услугу, а кто саму компанию (Issue #2055, docs/SEARCH-SPLIT.md). Без React и без сети.
import type { SearchSplitPart } from "../api/types";
import { plural } from "../ui/kit";
import { fmtValue } from "./analyticsModel";

const SYSTEM = { yandex: "Яндекс", google: "Google" } as const;
const REASON: Record<string, string> = {
  few_data: "Google делит запросы только у сайтов, которые часто показывает в поиске. У этого сайта показов пока мало.",
  no_name: "название компании состоит из обычных слов, поэтому по запросам его не отличить от услуги.",
  empty: "Яндекс пока не прислал запросов, по которым находят сайт.",
};
const passes = (n: number) => `${fmtValue(n)} ${plural(n, "переход", "перехода", "переходов").replace(/^\S+\s/, "")}`;

/** Одна строка: переходы по услугам и по названию компании. Чего система не сказала, то не ноль. total: все переходы за те же дни. */
export function splitText(system: keyof typeof SYSTEM, p: SearchSplitPart, total: number | null = p.total_clicks): string {
  if (p.status !== "ok") return REASON[p.reason ?? ""] ?? "данных пока нет.";
  const { brand_clicks: brand, other_clicks: other } = p;
  if (brand === null && other === null) return "данных пока нет.";
  const known = [
    other === null ? "по запросам об услугах числа нет" : `по запросам об услугах ${passes(other)}`,
    brand === null ? "по названию компании числа нет" : `по названию компании ${brand === 0 ? "ни одного" : fmtValue(brand)}`,
  ].join(", ");
  const rest = brand === null || other === null || total === null ? 0 : total - brand - other;
  return `${known}.${rest > 0 ? ` Еще ${passes(rest)}: ${SYSTEM[system]} не показал, по каким запросам.` : ""}`;
}

/** Рост только за счет тех, кто и так знал компанию: результатом статей его не называем. */
export const GROWTH_NOTE = "Прибавились только переходы по названию компании: эти люди уже знали о вас. Результатом статей этот рост не считаем.";
