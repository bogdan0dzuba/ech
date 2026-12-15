import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { HealthSource } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { errorText } from "../errors";
import { HEALTH_STATUS, itemValue, needsConnectLink, periodText, reasonText } from "./siteHealth";

function SourceCard({ s }: { s: HealthSource }) {
  const st = HEALTH_STATUS[s.status];
  const why = reasonText(s);
  const period = periodText(s.period);
  const h = `health-${s.key}`;
  return (
    <article className="card stack" aria-labelledby={h} data-source={s.key} data-status={s.status}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={h}>{s.title}</h2>
        <Badge tone={st.tone}>{st.label}</Badge>
      </div>
      <p className="small muted">
        Источник: {s.origin || "нет данных"}. {s.observed_at ? `Данные на ${fmtDate(s.observed_at)}` : "Данных пока нет"}
        {s.observed_at && period ? `, ${period}` : ""}.
      </p>
      {why && <p className="small">{why}</p>}
      {s.note && <p className="small muted">{s.note}</p>}
      {s.items.length > 0 && (
        <dl className="health-items">
          {s.items.map((i) => (
            <div key={i.key} className="health-item">
              <dt className="small muted">{i.label}</dt>
              <dd>{itemValue(i)}</dd>
            </div>
          ))}
        </dl>
      )}
      {needsConnectLink(s) && (
        <div>
          <Link className="btn sm" to="/connect">
            Открыть «Подключения»
          </Link>
        </div>
      )}
    </article>
  );
}

export default function SiteHealth() {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  return (
    <>
      <PageHead
        title="Здоровье сайта"
        sub="Каждый источник показан отдельно, со своей датой. Сбой одного не скрывает другие. Если данных нет, так и написано."
      />
      {res.status === "loading" && <LoadingBlock rows={4} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <div className="stack-lg">
          <p className="small muted">
            {res.data.site ? `Сайт: ${res.data.site}. ` : ""}
            Позиции в поиске берутся только из Яндекс Вебмастера вашего сайта: поисковую выдачу мы сами не снимаем и позиции не обещаем.
          </p>
          <div className="health-grid">
            {res.data.sources.map((s) => (
              <SourceCard key={s.key} s={s} />
            ))}
          </div>
        </div>
      )}
    </>
  );
}
