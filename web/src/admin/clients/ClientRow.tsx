import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { AdminClient, AdminClientStall, Project } from "../../api/types";
import { ACCESS_INVITE_PATH } from "../../accessLink";
import { siteOverviewPath } from "../../auth/session";
import { offersGroup, PlanFact, RowPanels, StepActions, useGaps, useSiteFacts, useStep, useStepRun, VisitsFact } from "../../screens/SiteRow";
import { ALL_CONNECTED, brokenService, reportNote, SERVICE_STATE, SERVICES } from "../../screens/siteNext";
import type { SiteRows } from "../../screens/useSiteRows";
import { withContact } from "../../ui/contact";
import { Badge } from "../../ui/kit";
import { SiteTags } from "../../ui/SiteTags";
import { ClientMarks } from "./ClientMarks";
import { ClientPause } from "./ClientPause";
import ProjectHandoff from "./ProjectHandoff";
import { activityText, domainOf, OWNER_STATE, ownerStateOf, PROGRESS_WHO } from "./view";

/** Возраст остановки: часы до двух суток, дальше дни. */
export const stallAge = (hours: number): string => (hours < 1 ? "меньше часа" : hours < 48 ? `${hours} ч` : `${Math.floor(hours / 24)} дн.`);

/** Почта для связи. Подтвержденная, иначе адрес из Яндекс ID с пометкой; «ждет кода» и «нет» словами, без адреса. */
function ownerLine(c: AdminClient): string {
  const state = ownerStateOf(c), o = c.owner;
  const mail = o?.email ?? (state === "yandex_only" && o?.yandex_email ? `${o.yandex_email} (из Яндекс ID)` : OWNER_STATE[state].label);
  return o?.name ? `${o.name}, ${/^[А-Я]/.test(mail) ? mail[0].toLowerCase() + mail.slice(1) : mail}` : mail;
}

const MARK = { act: "!", wait: "◷", run: "✓", stopped: "‖", none: "·" } as const;

/**
 * Строка клиента (Issue #1671): кто, что дальше, визиты, тариф, кто ведет и одна кнопка следующего шага. Имя открывает кабинет сайта
 * таким, каким его видит клиент, строка под именем карточку. Остальные действия под «Еще», в развернутом списке видны сразу.
 */
