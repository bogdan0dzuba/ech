import { lazy, Suspense, type ReactNode, type Ref } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { Project, SiteSummary } from "../api/types";
import { useMe } from "../auth/session";
import { googleVisible } from "../google";
import { hasSection } from "../roles";
import { needed } from "../screenLoad";
import { Badge, fmtDate } from "../ui/kit";
import { SiteConnections } from "./SiteConnections";
import { ALL_CONNECTED, reportNote, SERVICE_STATE, SERVICES, servicesLine, siteGaps, type SiteStep, siteStep, siteTariff, visitsChange } from "./siteNext";
import { SiteReport } from "./SiteReport";
import type { SiteRows } from "./useSiteRows";
import "./MySites.css";

// Окно тарифа только у сотрудника: клиенту его код не грузим
const PlanPanel = lazy(() => needed(() => import("../admin/ServicePackage")));

/** Подписи столбцов: одни и те же в «Моих сайтах» и «Клиентах». */
export function SiteColumns({ first }: { first: string }) {
  return <div className="site-columns" aria-hidden="true">
    <span>{first}</span><span>Тариф</span><span>Визиты за неделю, без роботов</span><span>Отчет в Telegram</span><span>Подключения</span>
  </div>;
}

/** Следующий шаг сайта. Чужой сайт только для просмотра: действия внутри его кабинета не предлагаем. */
export function useStep() {
  const me = useMe();
  return (site: SiteSummary | undefined, p: Project): SiteStep | undefined => site && forRole(siteStep(site, p, me), p);
}

/** Остальные дела сотрудника по сайту, те же правила. */
export function useGaps() {
  const me = useMe();
  return (site: SiteSummary | undefined, p: Project): SiteStep[] => site ? siteGaps(site, p, me).map((s) => forRole(s, p)) : [];
}

const forRole = (step: SiteStep, p: Project): SiteStep => p.role === "team_viewer" && !step.action?.account ? { text: step.text } : step;

/**
 * Строка сайта: кто, тариф, визиты, отчет, подключения и действия. Одна на «Мои сайты» и «Клиенты», отличается только началом
 * строки (`children`) и ее кнопками (`actions`); отчет, подключения и тариф раскрываются под ней.
 */
