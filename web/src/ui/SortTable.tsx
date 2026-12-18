import { useMemo, useState, type ReactNode } from "react";

/**
 * Таблица с сортировкой по столбцам (Аналитика: страницы, запросы; Статьи; Issue 865, docs/DESIGN-SYSTEM.md).
 * - Нажатие на заголовок сортирует, повторное меняет направление; aria-sort для чтения с экрана.
 * - «Нет данных» (null) всегда в конце, при любом направлении: пропуск не ноль и не наименьшее значение.
 * - Широкая таблица прокручивается внутри своей рамки, а не всей страницей (телефон).
 */
export interface SortColumn<T> {
  key: string;
  label: string;
  /** Значение для сортировки; null = нет данных. */
  value: (row: T) => number | string | null;
  /** Ячейка; по умолчанию число по-русски или текст, null = «нет данных». */
  render?: (row: T) => ReactNode;
  numeric?: boolean;
  /** Подсказка к заголовку: как считается столбец. */
  title?: string;
  /** Первое направление сортировки этого столбца (у позиции asc: меньше лучше). */
  firstDir?: "asc" | "desc";
}

export interface SortState {
  key: string;
  dir: "asc" | "desc";
}

export function sortRows<T>(rows: T[], col: SortColumn<T> | undefined, dir: "asc" | "desc"): T[] {
  if (!col) return rows;
  const sign = dir === "asc" ? 1 : -1;
  return rows
    .map((r, i) => ({ r, i, v: col.value(r) }))
    .sort((a, b) => {
      if (a.v === null && b.v === null) return a.i - b.i;
      if (a.v === null) return 1;
      if (b.v === null) return -1;
      const c = typeof a.v === "number" && typeof b.v === "number" ? a.v - b.v : String(a.v).localeCompare(String(b.v), "ru");
      return c === 0 ? a.i - b.i : sign * c;
    })
    .map((x) => x.r);
}

function cell<T>(c: SortColumn<T>, row: T): ReactNode {
  if (c.render) return c.render(row);
  const v = c.value(row);
  if (v === null) return <span className="muted">нет данных</span>;
  return typeof v === "number" ? v.toLocaleString("ru-RU") : v;
}

export function SortTable<T>({
  rows,
  columns,
  rowKey,
  initial,
  caption,
  empty,
  limit,
}: {
  rows: T[];
  columns: SortColumn<T>[];
  rowKey: (row: T) => string;
  initial?: SortState;
  /** Подпись для чтения с экрана. */
  caption: string;
  empty?: ReactNode;
  /** Сколько строк показать до «Показать все». */
  limit?: number;
}) {
  const [sort, setSort] = useState<SortState | null>(initial ?? null);
  const [all, setAll] = useState(false);
  const col = columns.find((c) => c.key === sort?.key);
  const sorted = useMemo(() => sortRows(rows, col, sort?.dir ?? "desc"), [rows, col, sort?.dir]);
  const shown = limit && !all ? sorted.slice(0, limit) : sorted;
  const toggle = (c: SortColumn<T>) =>
    setSort((s) => (s?.key === c.key ? { key: c.key, dir: s.dir === "asc" ? "desc" : "asc" } : { key: c.key, dir: c.firstDir ?? (c.numeric ? "desc" : "asc") }));

  if (!rows.length) return <p className="muted small">{empty ?? "Нет данных за этот период."}</p>;
  return (
    <div className="stable-wrap">
      <table className="stable">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = sort?.key === c.key;
              return (
                <th
                  key={c.key}
                  scope="col"
                  className={c.numeric ? "num" : undefined}
                  aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : "none"}
                >
                  <button type="button" className="stable-sort" onClick={() => toggle(c)} title={c.title}>
                    {c.label}
                    <span aria-hidden="true" className="stable-arrow">
                      {active ? (sort!.dir === "asc" ? "\u2191" : "\u2193") : "\u2195"}
                    </span>
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {shown.map((r) => (
            <tr key={rowKey(r)}>
              {columns.map((c, i) =>
                i === 0 ? (
                  <th key={c.key} scope="row" className={c.numeric ? "num" : undefined}>
                    {cell(c, r)}
                  </th>
                ) : (
                  <td key={c.key} className={c.numeric ? "num" : undefined} data-label={c.label}>
                    {cell(c, r)}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {limit && sorted.length > limit && (
        <button type="button" className="btn ghost sm stable-more" onClick={() => setAll((a) => !a)} aria-expanded={all}>
          {all ? "Свернуть" : `Показать все (${sorted.length})`}
        </button>
      )}
    </div>
  );
}