export function ClientRow({ c, rows, stalls, about, full, onChanged, onArchived, onInvite }: {
  c: AdminClient;
  rows: SiteRows;
  /** Показать каждую остановку: отборы «Что стоит» и «Ждем клиента». */
  stalls: boolean;
  /** Чем список упорядочен или отобран, если этого нет в столбцах. */
  about?: "activity" | "owner";
  full: boolean;
  onChanged: () => void;
  onArchived: (gone: { id: string; name: string } | null) => void;
  onInvite: () => void;
}) {
  const { me, staff, working, shownService } = useSiteFacts();
  const stepOf = useStep(), gapsOf = useGaps(), run = useStepRun(rows);
  const [more, setMore] = useState(false);
  const row = useRef<HTMLElement>(null);
  const owner = me.platform_role === "super_admin";
  const mine = me.projects?.find((p) => p.id === c.id);
  const domain = domainOf(c.site_url);
  const name = domain ?? c.name;
  const company = domain !== null && domainOf(c.name) !== domain ? c.name : null;
  const to = `/admin/clients/${encodeURIComponent(c.id)}`;
  // Общий сайт команды это тоже наш сайт
  const ours = c.internal === true || mine?.team_shared === true;
  const staffOwner = c.owner?.is_staff === true;
  const person = c.owner?.name ?? c.owner?.email?.split("@")[0] ?? "коллега";
  const lead = !staffOwner ? (ours ? "Команда" : c.owner ? "Сам клиент" : "Владельца нет") : mine?.role === "owner" ? "Вы" : person;
  const project: Project = { id: c.id, name: c.name, slug: c.slug, role: mine?.role ?? "team_viewer", site_url: c.site_url, current: false, ...(staffOwner && mine?.role !== "owner" && !ours ? { lead: person } : {}) };
  const opens = mine !== undefined && c.site_url !== null;
  const view = project.role === "team_viewer";
  const site = c.summary ?? undefined;
  const step = stepOf(site, project);
  const gaps = gapsOf(site, project);
  const fine = site?.next.code === "ok" && !site.next.reason && !brokenService(site) && gaps.length === 0;
  // Сервис сломан или молчит, а шаг строки говорит о другом: иначе сбой остался бы под «Еще»
  const services = site ? SERVICES.filter((s) => shownService(s.key, site) && !named(s.key, s.name, site.next.code, step?.text ?? "")) : [];
  const broken = services.filter((s) => site?.services[s.key] === "act"), silent = services.filter((s) => site?.services[s.key] === "unknown");
  const note = site?.report ? reportNote(site.report) : null;
  // Самая давняя остановка: без ее имени «Стоит» рядом с «Все работает» непонятно
  const oldest = (c.stalls ?? []).reduce<AdminClientStall | null>((a, x) => (a && a.hours >= x.hours ? a : x), null);
  const paused = c.publishing_paused;
  const canReport = site && !view && (site.services.yandex !== "off" || (site.report !== null && project.role === "owner"));
  const details = full || more;
  const mark = !site ? "none" : site.group === "run" && !fine && site.next.code === "ok" ? "act" : site.group;
  const cabinet = () => void rows.choose(project, siteOverviewPath(me));
  const panel = (what: "report" | "links" | "marks" | "pause" | "handoff", label: string) =>
    <button type="button" className="cl-act" aria-label={`${label} ${name}`} aria-expanded={rows.opened(c.id, what)} onClick={() => rows.toggle(c.id, what)}>{label}</button>;

  // Ответ пришел: закрываем только свою панель (человек мог открыть другую) и не теряем место для клавиатуры
  const pauseDone = () => {
    if (row.current?.contains(document.activeElement)) row.current.focus();
    rows.closeOnly(c.id, "pause");
    onChanged();
  };

  return (
    <article className="cl-row" ref={row} tabIndex={-1} aria-label={`Сайт ${name}`}>
      <div className="cl-who">
        <span className={`cl-mark cl-mark-${mark}`} aria-hidden="true">{MARK[mark]}</span>
        <div>
          <span className="site-name">
            {opens ? <button type="button" className="site-open cl-name" aria-label={`Кабинет ${name}`} title="Открыть кабинет сайта" disabled={rows.busy} onClick={cabinet}>{name}</button>
              : <Link className="cl-name" to={to}>{name}</Link>}
            <SiteTags test={c.test} tag={c.test_tag} internal={ours} hidden={c.hidden} />
            {c.domain_move && <Badge tone="warn">{c.domain_move === "pending" ? "Ожидает выдачи" : "Переход отменен"}</Badge>}
            {(c.duplicates?.length ?? 0) > 0 && <Link to={`${to}#dups`} title="Тот же сайт есть у другого клиента. Сравнение и как решить: в карточке."><Badge tone="warn">Возможный дубль</Badge></Link>}
          </span>
          {(company !== null || opens) && <Link className="small cl-sub" to={to} aria-label={company !== null ? `Карточка клиента: ${company}` : `Карточка клиента ${name}`}>{company ?? "Карточка клиента"}</Link>}
          {about === "owner" && <span className="small muted">{ownerLine(c)}</span>}
          {about === "activity" && <span className="small muted">в кабинете: {activityText(c.last_activity_at, c.owner?.last_login_at ?? c.last_login_at)}</span>}
        </div>
      </div>
      <div className="cl-todo">
        {fine && step ? <Badge tone="ok">{step.text}</Badge> : step ? <span className={`site-next site-${site?.group}`}>{withContact(step.text)}</span>
          : <span className="small muted">{c.site_url ? "нет данных" : "сайт не указан"}</span>}
        {/* шаг строки может назвать другое дело, тогда о паузе говорит метка */}
        {paused && (site?.next.code === "paused" ? paused.reason && <small>{paused.reason}</small> : <Badge tone="warn">Публикации на паузе</Badge>)}
        {!stalls && oldest && <small>«{oldest.title}» стоит {stallAge(oldest.hours)}</small>}
        {gaps.map((g) => <Todo key={g.text} text={g.text} busy={rows.busy} go={g.action && (() => run(project, g.action!))} />)}
        {broken.map((s) => <Todo key={s.key} text={`${s.name}: ${SERVICE_STATE.act.text}`} busy={rows.busy} go={view ? undefined : () => void rows.choose(project, s.to)} />)}
        {silent.length > 0 && <small>{silent.map((s) => s.name).join(", ")}: {SERVICE_STATE.unknown.text}</small>}
        {note?.warn && <Todo text={`Отчет: ${note.text}`} busy={false} go={canReport ? () => rows.toggle(c.id, "report") : undefined} />}
      </div>
      {site ? <><VisitsFact site={site} closed={!mine} /><PlanFact project={project} site={site} name={name} rows={rows} /></> : <><span /><span /></>}
      <div className="site-fact cl-lead"><span>Ведет: </span>{lead}{mine?.role === "member" && !ours && <small>Вы участник</small>}</div>
      <div className="cl-go">
        <StepActions project={project} site={site} step={step} rows={rows} />
        {!full && <button type="button" className="cl-act" aria-label={`Еще ${name}`} aria-expanded={more} onClick={() => { setMore(!more); if (more && rows.open?.id === c.id) rows.close(); }}>Еще <span aria-hidden="true">{more ? "⌃" : "⌄"}</span></button>}
      </div>
      {stalls && c.stalls && c.stalls.length > 0 && <Stalls items={c.stalls} name={name} />}
      {details && <div className="cl-details" role="group" aria-label={`Действия ${name}`}>
        {company !== null && <Link className="cl-act" to={to}>Карточка клиента</Link>}
        {canReport && panel("report", offersGroup(site, project, staff) ? "Группа Telegram для отчета" : "Недельный отчет")}
        {site && !view && panel("links", "Подключения")}
        {project.role === "owner" && c.site_url && step?.action?.to !== ACCESS_INVITE_PATH && <button type="button" className="cl-act" aria-label={`Запросить доступы ${name}`} disabled={rows.busy} onClick={() => void rows.choose(project, ACCESS_INVITE_PATH)}>Запросить доступы</button>}
        {panel("marks", "Метка и архив")}
        {panel("pause", paused ? "Снять паузу" : "Пауза")}
        {owner && staffOwner && c.site_url && !ours && !c.domain_move && panel("handoff", "Передать сотруднику")}
        {site && <span className="small muted">{working(site) === ALL_CONNECTED ? <Badge tone="ok">{ALL_CONNECTED}</Badge> : `Сервисы: ${lower(working(site))}`}</span>}
        {note?.text && !note.warn && <span className="small muted">Отчет: {note.text}</span>}
        {!staffOwner && <span className="small muted">Владелец: {ownerLine(c)}</span>}
      </div>}
      {rows.opened(c.id, "marks") && <ClientMarks c={c} name={name} canHide={owner && (!ours || c.hidden === true)} onChanged={(archived) => (archived === undefined ? onChanged() : onArchived(archived ? { id: c.id, name } : null))} />}
      {rows.opened(c.id, "pause") && <Panel label={`Пауза ${name}`}><ClientPause c={c} start onChanged={pauseDone} /></Panel>}
      {rows.opened(c.id, "handoff") && c.site_url && <Panel label={`Передача ${name}`}><ProjectHandoff id={c.id} url={c.site_url} onChanged={onChanged} start /></Panel>}
      <RowPanels project={project} site={site} name={name} rows={rows} onPlan={onChanged} onChats={onChanged} onInvite={onInvite} />
    </article>
  );
}

