import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { MetricPeriod, MetricPeriods } from "../../api/types";
import { alignPoints, dayPoints, daysUsable, PERIOD_LABEL, periodReason, rangeText, reasonInline } from "../../home";
import { LineChart, type ChartSeries } from "../../ui/LineChart";
import { BlockError, BlockLoading, type Block } from "./block";

/** Ширина контейнера для системы координат графика: на телефоне подписи осей не сжимаются. */
function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement | null>(null);
  const [w, setW] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([e]) => setW(Math.round(Math.min(640, Math.max(280, e.contentRect.width)))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

type PeriodBlock = Block<MetricPeriods> & { retry: () => void };
const dataOf = (b: PeriodBlock): MetricPeriods | undefined => (b.status === "ready" ? b.data : b.status === "loading" ? b.data : undefined);

/**
 * «Переходы из поиска» по дням выбранного периода (Issue #808): Яндекс и Google двумя линиями, не суммой. Точка = число
 * переходов за один день; те же ответы /api/site/health/periods, что у плиток выше, значит те же дни и тот же период.
 * День без данных рвет линию, нулем не считается. Google без подключения: линии нет, причина словами.
 */
export default function SearchChart({ google, period, search, gsearch }: { google: boolean; period: MetricPeriod; search: PeriodBlock; gsearch: PeriodBlock }) {
  const [box, width] = useWidth();
  const ya = dataOf(search);
  const g = google ? dataOf(gsearch) : undefined;
  const waiting = search.status === "loading" || (google && gsearch.status === "loading");
  const series: ChartSeries[] = [];
  const notes: { who: string; text: string; link: string | null }[] = [];
  const raw: { key: string; label: string; color: string; pts: ReturnType<typeof dayPoints> }[] = [];
  if (ya) {
    if (daysUsable(ya, "clicks")) raw.push({ key: "yandex", label: "Яндекс", color: "var(--yandex-dot)", pts: dayPoints(ya, "clicks") });
    else if (search.status === "ready") notes.push({ who: "Яндекс", ...reasonOf(ya) });
  }
  if (g) {
    if (daysUsable(g, "clicks")) raw.push({ key: "google", label: "Google", color: "var(--accent)", pts: dayPoints(g, "clicks") });
    else if (gsearch.status === "ready") notes.push({ who: "Google", ...reasonOf(g) });
  }
  alignPoints(raw.map((r) => r.pts)).forEach((pts, i) => series.push({ key: raw[i].key, label: raw[i].label, color: raw[i].color, points: pts }));
  const range = series.length && series[0].points.length ? rangeText(series[0].points[0].x, series[0].points[series[0].points.length - 1].x) : null;
  const failed = [search.status === "error" ? search : null, google && gsearch.status === "error" ? gsearch : null].filter((x) => x !== null);
  const span = period === "start" ? "с начала работы" : `за ${PERIOD_LABEL[period]}`;
  return (
    <div className="stack" style={{ gap: 8 }} data-block="search-chart" ref={box}>
      <h3 style={{ fontSize: 15 }}>Переходы из поиска по дням</h3>
      {waiting && series.length === 0 ? (
        <BlockLoading rows={3} label="Загружаем график" />
      ) : (
        <>
          {series.length > 0 && (
            <div className={waiting ? "home-stale" : undefined}>
              <LineChart
                series={series}
                width={width}
                height={width < 480 ? 220 : 200}
                ariaLabel={`Переходы из поиска по дням ${span}${range ? `, ${range}` : ""}`}
                yLabel="переходов за день"
              />
            </div>
          )}
          {notes.map((n) => (
            <p key={n.who} className="small muted" data-chart-note={n.who}>
              {n.who}: линии нет, {reasonInline(n.text)}.
              {n.link && (
                <>
                  {" "}
                  <Link to={n.link}>Подключения</Link>
                </>
              )}
            </p>
          ))}
          {failed.map((b, i) => (
            <BlockError key={i} onRetry={b.retry} what={`график ${b === search ? "Яндекса" : "Google"} не загрузился`} />
          ))}
        </>
      )}
      <p className="small faint" data-role="chart-note">
        {range ? `${range}, ` : ""}те же дни, что у чисел выше. Точка: переходы за один день.{google ? " Яндекс и Google не складываются." : ""} День без данных рвет линию, нулем не считается.
      </p>
    </div>
  );
}

function reasonOf(p: MetricPeriods) {
  if (p.status === "ok" || p.reason === "incomplete_period" || p.reason === "history_short") return { text: "чисел по дням за этот период нет", link: null };
  return periodReason(p);
}
