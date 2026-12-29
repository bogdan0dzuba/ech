import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { HealthSource } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, sentence, useAsync } from "../ui/kit";
import { errorText } from "../errors";
import { isSeat } from "../roles";
import { useMe, useSessionOptional } from "../auth/session";
import { NUMBERS_WAIT, numbersWait, yandexState } from "../home";
import { useLoadable } from "./Connections";
import { HEALTH_STATUS, hiddenNumbers, isGoogleSource, itemValue, needsConnectLink, needsLook, periodText, reasonText, setupReason, setupText, statusLabel, waitsFirst } from "./siteHealthModel";
import type { SetupLead } from "../setupLead";
import { withContact } from "../ui/contact";
import { ConnectLink } from "./ConnectLink";
import { useSetupWhy } from "./setupWhy";
import "./Settings.css";

type Lead = Pick<SetupLead, "note" | "to" | "label"> | null;

// За подключение отвечает менеджер. Сохраняем причину без задания клиенту.
const managedReasons = new Map([
  ["verification_needed", "Права на сайт в Вебмастере не подтверждены."],
  ["google_not_connected", "Google не подключен. Подключение по желанию."],
  ["google_scope_not_granted", "Нет доступа к данным этого сервиса Google."],
]);

/** Что известно об источнике: откуда и за какие даты, причина, числа, ссылка на подключение. */
function SourceBody({ s, lead, quiet }: { s: HealthSource; lead: Lead; quiet: boolean }) {
  const state = useSessionOptional()?.state;
  const managed = state?.status === "ready" && isSeat(state.me);
  const managedReason = managed && s.status !== "ok" && s.reason ? managedReasons.get(s.reason) : null;
  const why = quiet ? null : managedReason ?? (lead ? sentence(lead.note) : reasonText(s));
  const period = periodText(s.period);
  return (
    <>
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
      <p className="small muted">
        Источник: {s.origin || "нет данных"}.{!hiddenNumbers(s) && (s.observed_at ? ` Данные на ${fmtDate(s.observed_at)}${period ? `, ${period}` : ""}.` : " Данных пока нет.")}
      </p>
      {needsConnectLink(s) && !quiet && (
        <div>
          <ConnectLink lead={lead} className="btn sm" />
        </div>
      )}
    </>
  );
}

/** lead: что сейчас делает «Настройка сайта» с этим источником; вместо просьбы сделать это руками. quiet: сайт отключен, только числа и их дата. */
export function SourceCard({ s, lead = null, quiet = false }: { s: HealthSource; lead?: Lead; quiet?: boolean }) {
  const st = HEALTH_STATUS[s.status];
  const h = `health-${s.key}`;
  return (
    <article className="card stack" aria-labelledby={h} data-source={s.key} data-status={s.status}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={h}>{s.title}</h2>
        {!quiet && <Badge tone={st.tone}>{statusLabel(s)}</Badge>}
      </div>
      <SourceBody s={s} lead={lead} quiet={quiet} />
    </article>
  );
}

/** Источник строкой списка: название и состояние видны сразу, подробности раскрываются. Неполадка раскрыта сама. */
function SourceRow({ s, lead = null }: { s: HealthSource; lead?: Lead }) {
  const st = HEALTH_STATUS[s.status];
  const h = `health-${s.key}`;
  return (
    <article className="set-item" aria-labelledby={h} data-source={s.key} data-status={s.status}>
      <details className="set-row" open={needsLook(s)}>
        <summary className="set-head">
          <h3 id={h} className="set-name">{s.title}</h3>
          <span className="set-value"><Badge tone={st.tone}>{statusLabel(s)}</Badge></span>
        </summary>
        <div className="set-body stack">
          <SourceBody s={s} lead={lead} quiet={false} />
        </div>
      </details>
    </article>
  );
}

/** Неполадки наверху, порядок остальных как у сервера. */
const troubleFirst = (list: HealthSource[]) => [...list.filter(needsLook), ...list.filter((s) => !needsLook(s))];

/** Источники, которые ждут подключения, одной карточкой вместо одинакового блока на каждый (Issue #569). */
function SetupCard({ sources, id, title }: { sources: HealthSource[]; id: string; title: string }) {
  // Без адреса сайта перечень источников и причин ничего не добавляет: одно действие (Issue #907).
  if (sources.some((s) => s.reason === "site_missing")) {
    return (
      <section className="card stack" aria-labelledby={id} data-group="setup">
        <h2 id={id}>{title}</h2>
        <p className="small">Сначала укажите сайт.</p>
        <div>
          <Link className="btn sm" to="/connect?step=site">Указать сайт</Link>
        </div>
      </section>
    );
  }
  return (
    <section className="card stack" aria-labelledby={id} data-group="setup">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={id}>{title}</h2>
      </div>
      <p className="small">Причина: {setupText(sources)}.</p>
      <p className="small muted">{sources.map((s) => s.title).join(", ")}.</p>
      <div>
        <ConnectLink className="btn sm" />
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
  const own = troubleFirst(shown.filter((s) => !isGoogleSource(s.key)));
  const google = troubleFirst(shown.filter((s) => isGoogleSource(s.key)));
  return (
    <>
      <PageHead title="Здоровье сайта" />
      {res.status === "loading" && <LoadingBlock rows={4} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <div className="stack-lg set">
          {grouped && <SetupCard sources={waiting} id="health-setup" title="Нет данных" />}
          {firstGrouped && <FirstNumbers counter={first.some((s) => s.key === "goals")} />}
          {own.length > 0 && (
            <section className="set-group" aria-labelledby="health-own">
              <h2 id="health-own" className="set-title">Сайт и Яндекс</h2>
              <div className="set-list">
                {own.map((s) => <SourceRow key={s.key} s={s} lead={setupWhy(s)} />)}
              </div>
            </section>
          )}
          {(google.length > 0 || googleGrouped) && (
            <section className="set-group" aria-labelledby="health-google-group" data-group="google">
              <h2 id="health-google-group" className="set-title">Google <span className="small muted">по желанию</span></h2>
              <div className="set-list">
                {googleGrouped && (
                  <section className="set-plain set-row" aria-labelledby="health-google-setup" data-group="setup">
                    <div className="set-head health-off">
                      <span>
                        <h3 id="health-google-setup" className="set-name">Google не подключен</h3>
                        <span className="small muted">Появятся: {googleWaiting.map((s) => s.title).join(", ")}.</span>
                      </span>
                      <ConnectLink className="nowrap" lead={{ to: "/connect", label: "Подключить" }} />
                    </div>
                  </section>
                )}
                {google.map((s) => <SourceRow key={s.key} s={s} />)}
              </div>
            </section>
          )}
          <p className="small muted">
            {res.data.site ? `Сайт: ${res.data.site}. ` : ""}
            Позиции: в Яндексе из Вебмастера, в Google из Search Console, числа не складываются. Выдачу сами не снимаем, позиции не обещаем.
          </p>
        </div>
      )}
    </>
  );
}