/** Шаг строки уже говорит об этом сервисе. */
const named = (key: string, name: string, code: string, text: string) =>
  key === "yandex" ? /Яндекс|Метрик|Вебмастер/.test(text) : key === "site" ? SITE_STEPS.includes(code) : text.includes(name);
const SITE_STEPS = ["publish_action_required", "publish_error", "publish_unknown", "publish_team_pending", "wait_helper", "wait_merge"];

const lower = (text: string) => text[0].toLowerCase() + text.slice(1);

function Panel({ label, children }: { label: string; children: ReactNode }) {
  return <section className="site-plan" aria-label={label}>{children}</section>;
}

/** Дело, которого не назвал следующий шаг: нажатие ведет туда, где оно решается. */
function Todo({ text, busy, go }: { text: string; busy: boolean; go?: () => void }) {
  return go ? <button type="button" className="site-next site-act cl-gap" disabled={busy} onClick={go}>{text}</button> : <span className="site-next site-act">{text}</span>;
}

/** Что стоит у клиента: шаг, кто действует, сколько ждет и почему. */
function Stalls({ items, name }: { items: AdminClientStall[]; name: string }) {
  return (
    <ul className="cl-stalls" aria-label={`Что стоит: ${name}`}>
      {items.map((x) => (
        <li key={x.step}>
          <span className="row"><b>{x.title}</b> <Badge tone={x.who === "team" ? "warn" : undefined}>{PROGRESS_WHO[x.who].label}</Badge> <span className="small muted">{stallAge(x.hours)}</span></span>
          {x.text && <span className="small muted">{x.text}</span>}
        </li>
      ))}
    </ul>
  );
}
