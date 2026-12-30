import { useApi } from "../api/context";
import type { SearchSplit } from "../api/types";
import { Hint, Section } from "../ui/Hint";
import { fmtDate, useAsync } from "../ui/kit";
import { periodRange, type System } from "./analyticsModel";
import { GROWTH_NOTE, splitText } from "./searchSplitModel";

const NAMES = { yandex: "Яндекс", google: "Google" } as const;

/** Искали услугу или саму компанию: по строке на систему, вместе не складываем. Сказать нечего: блока нет. */
export function SearchSplitLines({ split, systems = ["yandex", "google"] }: { split: SearchSplit; systems?: (keyof typeof NAMES)[] }) {
  const rows = systems.flatMap((key) => { const part = split[key]; return part ? [{ key, part }] : []; });
  if (!rows.length) return null;
  const days = rows.map(({ part }) => (part.period ? periodRange(part.period, fmtDate) : ""));
  const same = days.every((d) => d === days[0]);
  return (
    <Section
      title="Искали услугу или вашу компанию"
      className="an-split"
      aside={<Hint>Переходы из поиска на весь сайт. По названию компании ищут те, кто уже знает о вас, поэтому эти переходы стоят отдельно от остальных. Яндекс таких чисел не дает: мы ищем название компании и адрес сайта в запросах сами.{split.google && " Google делит запросы сам."}</Hint>}
    >
      <ul className="an-notes">
        {rows.map(({ key, part }, i) => (
          <li key={key} data-split={key}>
            <strong>{NAMES[key]}:</strong> {splitText(key, part)}
            {part.brand_growth_only && <> {GROWTH_NOTE}</>}
            {!same && days[i] && <span className="muted"> {days[i]}</span>}
          </li>
        ))}
      </ul>
      {same && days[0] && <p className="small muted an-foot">{days[0]}</p>}
    </Section>
  );
}

/** «Аналитика»: последнее собранное окно, до 28 дней. Дополнение к плиткам: пока грузится или не загрузилось, экран полон и без него. */
export function SearchSplitNow({ system }: { system: System }) {
  const api = useApi();
  const q = useAsync(() => api.getSearchSplit(), [api]);
  if (q.status !== "ready") return null;
  return <SearchSplitLines split={q.data} systems={system === "all" ? undefined : [system]} />;
}
