import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { niceMax } from "./LineChart";

/**
 * График по дням для «Аналитики» и Главной (Issue 865, docs/DESIGN-SYSTEM.md).
 * - Сплошная линия: выбранный период; пунктир: прошлый период той же длины, день к дню по порядку.
 * - День без чисел (null) рвет линию и штрихуется: пропуск не ноль (AGENTS.md, «Честность»).
 * - Подсказка при наведении, касании и стрелках клавиатуры: дата, число, число прошлого периода.
 * - Метки событий (публикации, правки) на оси X ведут на материал.
 * - Для чтения с экрана рядом таблица с теми же числами.
 * Ось Y от нуля; у показателей, где меньше лучше (позиция), ось перевернута: 1 сверху.
 */
export interface DayMarker {
  day: string;
  label: string;
  href?: string;
  /** publication (по умолчанию): кружок; optimization: квадрат (проверенная правка, решение 879). */
  kind?: "publication" | "optimization";
}

export interface DayChartProps {
  /** Даты дней выбранного периода YYYY-MM-DD. */
  days: string[];
  current: (number | null)[];
  /** Ряд прошлого периода по тем же номерам дней; длина может быть меньше (короткая история). */
  previous?: (number | null)[];
  previousDays?: string[];
  /** Название показателя: «Клики», «Посещения». */
  label: string;
  /** Описание графика для чтения с экрана и подписи таблицы. */
  ariaLabel: string;
  lowerIsBetter?: boolean;
  format?: (v: number) => string;
  markers?: DayMarker[];
  /** Ссылка метки внутри приложения (Link роутера); по умолчанию обычная ссылка. */
  renderMarkerLink?: (m: DayMarker) => ReactNode;
  height?: number;
}

const PAD = { l: 44, r: 14, t: 12, b: 28 };
const fmtInt = (v: number) => v.toLocaleString("ru-RU");

export function dayShort(d: string): string {
  return /^\d{4}-\d{2}-\d{2}$/.test(d) ? `${d.slice(8, 10)}.${d.slice(5, 7)}` : d;
}

/** Отрезки без пропусков и полосы пропусков (подряд идущие null) по номерам дней. */
export function runs(values: (number | null)[]): { lines: { i: number; v: number }[][]; gaps: [number, number][] } {
  const lines: { i: number; v: number }[][] = [];
  const gaps: [number, number][] = [];
  let cur: { i: number; v: number }[] = [];
  let gapStart = -1;
  values.forEach((v, i) => {
    if (v === null || !Number.isFinite(v)) {
      if (cur.length) lines.push(cur);
      cur = [];
      if (gapStart < 0) gapStart = i;
      return;
    }
    if (gapStart >= 0) gaps.push([gapStart, i - 1]);
    gapStart = -1;
    cur.push({ i, v });
  });
  if (cur.length) lines.push(cur);
  if (gapStart >= 0) gaps.push([gapStart, values.length - 1]);
  return { lines, gaps };
}

/** Шкала Y: верх «круглый», у «меньше лучше» перевернута и начинается с 1. */
export function yScale(values: number[], lowerIsBetter: boolean, top: number, bottom: number): { y: (v: number) => number; ticks: number[] } {
  const max = values.length ? Math.max(...values) : 0;
  if (lowerIsBetter) {
    const hi = Math.max(2, Math.ceil(max));
    const span = hi - 1;
    return { y: (v) => top + ((v - 1) / span) * (bottom - top), ticks: [1, 1 + span / 2, hi] };
  }
  const hi = niceMax(max);
  return { y: (v) => bottom - (v / hi) * (bottom - top), ticks: [0, hi / 2, hi] };
}

function useWidth(min = 280) {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(640);
  // ширина до первой отрисовки: без кадра шире экрана телефона
  useLayoutEffect(() => {
    const cw = ref.current?.clientWidth;
    if (cw) setW(Math.max(min, Math.round(cw)));
  }, [min]);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(min, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, [min]);
  return [ref, w] as const;
}

