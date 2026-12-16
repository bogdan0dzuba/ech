import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { MetricPeriods } from "../../api/types";
import { alignPoints, periodReason, seriesPoints, seriesUsable } from "../../home";
import { LineChart, type ChartSeries } from "../../ui/LineChart";
import { BlockError, BlockLoading, useBlock } from "./block";

const WEEKS = 13;

/**
 * «Переходы из поиска»: Яндекс и Google двумя линиями, не суммой. Точка = сумма кликов за 28 дней, закончившиеся в этот
 * день (так считают сборщики Вебмастера и Search Console). День без сбора рвет линию. Google без подключения: линии нет.
 */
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

export default function SearchChart({ google }: { google: boolean }) {
  const api = useApi();
  const [box, width] = useWidth();
  const ya = useBlock(() => api.getMetricHistory("search", WEEKS), [api]);
  const g = useBlock(() => api.getMetricHistory("google_search", WEEKS), [api], google);
  const waiting = ya.status === "loading" || g.status === "loading";
  const series: ChartSeries[] = [];
  const notes: { who: string; text: string; link: string | null }[] = [];
  const raw: { key: string; label: string; color: string; pts: ReturnType<typeof seriesPoints> }[] = [];
  if (ya.status === "ready") {
    if (seriesUsable(ya.data, "clicks")) raw.push({ key: "yandex", label: "Яндекс", color: "var(--yandex-dot)", pts: seriesPoints(ya.data, "clicks") });
    else notes.push({ who: "Яндекс", ...reasonOf(ya.data) });
  }
  if (g.status === "ready") {
    if (seriesUsable(g.data, "clicks")) raw.push({ key: "google", label: "Google", color: "var(--accent)", pts: seriesPoints(g.data, "clicks") });
    else notes.push({ who: "Google", ...reasonOf(g.data) });
  }
  alignPoints(raw.map((r) => r.pts)).forEach((pts, i) => series.push({ key: raw[i].key, label: raw[i].label, color: raw[i].color, points: pts }));
  const failed = [ya.status === "error" ? ya : null, g.status === "error" ? g : null].filter((x) => x !== null);
  return (
    <div className="stack" style={{ gap: 8 }} data-block="search-chart" ref={box}>
      <h3 style={{ fontSize: 15 }}>Переходы из поиска</h3>
      {waiting && series.length === 0 ? (
        <BlockLoading rows={3} label="Загружаем график" />
      ) : (
        <>
          {series.length > 0 && (
            <LineChart
              series={series}
              width={width}
              height={width < 480 ? 220 : 200}
              ariaLabel={`Переходы из поиска за ${WEEKS} недель: сумма переходов за 28 дней на каждую дату сбора`}
              yLabel="сумма за 28 дней на каждую дату сбора"
            />
          )}
          {notes.map((n) => (
            <p key={n.who} className="small muted" data-chart-note={n.who}>
              {n.who}: линии нет, {n.text.charAt(0).toLowerCase() + n.text.slice(1)}.
              {n.link && (
                <>
                  {" "}
                  <Link to={n.link}>Подключения</Link>
                </>
              )}
            </p>
          ))}
          {failed.map((b, i) => (
            <BlockError key={i} onRetry={b.retry} what={`график ${b === ya ? "Яндекса" : "Google"} не загрузился`} />
          ))}
        </>
      )}
      <p className="small faint">
        За {WEEKS} недель. Точка: сумма переходов за 28 дней, закончившиеся в этот день.{google ? " Яндекс и Google не складываются." : ""} День без сбора рвет линию.
      </p>
    </div>
  );
}

function reasonOf(s: { status: MetricPeriods["status"]; reason: string | null; source: string }) {
  if (s.status === "ok") return { text: "чисел за эти недели нет", link: null };
  return periodReason(s);
}
