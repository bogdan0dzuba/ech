// Кто искал услугу, а кто саму компанию (Issue #2055, docs/SEARCH-SPLIT.md). Без React и без сети.
import type { SearchSplitPart } from "../api/types";
import { plural } from "../ui/kit";
import { fmtValue } from "./analyticsModel";

const SYSTEM = { yandex: "Яндекс", google: "Google" } as const;
const REASON: Record<string, string> = {
  few_data: "Google не делит запросы этого сайта. Так бывает, когда показов еще мало или в Search Console добавлен не весь домен.",
  no_name: "название компании слишком короткое или состоит из обычных слов, поэтому по запросам его не отличить от услуги.",
  no_title: "не знаем, как называется компания. Напишите в «О компании», в поле «Чем занимается компания», например: компания «Ромашка».",
  empty: "Яндекс не прислал запросов, по которым находят сайт.",
};
const passes = (n: number) => `${fmtValue(n)} ${plural(n, "переход", "перехода", "переходов").replace(/^\S+\s/, "")}`;

/** Одна строка: переходы по услугам и по названию компании. Чего система не сказала, то не ноль. */
export function splitText(system: keyof typeof SYSTEM, p: SearchSplitPart): string {
  if (p.status !== "ok") return REASON[p.reason ?? ""] ?? "данных пока нет.";
  const { brand_clicks: brand, other_clicks: other, total_clicks: total } = p;
  if (brand === null && other === null) return "данных пока нет.";
  const known = [
    other === null ? "по запросам об услугах числа нет" : `по запросам об услугах ${passes(other)}`,
    brand === null ? "по названию компании числа нет" : `по названию компании ${brand === 0 ? "ни одного" : fmtValue(brand)}`,
  ].join(", ");
  const rest = brand === null || other === null || total === null ? 0 : total - brand - other;
  const days = p.partial ? " Это часть месяца: за остальные дни Яндекс запросов не прислал." : "";
  return `${known}.${days}${rest > 0 ? ` Еще ${passes(rest)}: ${SYSTEM[system]} не показал, по каким запросам.` : ""}`;
}

/** Рост только за счет тех, кто и так знал компанию: результатом статей его не называем. */
export const GROWTH_NOTE = "Прибавились только переходы по названию компании: эти люди уже знали о вас. Результатом статей этот рост не считаем.";