export function DayChart(p: DayChartProps) {
  const id = useId();
  const [boxRef, W] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  // озвучивать подсказку только при управлении стрелками: при движении мыши чтение с экрана читало бы каждый день
  const [kb, setKb] = useState(false);
  const H = p.height ?? 240;
  const n = p.days.length;
  const fmt = p.format ?? fmtInt;
  const prev = p.previous ?? [];
  const nums = [...p.current, ...prev].filter((v): v is number => v !== null && Number.isFinite(v));
  const empty = !p.current.some((v) => v !== null && Number.isFinite(v));
  const iw = W - PAD.l - PAD.r;
  const x = (i: number) => PAD.l + (n <= 1 ? iw / 2 : (i * iw) / (n - 1));
  const step = n <= 1 ? iw : iw / (n - 1);
  const { y, ticks } = yScale(nums, Boolean(p.lowerIsBetter), PAD.t, H - PAD.b);
  const cur = runs(p.current);
  const prevRuns = runs(prev.slice(0, n));
  const currentPoints = cur.lines.flat();
  const single = currentPoints.length === 1 ? currentPoints[0] : null;
  const xTicks = n > 1 ? [...new Set([0, Math.round((n - 1) / 3), Math.round(((n - 1) * 2) / 3), n - 1])] : [0];
  const markers = (p.markers ?? []).map((m) => ({ ...m, i: p.days.indexOf(m.day) })).filter((m) => m.i >= 0);

  const pick = (e: PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - r.left) / (r.width || 1)) * W;
    const i = Math.round((px - PAD.l) / (step || 1));
    setKb(false);
    setHover(Math.max(0, Math.min(n - 1, i)));
  };
  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    if (!n) return;
    setKb(true);
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      const d = e.key === "ArrowRight" ? 1 : -1;
      setHover((h) => Math.max(0, Math.min(n - 1, (h ?? (d > 0 ? -1 : n)) + d)));
    } else if (e.key === "Home" || e.key === "End") {
      e.preventDefault();
      setHover(e.key === "Home" ? 0 : n - 1);
    } else if (e.key === "Escape") setHover(null);
  };

  const h = hover !== null && hover < n ? hover : null;
  const hv = h !== null ? p.current[h] : null;
  const hp = h !== null ? prev[h] ?? null : null;
  // подсказка по другую сторону от выбранного дня, чтобы не закрывать линию рядом с ним
  const tipRight = h !== null && x(h) > W / 2;
  const tipStyle = h === null ? {} : tipRight ? { right: Math.max(4, W - x(h) + 12) } : { left: Math.min(x(h) + 12, W - 170) };

  return (
    <figure className="dchart" ref={boxRef}>
      <div className="dchart-plot">
        <svg
          width={W}
          height={H}
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-labelledby={`${id}-t`}
          tabIndex={n ? 0 : -1}
          onPointerMove={pick}
          onPointerDown={pick}
          onPointerLeave={(e) => e.pointerType === "mouse" && setHover(null)}
          onFocus={() => {
            if (single) {
              setKb(true);
              setHover(single.i);
            }
          }}
          onKeyDown={onKey}
          onBlur={() => setHover(null)}
        >
          <title id={`${id}-t`}>{p.ariaLabel}</title>
          <defs>
            <pattern id={`${id}-hatch`} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <line x1="0" y1="0" x2="0" y2="6" stroke="var(--chart-soft)" strokeWidth="1.5" />
            </pattern>
          </defs>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeWidth={1} />
              <text x={PAD.l - 6} y={y(t) + 4} textAnchor="end" className="dchart-axis">
                {fmt(Math.round(t * 10) / 10)}
              </text>
            </g>
          ))}
          {!empty &&
            cur.gaps.map(([a, b]) => (
              <rect
                key={`g${a}`}
                data-role="gap"
                x={Math.max(PAD.l, x(a) - step / 2)}
                width={Math.min(W - PAD.r, x(b) + step / 2) - Math.max(PAD.l, x(a) - step / 2)}
                y={PAD.t}
                height={H - PAD.b - PAD.t}
                fill={`url(#${id}-hatch)`}
              />
            ))}
          {n > 0 &&
            xTicks.map((i) => (
              <text key={i} x={x(i)} y={H - 8} textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"} className="dchart-axis">
                {dayShort(p.days[i])}
              </text>
            ))}
          {prevRuns.lines.map((seg, k) => seg.length === 1 ? (
            <circle key={`p${k}`} data-role="previous" cx={x(seg[0].i)} cy={y(seg[0].v)} r={2.5} fill="var(--chart-soft)" />
          ) : (
            <polyline
              key={`p${k}`}
              data-role="previous"
              points={seg.map((q) => `${x(q.i).toFixed(1)},${y(q.v).toFixed(1)}`).join(" ")}
              fill="none"
              stroke="var(--chart-soft)"
              strokeWidth={1.5}
              strokeDasharray="4 4"
              strokeLinejoin="round"
            />
          ))}
          {/* заливка под линией как в макете v10; у позиции шкала перевернута, там заливки нет */}
          {!p.lowerIsBetter && cur.lines.filter((seg) => seg.length > 1).map((seg, k) => (
            <polygon
              key={`a${k}`}
              data-role="area"
              points={`${x(seg[0].i).toFixed(1)},${H - PAD.b} ${seg.map((q) => `${x(q.i).toFixed(1)},${y(q.v).toFixed(1)}`).join(" ")} ${x(seg[seg.length - 1].i).toFixed(1)},${H - PAD.b}`}
              fill="var(--accent)"
              fillOpacity={0.08}
              stroke="none"
            />
          ))}
          {cur.lines.map((seg, k) =>
            seg.length === 1 ? (
              <circle key={`c${k}`} data-role="current" cx={x(seg[0].i)} cy={y(seg[0].v)} r={2.5} fill="var(--accent)" />
            ) : (
              <polyline
                key={`c${k}`}
                data-role="current"
                points={seg.map((q) => `${x(q.i).toFixed(1)},${y(q.v).toFixed(1)}`).join(" ")}
                fill="none"
                stroke="var(--accent)"
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ),
          )}
          {markers.map((m, k) =>
            m.kind === "optimization" ? (
              <rect key={`m${k}`} x={x(m.i) - 4} y={H - PAD.b - 4} width={8} height={8} className="dchart-mark dchart-mark-opt" data-kind="optimization" />
            ) : (
              <circle key={`m${k}`} cx={x(m.i)} cy={H - PAD.b} r={4} className="dchart-mark" data-kind="publication" />
            ),
          )}
          {h !== null && (
            <g pointerEvents="none">
              <line x1={x(h)} x2={x(h)} y1={PAD.t} y2={H - PAD.b} stroke="var(--line-strong, var(--muted))" strokeWidth={1} />
              {hv !== null && <circle cx={x(h)} cy={y(hv)} r={4} fill="var(--accent)" stroke="var(--surface)" strokeWidth={2} />}
              {hp !== null && <circle cx={x(h)} cy={y(hp)} r={3} fill="var(--chart-soft)" />}
            </g>
          )}
        </svg>
        {h !== null && (
          <div className="dchart-tip" role={kb ? "status" : undefined} aria-live={kb ? "polite" : "off"} style={tipStyle} data-side={tipRight ? "left" : "right"}>
            <div className="dchart-tip-day">{dayShort(p.days[h])}</div>
            <div>
              {p.label}: <b>{hv === null ? "нет данных" : fmt(hv)}</b>
            </div>
            {p.previous && (
              <div className="muted">
                Прошлый период{p.previousDays?.[h] ? ` (${dayShort(p.previousDays[h])})` : ""}: {hp === null ? "нет данных" : fmt(hp)}
              </div>
            )}
            {markers
              .filter((m) => m.i === h)
              .map((m) => (
                <div key={m.label} className="dchart-tip-mark">
                  {m.label}
                </div>
              ))}
          </div>
        )}
      </div>
      <figcaption className="dchart-legend">
        <span className="dchart-key">
          <span className="dchart-swatch" aria-hidden="true" />
          {p.label}
        </span>
        {p.previous && (
          <span className="dchart-key">
            <span className="dchart-swatch dchart-swatch-prev" aria-hidden="true" />
            Прошлый период
          </span>
        )}
        {!empty && cur.gaps.length > 0 && (
          <span className="dchart-key">
            <span className="dchart-swatch dchart-swatch-gap" aria-hidden="true" />
            Нет данных
          </span>
        )}
        {markers.some((m) => m.kind !== "optimization") && (
          <span className="dchart-key">
            <span className="dchart-swatch dchart-swatch-mark" aria-hidden="true" />
            Публикации
          </span>
        )}
        {markers.some((m) => m.kind === "optimization") && (
          <span className="dchart-key">
            <span className="dchart-swatch dchart-swatch-mark dchart-swatch-opt" aria-hidden="true" />
            Правки
          </span>
        )}
        {empty && <span>Нет данных за этот период.</span>}
      </figcaption>
      {single && <p className="small muted" data-role="single-point">{dayShort(p.days[single.i])}: {p.label} — {fmt(single.v)}.{n > 1 ? " В выбранном периоде есть данные только за один день." : ""}</p>}
      {markers.length > 0 && (
        <details className="dchart-marks">
          <summary>Публикации и правки за период: {markers.length}</summary>
          <ul>
            {markers.map((m, k) => (
              <li key={`l${k}`}>
                <span className="muted">{dayShort(m.day)}</span> {m.href ? (p.renderMarkerLink ? p.renderMarkerLink(m) : <a href={m.href}>{m.label}</a>) : m.label}
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="sr-only">
        <table>
          <caption>{p.ariaLabel}</caption>
          <thead>
            <tr>
              <th scope="col">Дата</th>
              <th scope="col">{p.label}</th>
              {p.previous && <th scope="col">Прошлый период</th>}
            </tr>
          </thead>
          <tbody>
            {p.days.map((d, i) => {
              const v = p.current[i];
              const pv = prev[i];
              return (
                <tr key={d}>
                  <th scope="row">{d}</th>
                  <td>{v === null || v === undefined ? "нет данных" : fmt(v)}</td>
                  {p.previous && <td>{pv === null || pv === undefined ? "нет данных" : fmt(pv)}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
