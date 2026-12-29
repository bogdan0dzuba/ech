import { lazy, Suspense, type ReactNode, type Ref } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { Project, SiteSummary } from "../api/types";
import { useMe } from "../auth/session";
import { googleVisible } from "../google";
import { canSetPlan, hasSection } from "../roles";
import { needed } from "../screenLoad";
import { Badge, fmtDate } from "../ui/kit";
import { SiteConnections } from "./SiteConnections";
import { ALL_CONNECTED, reportNote, SERVICE_STATE, SERVICES, servicesLine, siteGaps, type SiteStep, siteStep, siteTariff, visitsChange } from "./siteNext";
import { SiteReport } from "./SiteReport";
import type { SiteRows } from "./useSiteRows";
import "./MySites.css";

// Окно тарифа только у сотрудника: клиенту его код не грузим
const PlanPanel = lazy(() => needed(() => import("../admin/ServicePackage")));

/** Подписи столбцов «Моих сайтов». */
export function SiteColumns() {
  return <div className="site-columns" aria-hidden="true">
    <span>Сайт</span><span>Тариф</span><span>Визиты за неделю, без роботов</span><span>Отчет в Telegram</span><span>Подключения</span>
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

/** Что в строке сайта доступно этому человеку и как назвать подключения одной строкой. */
export function useSiteFacts() {
  const me = useMe();
  const staff = me.platform_role !== "client";
  // Пункт, которого у человека в «Подключениях» нет, не предлагаем: Google включает сервер.
  const shownService = (key: string, s: SiteSummary) => key === "threads" ? ["on", "act"].includes(s.services.threads) // подключать пока открыто не всем (docs/THREADS.md)
    : key !== "google" || googleVisible(me) || s.services.google !== "off";
  return {
    me, staff, shownService,
    // Тариф назначает roles.canSetPlan; без права ссылка ведет в карточку клиента
    canPlan: staff && hasSection(me, "clients") && canSetPlan(me),
    /** Подключения одной строкой: что именно, видно по нажатию. */
    working: (s: SiteSummary) => servicesLine(SERVICES.filter((x) => shownService(x.key, s)).map((x) => ({ name: x.name, state: s.services[x.key] })), staff),
  };
}

/** Тариф и срок. Нажатие открывает окно тарифа под строкой, без права на тарифы карточку клиента. */
export function PlanFact({ project: p, site, name, rows }: { project: Project; site: SiteSummary; name: string; rows: SiteRows }) {
  const { me, staff, canPlan } = useSiteFacts();
  const plan = siteTariff(site.package);
  // участнику сервер тариф может не показать; что его нет, говорит только шаг no_package
  const hidden = !staff && p.role !== "owner" && site.next.code !== "no_package";
  const text = plan ? <>{plan.title} <small>{plan.until}</small></> : <small>{hidden ? "нет данных" : "не назначен"}</small>;
  return <div className={`site-fact${plan?.warn ? " warn" : ""}`}><span>Тариф: </span>
    {canPlan ? <button type="button" className="site-report-open" aria-label={`Тариф ${name}: ${plan ? `${plan.title}, ${plan.until}` : "не назначен"}`} aria-expanded={rows.opened(p.id, "plan")}
      onClick={() => rows.toggle(p.id, "plan")}>{plan ? text : "Назначить тариф"}</button>
      : staff && hasSection(me, "clients") ? <Link to={`/admin/clients/${encodeURIComponent(p.id)}`}>{text}</Link> : text}</div>;
}

export function VisitsFact({ site, closed = false }: { site: SiteSummary; closed?: boolean }) {
  const change = site.visits && visitsChange(site.visits);
  return <div className="site-fact site-visits" title={site.visits ? `Неделя с ${fmtDate(site.visits.week_start)}, без роботов` : undefined}><span>Визиты за неделю, без роботов: </span>
    {site.visits ? <><b>{site.visits.count.toLocaleString("ru-RU")}</b> {change && <small>{change}</small>}</> : <small>{closed ? "в кабинете клиента" : "нет данных"}</small>}
  </div>;
}

/** Отчет еще никуда не приходил: сотруднику вместо пояснения сразу действие (группа, где он ведет клиента). */
export const offersGroup = (site: SiteSummary, p: Project, staff: boolean) =>
  staff && p.role === "owner" && site.report !== null && !site.report.auto && !site.report.sent_at && !site.report.problem;

/** Раскрытое под строкой: подключения, тариф, недельный отчет. Одно за раз. */
export function RowPanels({ project: p, site, name, rows, onPlan, onChats, onInvite }: {
  project: Project; site: SiteSummary | undefined; name: string; rows: SiteRows; onPlan: () => void; onChats: () => void; onInvite: () => void;
}) {
  const { staff, canPlan, shownService } = useSiteFacts();
  const { busy, opened, close, choose } = rows;
  return <>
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
  </>;
}

/**
 * Строка «Моих сайтов»: кто, тариф, визиты, отчет, подключения и действия. Отчет, подключения и тариф раскрываются под ней.
 * У «Клиентов» строка своя (admin/clients/ClientRow), части общие.
 */
export function SiteRow({ project: p, site, name, rows, children, actions, rowRef, onPlan, onChats, onInvite }: {
  project: Project;
  site: SiteSummary | undefined;
  /** Домен или имя: им подписаны кнопки строки. */
  name: string;
  rows: SiteRows;
  children: ReactNode;
  actions: ReactNode;
  rowRef?: Ref<HTMLElement>;
  onPlan: () => void;
  onChats: () => void;
  onInvite: () => void;
}) {
  const { staff, shownService, working } = useSiteFacts();
  const { busy, opened, toggle, choose } = rows;
  const view = p.role === "team_viewer";
  const connected = (s: SiteSummary) => working(s) === ALL_CONNECTED ? <Badge tone="ok">{ALL_CONNECTED}</Badge> : working(s);

  function facts(site: SiteSummary) {
    const note = site.report && reportNote(site.report);
    const offer = offersGroup(site, p, staff);
    return <>
      <PlanFact project={p} site={site} name={name} rows={rows} />
      <VisitsFact site={site} />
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
      <RowPanels project={p} site={site} name={name} rows={rows} onPlan={onPlan} onChats={onChats} onInvite={onInvite} />
    </article>
  );
}

/** Перейти к делу шага: окно тарифа под строкой, экран управления или нужное место в кабинете сайта. */
export function useStepRun(rows: SiteRows) {
  const navigate = useNavigate();
  return (p: Project, action: NonNullable<SiteStep["action"]>) => {
    if (action.plan) rows.toggle(p.id, "plan");
    else if (action.account) navigate(action.to);
    else void rows.choose(p, action.to);
  };
}

/** Кнопки следующего шага: одинаковые в обоих списках. */
export function StepActions({ project: p, site, step, rows }: { project: Project; site: SiteSummary | undefined; step: SiteStep | undefined; rows: SiteRows }) {
  const run = useStepRun(rows);
  const { busy, opened, choose } = rows;
  const action = step?.action;
  return <>
    {action && <button type="button" className={`btn sm${site?.group === "act" ? " primary" : ""}`} disabled={busy} aria-expanded={action.plan ? opened(p.id, "plan") : undefined}
      onClick={() => run(p, action)}>{action.label}</button>}
    {step?.other && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void choose(p, step.other?.to)}>{step.other.label}</button>}
  </>;
}
