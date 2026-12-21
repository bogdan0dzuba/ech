import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { Section } from "../../ui/Hint";
import { fmtDate } from "../../ui/kit";
import { HEALTH_STATUS, isGoogleSource } from "../siteHealth";
import { BlockLoading, useBlock } from "./block";

export function V10Health({ google }: { google: { gsc: boolean; ga4: boolean } }) {
  const api = useApi();
  const q = useBlock(() => api.getSiteHealth(), [api]);
  const sources = q.status === "ready" ? q.data.sources.filter((s) => {
    if (!isGoogleSource(s.key)) return true;
    if (!google.gsc && !google.ga4) return false;
    if (s.key === "google_traffic") return google.ga4;
    return google.gsc;
  }) : [];
  return (
    <Section title="Здоровье сайта" aside={<Link className="small" to="/health">Открыть</Link>}>
      {q.status === "loading" ? <BlockLoading rows={1} label="Загружаем состояние сайта" /> :
        q.status === "error" ? <p className="small muted">Сведения не загрузились. <button type="button" className="btn sm" onClick={q.retry}>Повторить</button></p> :
        sources.length ? <ul className="hm-list">{sources.map((s) => (
          <li key={s.key}><span>{s.title}</span><span className="muted small">{HEALTH_STATUS[s.status].label}{s.observed_at ? ` · ${fmtDate(s.observed_at)}` : ""}</span></li>
        ))}</ul> : <p className="small muted">Сведений о состоянии сайта пока нет.</p>}
    </Section>
  );
}
