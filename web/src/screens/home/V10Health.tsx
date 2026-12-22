import { Link } from "react-router-dom";
import type { HealthSource } from "../../api/types";
import { useApi } from "../../api/context";
import { Section } from "../../ui/Hint";
import { fmtDate } from "../../ui/kit";
import { HEALTH_STATUS, isGoogleSource } from "../siteHealthModel";
import { BlockLoading, useBlock } from "./block";

/** Найденные Вебмастером фатальные и критические проблемы: «данные свежие» не значит, что с сайтом все в порядке. */
function foundProblems(s: HealthSource): string {
  return (s.items ?? [])
    .filter((i) => (i.key === "problems_fatal" || i.key === "problems_critical") && (i.value ?? 0) > 0)
    .map((i) => `${i.label}: ${i.value}`)
    .join(" · ");
}

function HealthList({ rows }: { rows: HealthSource[] }) {
  return (
    <ul className="hm-list">{rows.map((s) => (
      <li key={s.key}><span>{s.title}</span><span className="muted small">{foundProblems(s) || HEALTH_STATUS[s.status].label}{s.observed_at ? ` · ${fmtDate(s.observed_at)}` : ""}</span></li>
    ))}</ul>
  );
}

export function V10Health({ google }: { google: { gsc: boolean; ga4: boolean } }) {
  const api = useApi();
  const q = useBlock(() => api.getSiteHealth(), [api]);
  const sources = q.status === "ready" ? q.data.sources.filter((s) => {
    if (!isGoogleSource(s.key)) return true;
    if (!google.gsc && !google.ga4) return false;
    if (s.key === "google_traffic") return google.ga4;
    return google.gsc;
  }) : [];
  // на «Обзоре» сразу видны только сбои, то, где нужно действие, и найденные проблемы; остальное по раскрытию
  const problems = sources.filter((s) => s.status === "action_required" || s.status === "error" || foundProblems(s));
  const rest = sources.filter((s) => !problems.includes(s));
  const fine = rest.filter((s) => s.status === "ok").length;
  const restTitle = [fine ? `Данные свежие: ${fine}` : "", rest.length > fine ? `другие состояния: ${rest.length - fine}` : ""].filter(Boolean).join(" · ");
  return (
    <Section title="Здоровье сайта" aside={<Link className="small" to="/health">Открыть</Link>}>
      {q.status === "loading" ? <BlockLoading rows={1} label="Загружаем состояние сайта" /> :
        q.status === "error" ? <p className="small muted">Сведения не загрузились. <button type="button" className="btn sm" onClick={q.retry}>Повторить</button></p> :
        sources.length ? <>
          {problems.length > 0 && <HealthList rows={problems} />}
          {rest.length > 0 && <details className="small" data-testid="health-ok">
            <summary>{restTitle.charAt(0).toUpperCase() + restTitle.slice(1)}</summary>
            <HealthList rows={rest} />
          </details>}
        </> : <p className="small muted">Сведений о состоянии сайта пока нет.</p>}
    </Section>
  );
}
