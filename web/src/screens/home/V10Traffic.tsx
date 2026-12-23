import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AnalyticsPeriod, DateRange } from "../../api/types";
import { fmtDate, sentence } from "../../ui/kit";
import { useStopWhy } from "../setupWhy";
import { fmtValue, periodRange, trafficBlocked } from "../analyticsModel";
import { BlockLoading, useBlock } from "./block";

export function V10Traffic({ period, range, support }: { period: AnalyticsPeriod; range: DateRange | null; support: boolean }) {
  const api = useApi();
  const rangeKey = range ? `${range.from}/${range.to}` : "";
  const q = useBlock(() => range ? api.getTrafficSources(28, { range }) : api.getTrafficSources(period === "90" ? 90 : 28),
    [api, period, rangeKey], !support && period !== "start" && (period !== "custom" || Boolean(range)));
  const t = q.status === "ready" ? q.data : null;
  const lead = useStopWhy("goals", t && trafficBlocked(t) ? t.reason : null);
  const search = ["search_yandex", "search_google", "search_other"].map((k) => t?.rows.find((r) => r.key === k)?.visits ?? null);
  const searchTotal = search.every((v) => v !== null) ? search.reduce<number>((n, v) => n + (v ?? 0), 0) : null;
  const order = ["direct", "links", "ads", "ai", "other"];
  const other = (t?.rows.filter((r) => !r.key.startsWith("search_")) ?? []).sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
  const rows = t ? [{ key: "search", label: "Поиск", visits: searchTotal }, ...other] : [];
  const total = t?.total?.visits ?? null;
  return (
    <section className="sec v10-traffic" aria-label="Источники визитов" data-testid="v10-traffic">
      <div className="panel-title"><h2>Источники визитов</h2><Link className="small" to="/analytics?tab=sources">Подробнее</Link></div>
      {support ? <p className="small muted">Разбивка источников доступна клиенту.</p> :
        period === "start" ? <p className="small muted">Для источников выберите 28 или 90 дней.</p> :
        q.status === "loading" ? <BlockLoading rows={4} label="Загружаем источники визитов" /> :
        q.status === "error" ? <p className="small muted">Источники не загрузились. <button className="btn sm" type="button" onClick={q.retry}>Повторить</button></p> :
        t && trafficBlocked(t) ? <p className="small muted">{lead ? sentence(lead.note) : trafficBlocked(t)}</p> :
        t && <>
          <p className="small muted">Яндекс Метрика, без роботов{t.period ? ` · ${periodRange(t.period, fmtDate)}` : ""}</p>
          <ul className="v10-traffic-list">
            {rows.map((r) => {
              const share = total !== null && total > 0 && r.visits !== null ? Math.min(100, r.visits * 100 / total) : null;
              return <li key={r.key} data-channel={r.key}>
                <div className="v10-traffic-row"><span>{r.label}</span><b>{fmtValue(r.visits)}</b><span className="muted">{share === null ? "—" : `${share.toLocaleString("ru-RU", { maximumFractionDigits: 1 })}%`}</span></div>
                {share !== null && <div className="v10-traffic-track"><span style={{ width: `${share}%` }} /></div>}
                {r.key === "search" && <div className="v10-search-engines">
                  {["Яндекс", "Google"].map((name, i) => <span key={name}>{name} <b>{fmtValue(search[i])}</b></span>)}
                </div>}
              </li>;
            })}
          </ul>
        </>}
    </section>
  );
}
