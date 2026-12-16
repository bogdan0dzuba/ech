import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { HealthSource } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { errorText } from "../errors";
import { HEALTH_STATUS, isGoogleSource, itemValue, needsConnectLink, periodText, reasonText, setupReason, setupText } from "./siteHealth";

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

/** Источники, которые ждут подключения, одной карточкой вместо одинакового блока на каждый (Issue #569). */
function SetupCard({ sources }: { sources: HealthSource[] }) {
  return (
    <section className="card stack" aria-labelledby="health-setup" data-group="setup">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="health-setup">Нет данных</h2>
      </div>
      <p className="small">Причина: {setupText(sources)}.</p>
      <p className="small muted">{sources.map((s) => s.title).join(", ")}.</p>
      <div>
        <Link className="btn sm" to="/connect">
          Открыть «Подключения»
        </Link>
      </div>
    </section>
  );
}

export default function SiteHealth() {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  const all = res.status === "ready" ? res.data.sources : [];
  // Два и больше источника без данных только из-за неподключенного: одна карточка. Один такой остается своим блоком.
  const waiting = all.filter((s) => setupReason(s));
  const grouped = waiting.length >= 2;
  const shown = grouped ? all.filter((s) => !setupReason(s)) : all;
  const google = shown.filter((s) => isGoogleSource(s.key));
  return (
    <>
      <PageHead
        title="Здоровье сайта"
        sub="Каждый источник отдельно, со своей датой."
      />
      {res.status === "loading" && <LoadingBlock rows={4} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <div className="stack-lg">
          <p className="small muted">
            {res.data.site ? `Сайт: ${res.data.site}. ` : ""}
            Позиции: в Яндексе из Вебмастера, в Google из Search Console. Выдачу сами не снимаем, позиции не обещаем.
          </p>
          {grouped && <SetupCard sources={waiting} />}
          <div className="health-grid">
            {shown
              .filter((s) => !isGoogleSource(s.key))
              .map((s) => (
                <SourceCard key={s.key} s={s} />
              ))}
          </div>
          {google.length > 0 && (
            <section className="stack" aria-labelledby="health-google-group" data-group="google">
              <h2 id="health-google-group">Google</h2>
              <p className="small muted">
                Отдельно от Яндекса: числа не складываются. Подключать по желанию.
              </p>
              <div className="health-grid">
                {google.map((s) => (
                  <SourceCard key={s.key} s={s} />
                ))}
              </div>
            </section>
          )}
        </div>
      )}
    </>
  );
}
