import { useId } from "react";

/**
 * Линейный график без внешних библиотек (Главная и Аналитика, B14.11, B14.13).
 * Правила чисел (AGENTS.md, «Честность»): null это пропуск, линия рвется, ноль не подставляется; ось Y от нуля, чтобы
 * рост не выглядел больше, чем есть. Для чтения с экрана рядом таблица с теми же числами.
 */
export interface ChartPoint {
  /** Дата YYYY-MM-DD или любая подпись оси X. */
  x: string;
  y: number | null;
}
export interface ChartSeries {
  key: string;
  label: string;
  /** Цвет линии: CSS-значение, например var(--accent). */
  color: string;
  points: ChartPoint[];
}

const WIDTH = 640;
const PAD = { l: 44, r: 12, t: 10, b: 26 };

const fmt = (n: number) => n.toLocaleString("ru-RU");
const dayLabel = (x: string) => (/^\d{4}-\d{2}-\d{2}$/.test(x) ? `${x.slice(8, 10)}.${x.slice(5, 7)}` : x);

/**
 * «Круглый» верх оси: 2, 4, 5, 10 × 10^n, не меньше максимума и четный, чтобы средняя линия сетки была целым числом
 * (счетные показатели: при максимуме 1 подписи «0, 1, 2», а не «0, 1, 1»; при максимуме 3 верх 4, а не 5 с серединой 2,5).
 */
export function niceMax(max: number): number {
  if (!(max > 2)) return 2;
  const p = 10 ** Math.floor(Math.log10(max));
  for (const m of [1, 2, 4, 5, 10]) {
    const c = m * p;
    if (c >= max && c % 2 === 0) return c;
  }
  return 10 * p;
}

/** Отрезки линии без пропусков: каждая непрерывная часть отдельно (null рвет линию). */
export function segments(points: ChartPoint[]): { i: number; y: number }[][] {
  const out: { i: number; y: number }[][] = [];
  let cur: { i: number; y: number }[] = [];
  points.forEach((p, i) => {
    if (p.y === null || !Number.isFinite(p.y)) {
      if (cur.length) out.push(cur);
      cur = [];
      return;
    }
    cur.push({ i, y: p.y });
  });
  if (cur.length) out.push(cur);
  return out;
}

/**
 * width: ширина системы координат (по умолчанию 640). График тянется на ширину контейнера, поэтому на узком экране
 * стоит передать ширину контейнера: подписи осей останутся читаемого размера, а не сожмутся вдвое.
 */
export function LineChart({ series, height = 200, ariaLabel, yLabel, width = WIDTH }: { series: ChartSeries[]; height?: number; ariaLabel: string; yLabel?: string; width?: number }) {
  const W = Math.max(200, width);
  const id = useId();
  const n = Math.max(0, ...series.map((s) => s.points.length));
  const values = series.flatMap((s) => s.points.map((p) => p.y)).filter((v): v is number => v !== null && Number.isFinite(v));
  const top = niceMax(values.length ? Math.max(...values) : 0);
  const iw = W - PAD.l - PAD.r;
  const ih = height - PAD.t - PAD.b;
  const x = (i: number) => PAD.l + (n <= 1 ? iw / 2 : (i * iw) / (n - 1));
  const y = (v: number) => PAD.t + ih - (v / top) * ih;
  const xs = series.find((s) => s.points.length === n)?.points.map((p) => p.x) ?? [];
  const ticks = n > 1 ? [0, Math.floor((n - 1) / 3), Math.floor(((n - 1) * 2) / 3), n - 1] : [0];
  const empty = values.length === 0;
  return (
    <figure className="chart" style={{ margin: 0 }}>
      <svg viewBox={`0 0 ${W} ${height}`} width="100%" role="img" aria-labelledby={`${id}-t`} style={{ display: "block", height: "auto" }}>
        <title id={`${id}-t`}>{ariaLabel}</title>
        {[0, 0.5, 1].map((f) => (
          <g key={f}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(top * f)} y2={y(top * f)} stroke="var(--line)" strokeWidth={1} />
            <text x={PAD.l - 6} y={y(top * f) + 4} textAnchor="end" fontSize={11} fill="var(--faint)">
              {fmt(Math.round(top * f))}
            </text>
          </g>
        ))}
        {xs.length > 0 &&
          [...new Set(ticks)].map((i) => (
            <text key={i} x={x(i)} y={height - 6} textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"} fontSize={11} fill="var(--faint)">
              {dayLabel(xs[i])}
            </text>
          ))}
        {series.map((s) =>
          segments(s.points).map((seg, k) =>
            seg.length === 1 ? (
              <circle key={`${s.key}-${k}`} cx={x(seg[0].i)} cy={y(seg[0].y)} r={2.5} fill={s.color} />
            ) : (
              <polyline
                key={`${s.key}-${k}`}
                points={seg.map((p) => `${x(p.i).toFixed(1)},${y(p.y).toFixed(1)}`).join(" ")}
                fill="none"
                stroke={s.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ),
          ),
        )}
      </svg>
      <figcaption className="row small muted" style={{ gap: 14, flexWrap: "wrap", marginTop: 6 }}>
        {series.map((s) => (
          <span key={s.key} className="row" style={{ gap: 6 }}>
            <span aria-hidden="true" style={{ display: "inline-block", width: 14, height: 3, borderRadius: 2, background: s.color }} />
            {s.label}
          </span>
        ))}
        {yLabel && <span>{yLabel}</span>}
        {empty && <span>Нет данных за этот период.</span>}
      </figcaption>
      {/* Обертка, а не класс на таблице: у таблицы width 1px не действует, и скрытая таблица раздувала страницу вширь и вниз. */}
      <div className="sr-only">
      <table>
        <caption>{ariaLabel}</caption>
        <thead>
          <tr>
            <th scope="col">Дата</th>
            {series.map((s) => (
              <th key={s.key} scope="col">
                {s.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {xs.map((d, i) => (
            <tr key={d}>
              <th scope="row">{d}</th>
              {series.map((s) => {
                const v = s.points[i]?.y;
                return <td key={s.key}>{v === null || v === undefined ? "нет данных" : fmt(v)}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </figure>
  );
}
