import type { TrafficSources } from "../../api/types";
import { fmtDate } from "../../ui/kit";
import { fmtValue, periodRange } from "../analyticsModel";

export function TrafficWindow({ traffic }: { traffic: TrafficSources }) {
  return (
    <div className="small muted">
      <p>Яндекс Метрика, визиты без роботов. Период: {traffic.period ? periodRange(traffic.period, fmtDate) : "нет данных"}.</p>
      {traffic.previous_period && <p>Период для сравнения: {periodRange(traffic.previous_period, fmtDate)}.</p>}
      <p>Последний сбор: {fmtDate(traffic.fetched_at)}.</p>
    </div>
  );
}

/** Все показатели из одного ответа Метрики за одно окно, без сложения разных источников данных. */
export function VisitComparison({ traffic }: { traffic: TrafficSources }) {
  if (!traffic.period) return null;
  const value = (key: string) => traffic.rows.find((row) => row.key === key)?.visits ?? null;
  const searchParts = [value("search_yandex"), value("search_google"), value("search_other")];
  const search = searchParts.every((n) => n !== null && Number.isFinite(n))
    ? searchParts.reduce<number>((sum, n) => sum + (n as number), 0)
    : null;
  return (
    <section className="card stack" aria-labelledby="visit-comparison">
      <h2 id="visit-comparison" className="sr-only">Сравнить визиты</h2>
      <TrafficWindow traffic={traffic} />
      <dl className="health-items">
        <div className="health-item"><dt>Все визиты</dt><dd>{fmtValue(traffic.total?.visits)}</dd></div>
        <div className="health-item"><dt>Из поиска</dt><dd>{fmtValue(search)}</dd></div>
        <div className="health-item"><dt>Из нейросетей</dt><dd>{fmtValue(value("ai"))}</dd></div>
      </dl>
      <p className="small muted">Поиск и нейросети входят в общее число визитов. Переходы из нейросетей учитываются по ссылкам на сайт и не показывают все упоминания в ответах. Замеры упоминаний и ссылок в ответах представлены отдельно в разделе «Нейросети».</p>
    </section>
  );
}
