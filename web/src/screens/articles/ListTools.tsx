import type { ReactNode } from "react";
import { safeHttps } from "../ManualPublishing";
import { CHANNEL } from "../PublishingCard";

/** Общие части списков статей: поиск, кнопки отбора со счетчиками, порядок и метки площадок (docs/DESIGN-SYSTEM.md). */

export const channelName = (channel: string): string => (Object.hasOwn(CHANNEL, channel) ? CHANNEL[channel] : channel);

/** Площадки из данных в постоянном порядке: сайт первым, незнакомые в конце. */
export function channelsOf(found: Iterable<string>): string[] {
  const order = Object.keys(CHANNEL);
  const at = (c: string) => (order.includes(c) ? order.indexOf(c) : order.length);
  return [...new Set(found)].sort((a, b) => at(a) - at(b) || a.localeCompare(b));
}

/** Метка площадки. Есть адрес: ссылка на саму публикацию. Адрес не https: просто метка, с пояснением. */
export function PlaceTag({ channel, url, title }: { channel: string; url: string | null; title: string }) {
  const name = channelName(channel);
  const href = safeHttps(url);
  if (!href) return <span className="place-tag" title="Ссылка не указана">{name}</span>;
  return (
    <a className="place-tag" href={href} target="_blank" rel="noopener noreferrer" aria-label={`Открыть: ${name}, «${title}»`}>
      {name}<span aria-hidden="true">↗</span>
    </a>
  );
}

export interface Pick<T extends string> {
  id: T;
  label: string;
  count: number;
}

/** Отбор одной кнопкой: сколько строк за каждым вариантом, видно до нажатия. */
export function PickRow<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: Pick<T>[]; onChange: (v: T) => void }) {
  return (
    <div className="pick-row" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.id} type="button" className="chip" aria-pressed={value === o.id} onClick={() => onChange(o.id)}>
          {o.label} <span className="pick-n">{o.count}</span>
        </button>
      ))}
    </div>
  );
}

/** Поиск по названию и порядок строк. */
export function FindAndSort<T extends string>({ query, onQuery, sort, sorts, onSort }: {
  query: string; onQuery: (v: string) => void; sort: T; sorts: { id: T; label: string }[]; onSort: (v: T) => void;
}) {
  return (
    <div className="find-sort">
      <input className="input" type="search" aria-label="Найти статью по названию" placeholder="Найти по названию" value={query} onChange={(e) => onQuery(e.target.value)} />
      <select className="input" aria-label="Порядок" value={sort} onChange={(e) => onSort(e.target.value as T)}>
        {sorts.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
      </select>
    </div>
  );
}

export function ListTools({ children }: { children: ReactNode }) {
  return <div className="list-tools">{children}</div>;
}

const plain = (s: string) => s.toLocaleLowerCase("ru").replaceAll("\u0451", "\u0435").replace(/\s+/g, " ").trim();
export const titleHas = (title: string, query: string): boolean => plain(title).includes(plain(query));
export const byTitle = (a: { title: string }, b: { title: string }): number => a.title.localeCompare(b.title, "ru");

/** Порядок по дате; строки без даты всегда в конце, при любом направлении. */
export function byDate(a: string | null, b: string | null, dir: "new" | "old"): number {
  const x = a ? Date.parse(a) : NaN;
  const y = b ? Date.parse(b) : NaN;
  if (Number.isNaN(x) || Number.isNaN(y)) return Number(Number.isNaN(x)) - Number(Number.isNaN(y));
  return dir === "new" ? y - x : x - y;
}