export function SiteRow({ project: p, site, name, rows, closed = false, children, actions, after, rowRef, onPlan, onChats, onInvite }: {
  project: Project;
  site: SiteSummary | undefined;
  /** Домен или имя: им подписаны кнопки строки. */
  name: string;
  rows: SiteRows;
  /** Сайт сотруднику не открыт: числа только в кабинете клиента. */
  closed?: boolean;
  children: ReactNode;
  actions: ReactNode;
  after?: ReactNode;
  rowRef?: Ref<HTMLElement>;
  onPlan: () => void;
  onChats: () => void;
  onInvite: () => void;
}) {
  const me = useMe();
  const { busy, opened, toggle, close, choose } = rows;
  const staff = me.platform_role !== "client";
  const view = p.role === "team_viewer";
  // Тариф назначает раздел «ДДС и финансы»; без него ссылка ведет в карточку клиента
  const canPlan = staff && hasSection(me, "clients") && hasSection(me, "finance");
  // Пункт, которого у человека в «Подключениях» нет, не предлагаем: Google включает сервер.
  const shownService = (key: string, s: SiteSummary) => key !== "google" || googleVisible(me) || s.services.google !== "off";
  /** Подключения одной строкой: что именно, видно по нажатию. */
  const working = (s: SiteSummary) =>
    servicesLine(SERVICES.filter((x) => shownService(x.key, s)).map((x) => ({ name: x.name, state: s.services[x.key] })), staff);
  const connected = (s: SiteSummary) => working(s) === ALL_CONNECTED ? <Badge tone="ok">{ALL_CONNECTED}</Badge> : working(s);

  function facts(site: SiteSummary) {
    const plan = siteTariff(site.package);
    // участнику сервер тариф может не показать; что его нет, говорит только шаг no_package
    const hidden = !staff && p.role !== "owner" && site.next.code !== "no_package";
    const text = plan ? <>{plan.title} <small>{plan.until}</small></> : <small>{hidden ? "нет данных" : "не назначен"}</small>;
    const change = site.visits && visitsChange(site.visits);
    const note = site.report && reportNote(site.report);
    // Отчет еще никуда не приходил: сотруднику вместо пояснения сразу действие (группа, где он ведет клиента)
    const offer = staff && p.role === "owner" && site.report !== null && !site.report.auto && !site.report.sent_at && !site.report.problem;
    return <>
      <div className={`site-fact${plan?.warn ? " warn" : ""}`}><span>Тариф: </span>
        {canPlan ? <button type="button" className="site-report-open" aria-label={`Тариф ${name}: ${plan ? `${plan.title}, ${plan.until}` : "не назначен"}`} aria-expanded={opened(p.id, "plan")}
          onClick={() => toggle(p.id, "plan")}>{plan ? text : "Назначить тариф"}</button>
          : staff && hasSection(me, "clients") ? <Link to={`/admin/clients/${encodeURIComponent(p.id)}`}>{text}</Link> : text}</div>
      <div className="site-fact site-visits" title={site.visits ? `Неделя с ${fmtDate(site.visits.week_start)}, без роботов` : undefined}><span>Визиты за неделю, без роботов: </span>
        {site.visits ? <><b>{site.visits.count.toLocaleString("ru-RU")}</b> {change && <small>{change}</small>}</> : <small>{closed ? "в кабинете клиента" : "нет данных"}</small>}
      </div>
      <div className={`site-fact site-bot${note?.warn ? " warn" : ""}`}>
        {(site.services.yandex !== "off" || (site.report && !offer && staff && p.role === "owner")) && !view ? <button type="button" className="site-report-open" aria-label={`Отчет ${name}`} aria-expanded={opened(p.id, "report")}
          onClick={() => toggle(p.id, "report")}>Отчет</button> : <span>Отчет: </span>}
        {offer ? <button type="button" className="site-report-open" aria-label={`Подключить группу Telegram для отчета ${name}`} aria-expanded={opened(p.id, "report")}
          onClick={() => toggle(p.id, "report")}>+ Группа Telegram</button> : note && <small>{note.text}</small>}</div>
      <ul className="site-services" aria-label="Подключения">
        <li>{view ? <span className="small">{connected(site)}</span> : <button type="button" className="site-report-open" aria-expanded={opened(p.id, "links")} aria-label={`Подключения ${name}: ${working(site)}`}
          onClick={() => toggle(p.id, "links")}>{connected(site)}</button>}</li>
        {SERVICES.filter((s) => shownService(s.key, site) && ["act", "unknown"].includes(site.services[s.key])).map((s) => {
          const state = SERVICE_STATE[site.services[s.key]];
          if (view) return <li key={s.key}><span className="small muted" title={`${s.name}: ${state.text}`}>{s.name}: {state.text}</span></li>;
          return <li key={s.key}><button type="button" className={`site-service svc-${site.services[s.key]}`} disabled={busy}
            title={`${s.name}: ${state.text}`} aria-label={`${s.name}: ${state.text}`} onClick={() => void choose(p, s.to)}>
            <span aria-hidden="true">{state.mark}</span>{s.name}
          </button></li>;
        })}
      </ul>
    </>;
  }

  return (
    <article className={`site-row${site ? " site-row-full" : ""}${p.lead ? " site-led" : ""}`} tabIndex={-1} ref={rowRef} aria-label={`Сайт ${name}`}>
      <div className="site-row-text">{children}</div>
      {site && facts(site)}
      <div className="site-card-actions">{actions}</div>
      {after}
      {site && opened(p.id, "links") && <SiteConnections projectId={p.id} host={name} busy={busy}
        canAct={staff || p.role === "owner"} shown={(key) => shownService(key, site)} onOpen={(to) => void choose(p, to)} onClose={close} />}
      {canPlan && opened(p.id, "plan") && <div className="site-plan">
        <Suspense fallback={<p role="status">Загружаем тариф…</p>}>
          <PlanPanel clientId={p.id} name={name} onChanged={onPlan} onClose={close} />
        </Suspense>
        <Link className="small" to={`/admin/clients/${encodeURIComponent(p.id)}`}>Карточка клиента</Link>
      </div>}
      {opened(p.id, "report") && <SiteReport projectId={p.id} host={name} owner={p.role === "owner"}
        onChats={onChats} onInvite={onInvite} onSetup={() => void choose(p, "/notifications")} onClose={close} />}
    </article>
  );
}

/** Кнопки следующего шага: одинаковые в обоих списках. */
export function StepActions({ project: p, site, step, rows }: { project: Project; site: SiteSummary | undefined; step: SiteStep | undefined; rows: SiteRows }) {
  const navigate = useNavigate();
  const { busy, opened, toggle, choose } = rows;
  const action = step?.action;
  return <>
    {action && <button type="button" className={`btn sm${site?.group === "act" ? " primary" : ""}`} disabled={busy} aria-expanded={action.plan ? opened(p.id, "plan") : undefined}
      onClick={() => { if (action.plan) toggle(p.id, "plan"); else if (action.account) navigate(action.to); else void choose(p, action.to); }}>{action.label}</button>}
    {step?.other && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void choose(p, step.other?.to)}>{step.other.label}</button>}
  </>;
}
