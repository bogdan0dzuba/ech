import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { HealthSource } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, sentence, useAsync } from "../ui/kit";
import { errorText } from "../errors";
import { useMe } from "../auth/session";
import { NUMBERS_WAIT, numbersWait, yandexState } from "../home";
import { useLoadable } from "./Connections";
import { HEALTH_STATUS, isGoogleSource, itemValue, needsConnectLink, periodText, reasonText, setupReason, setupText, waitsFirst } from "./siteHealthModel";
import type { SetupLead } from "../setupLead";
import { withContact } from "../ui/contact";
import { useSetupWhy } from "./setupWhy";

/** lead: что сейчас делает «Настройка сайта» с этим источником; вместо просьбы сделать это руками. quiet: сайт отключен, только числа и их дата. */
export function SourceCard({ s, lead = null, quiet = false }: { s: HealthSource; lead?: Pick<SetupLead, "note" | "to" | "label"> | null; quiet?: boolean }) {
  const st = HEALTH_STATUS[s.status];
  const why = quiet ? null : lead ? sentence(lead.note) : reasonText(s);
  const period = periodText(s.period);
  const h = `health-${s.key}`;
  return (
    <article className="card stack" aria-labelledby={h} data-source={s.key} data-status={s.status}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={h}>{s.title}</h2>
        {!quiet && <Badge tone={st.tone}>{st.label}</Badge>}
      </div>
      <p className="small muted">
        Источник: {s.origin || "нет данных"}. {s.observed_at ? `Данные на ${fmtDate(s.observed_at)}` : "Данных пока нет"}
        {s.observed_at && period ? `, ${period}` : ""}.
      </p>
      {why && <p className="small">{withContact(why)}</p>}
      {s.note && !quiet && <p className="small muted">{s.note}</p>}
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
      {needsConnectLink(s) && !quiet && (
        <div>
          <Link className="btn sm" to={lead?.to ?? "/connect"}>
            {lead?.label ?? "Открыть «Подключения»"}
          </Link>
        </div>
      )}
    </article>
  );
}

/** Источники, которые ждут подключения, одной карточкой вместо одинакового блока на каждый (Issue #569). */
function SetupCard({ sources, id, title, why = true }: { sources: HealthSource[]; id: string; title: string; why?: boolean }) {
  return (
    <section className="card stack" aria-labelledby={id} data-group="setup">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={id}>{title}</h2>
      </div>
      {why && <p className="small">Причина: {setupText(sources)}.</p>}
      <p className="small muted">{sources.map((s) => s.title).join(", ")}.</p>
      <div>
        <Link className="btn sm" to="/connect">
          Открыть «Подключения»
        </Link>
      </div>
    </section>
  );
}

/** Одна строка вместо одинаковых пустых карточек (Issue #1206). counter: среди них есть числа Метрики, им нужен счетчик на сайте. */
function FirstNumbers({ counter }: { counter: boolean }) {
  const api = useApi();
  const me = useMe();
  const yandexOn = yandexState(me) === "on";
  const setup = useLoadable(() => api.getSiteSetup(), counter && yandexOn);
  if (counter && yandexOn && setup.status === "loading") return null;
  const wait = counter && me.site ? numbersWait(me, setup.status === "ready" ? setup.data : null) : "collect";
  return <p className="muted" role="status" data-group="first">{NUMBERS_WAIT[wait]}</p>;
}

/** Google без подключения: это по желанию (решение 110), поэтому такие источники собираются в разделе «Google», а не наверху. */
const googleOptional = (s: HealthSource) => isGoogleSource(s.key) && setupReason(s) === "google_not_connected";

export default function SiteHealth() {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  const all = res.status === "ready" ? res.data.sources : [];
  const setupWhy = useSetupWhy(all);
  // Два и больше источника без данных только из-за неподключенного: одна карточка. Один такой остается своим блоком.
  // Нет сайта или Яндекса: карточка наверху. Не подключен только Google: своя карточка в разделе «Google».
  const waiting = all.filter((s) => setupReason(s) && !googleOptional(s));
  const googleWaiting = all.filter(googleOptional);
  const grouped = waiting.length >= 2;
  const googleGrouped = googleWaiting.length >= 2;
  const first = all.filter((s) => waitsFirst(s) && !isGoogleSource(s.key));
  // Доступ к Яндексу отвалился: это неполадка, а не ожидание первого сбора
  const firstGrouped = first.length >= 2 && !all.some((s) => s.key === "connection" && (s.status === "action_required" || s.status === "error"));
  const hidden = new Set([...(firstGrouped ? first : []), ...(grouped ? waiting : []), ...(googleGrouped ? googleWaiting : [])]);
  const shown = all.filter((s) => !hidden.has(s));
  const google = shown.filter((s) => isGoogleSource(s.key));
  return (
    <>
      <PageHead
        title="Здоровье сайта"
      />
      {res.status === "loading" && <LoadingBlock rows={4} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <div className="stack-lg">
          <p className="small muted">
            {res.data.site ? `Сайт: ${res.data.site}. ` : ""}
            Позиции: в Яндексе из Вебмастера, в Google из Search Console. Выдачу сами не снимаем, позиции не обещаем.
          </p>
          {grouped && <SetupCard sources={waiting} id="health-setup" title="Нет данных" />}
          {firstGrouped && <FirstNumbers counter={first.some((s) => s.key === "goals")} />}
          <div className="health-grid">
            {shown
              .filter((s) => !isGoogleSource(s.key))
              .map((s) => (
                <SourceCard key={s.key} s={s} lead={setupWhy(s)} />
              ))}
          </div>
          {(google.length > 0 || googleGrouped) && (
            <section className="stack" aria-labelledby="health-google-group" data-group="google">
              <h2 id="health-google-group">Google</h2>
              <p className="small muted">
                Отдельно от Яндекса: числа не складываются. Подключать по желанию.
              </p>
              {googleGrouped && <SetupCard sources={googleWaiting} id="health-google-setup" title="Google не подключен" why={false} />}
              {google.length > 0 && (
                <div className="health-grid">
                  {google.map((s) => (
                    <SourceCard key={s.key} s={s} />
                  ))}
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </>
  );
}
