import { type ReactNode, type RefObject } from "react";
import type { AdminClient, Project } from "../../api/types";
import { ACCESS_INVITE_PATH } from "../../accessLink";
import { offersGroup, RowPanels, useGaps, useSiteFacts, useStep, useStepRun } from "../../screens/SiteRow";
import { ALL_CONNECTED, brokenService, COMPANY_STEPS, reportNote, SERVICE_STATE, SERVICES } from "../../screens/siteNext";
import type { SiteRows } from "../../screens/useSiteRows";
import { withContact } from "../../ui/contact";
import { Badge } from "../../ui/kit";
import { ClientAsks } from "./ClientAsks";
import { ClientGoogleCheck } from "./ClientGoogleCheck";
import { ClientIndexGate } from "./ClientIndexGate";
import { ClientMarks } from "./ClientMarks";
import { ClientPause } from "./ClientPause";
import { ClientPlaces } from "./ClientPlaces";
import ProjectHandoff from "./ProjectHandoff";
import { domainOf, OWNER_STATE, ownerStateOf } from "./view";

/** Почта для связи. Подтвержденная, иначе адрес из Яндекс ID с пометкой; «ждет кода» и «нет» словами, без адреса. */
export function ownerLine(c: AdminClient): string {
  const state = ownerStateOf(c), o = c.owner;
  const mail = o?.email ?? (state === "yandex_only" && o?.yandex_email ? `${o.yandex_email} (из Яндекс ID)` : OWNER_STATE[state].label);
  return o?.name ? `${o.name}, ${/^[А-Я]/.test(mail) ? mail[0].toLowerCase() + mail.slice(1) : mail}` : mail;
}

/** Все, что строка списка и карточка знают об одном клиенте: имя, кто ведет, следующий шаг, чего не хватает. */
export function useClientFacts(c: AdminClient) {
  const { me, staff, shownService } = useSiteFacts();
  const stepOf = useStep(), gapsOf = useGaps();
  const owner = me.platform_role === "super_admin";
  const mine = me.projects?.find((p) => p.id === c.id);
  const domain = domainOf(c.site_url);
  const name = domain ?? c.name;
  const company = domain !== null && domainOf(c.name) !== domain ? c.name : null;
  // Общий сайт команды это тоже наш сайт
  const ours = c.internal === true || mine?.team_shared === true;
  const staffOwner = c.owner?.is_staff === true;
  const person = c.owner?.name ?? c.owner?.email?.split("@")[0] ?? "коллега";
  const lead = !staffOwner ? (ours ? "Команда" : c.owner ? c.owner.email ?? c.owner.yandex_email ?? OWNER_STATE[ownerStateOf(c)].label : "Владельца нет") : mine?.role === "owner" ? "Вы" : person;
  const project: Project = { id: c.id, name: c.name, slug: c.slug, role: mine?.role ?? "team_viewer", site_url: c.site_url, current: false, ...(staffOwner && mine?.role !== "owner" && !ours ? { lead: person } : {}) };
  const view = project.role === "team_viewer";
  const site = c.summary ?? undefined;
  const step = stepOf(site, project), gaps = gapsOf(site, project);
  // Сервис сломан или молчит, а шаг говорит о другом: иначе сбой остался бы под «Еще»
  const asks = c.asks ?? [];
  // Сайт отключил сам клиент: чинить сервисы до включения незачем
  const services = site && !c.site_off ? SERVICES.filter((s) => shownService(s.key, site) && !named(s.key, s.name, site.next.code, step?.text ?? "")) : [];
  return {
    me, mine, name, company, ours, lead, project, view, site, step, gaps, asks, staffOwner,
    /** Кабинет сайта открыт этому сотруднику. */
    opens: mine !== undefined && c.site_url !== null,
    fine: site?.next.code === "ok" && !site.next.reason && !brokenService(site) && gaps.length === 0 && c.asks !== null && asks.length === 0,
    broken: services.filter((s) => site?.services[s.key] === "act"), silent: services.filter((s) => site?.services[s.key] === "unknown"),
    // отправить отчет, пока сайт отключен, нельзя: о прошлом сбое молчим
    note: site?.report && !c.site_off ? reportNote(site.report) : null,
    canReport: site !== undefined && !view && (site.services.yandex !== "off" || (site.report !== null && project.role === "owner")),
    offersGroup: site !== undefined && offersGroup(site, project, staff),
    canHide: owner && (!ours || c.hidden === true),
    canHandoff: owner && staffOwner && c.site_url !== null && !ours && !c.domain_move,
  };
}
export type ClientFacts = ReturnType<typeof useClientFacts>;

/** Шаг уже говорит об этом сервисе. */
const named = (key: string, name: string, code: string, text: string) =>
  key === "yandex" ? /Яндекс|Метрик|Вебмастер/.test(text) : key === "site" ? SITE_STEPS.includes(code) : text.includes(name);
const SITE_STEPS = ["publish_action_required", "publish_error", "publish_unknown", "publish_team_pending", "wait_helper", "wait_merge"];

/** Следующий шаг и все, что ждет человека помимо него. children: самая давняя остановка строки списка. quiet: рядом названо, что мешает, «Все работает» спорило бы с ним. paused null: о паузе рядом сказано полнее. */
export function ClientTodo({ c, f, rows, quiet = false, paused = c.publishing_paused, children }: { c: AdminClient; f: ClientFacts; rows: SiteRows; quiet?: boolean; paused?: AdminClient["publishing_paused"]; children?: ReactNode }) {
  const run = useStepRun(rows);
  const { site, step, project, note, asks } = f;
  // Сведения о компании открываются по самим словам, и когда кнопки шага нет (чужой кабинет на просмотр)
  const company = (text: string) => f.opens && COMPANY_STEPS.includes(text) ? () => void rows.choose(project, "/brief") : undefined;
  return (
    <div className="cl-todo">
      {(quiet || c.asks === null || asks.length > 0) && site?.next.code === "ok" && !step?.action ? null : f.fine && step ? <Badge tone="ok">{step.text}</Badge> : step ? company(step.text) ? <button type="button" className={`site-next site-${site?.group} cl-gap`} disabled={rows.busy} onClick={company(step.text)}>{step.text}</button> : <span className={`site-next site-${site?.group}`}>{withContact(step.text)}</span>
        : <span className="small muted">{c.site_url ? "нет данных" : "сайт не указан"}</span>}
      {/* шаг строки может назвать другое дело, тогда о паузе говорит метка */}
      {paused && (site?.next.code === "paused" ? paused.reason && <small>{paused.reason}</small> : <Badge tone="warn">Публикации на паузе</Badge>)}
      {children}
      {asks.length > 0 && <Todo text={`Отправить клиенту: «${asks[0].title}»${asks.length > 1 ? ` и еще ${asks.length - 1}` : ""}`} busy={false} go={() => rows.toggle(c.id, "asks")} />}
      {f.gaps.map((g) => <Todo key={g.text} text={g.text} busy={rows.busy} go={company(g.text) ?? (g.action && (() => run(project, g.action!)))} />)}
      {f.broken.map((s) => <Todo key={s.key} text={`${s.name}: ${SERVICE_STATE.act.text}`} busy={rows.busy} go={f.view ? undefined : () => void rows.choose(project, s.to)} />)}
      {f.silent.length > 0 && <small>{f.silent.map((s) => s.name).join(", ")}: {SERVICE_STATE.unknown.text}</small>}
      {note?.warn && <Todo text={`Отчет: ${note.text}`} busy={false} go={f.canReport ? () => rows.toggle(c.id, "report") : undefined} />}
    </div>
  );
}

/** Дело, которого не назвал следующий шаг: нажатие ведет туда, где оно решается. */
function Todo({ text, busy, go }: { text: string; busy: boolean; go?: () => void }) {
  return go ? <button type="button" className="site-next site-act cl-gap" disabled={busy} onClick={go}>{text}</button> : <span className="site-next site-act">{text}</span>;
}

/** Остальные действия над клиентом: одни и те же под «Еще» в списке и в карточке. Раскрытое стоит под кнопками (ClientPanels). */
export function ClientTools({ c, f, rows, owner = true, children }: { c: AdminClient; f: ClientFacts; rows: SiteRows; owner?: boolean; children?: ReactNode }) {
  const { working } = useSiteFacts();
  const { name, project, site, note, step } = f;
  const panel = (what: "asks" | "places" | "google" | "index" | "report" | "links" | "marks" | "pause" | "handoff", label: string) =>
    <button type="button" className="cl-act" aria-label={`${label} ${name}`} aria-expanded={rows.opened(c.id, what)} onClick={() => rows.toggle(c.id, what)}>{label}</button>;
  return (
    <div className="cl-details" role="group" aria-label={`Действия ${name}`}>
      {children}
      {c.site_url && panel("asks", "Что отправить клиенту")}
      {c.site_url && panel("places", "Где появиться")}
      {f.canReport && panel("report", f.offersGroup ? "Группа Telegram для отчета" : "Недельный отчет")}
      {site && !f.view && panel("links", "Подключения")}
      {c.site_url && panel("google", "Санкции Google")}
      {c.site_url && panel("index", "Страницы в поиске")}
      {project.role === "owner" && c.site_url && step?.action?.to !== ACCESS_INVITE_PATH && <button type="button" className="cl-act" aria-label={`Запросить доступы ${name}`} disabled={rows.busy} onClick={() => void rows.choose(project, ACCESS_INVITE_PATH)}>Запросить доступы</button>}
      {panel("marks", "Метка и архив")}
      {panel("pause", c.publishing_paused ? "Снять паузу" : "Пауза")}
      {f.canHandoff && panel("handoff", "Передать сотруднику")}
      {site && <span className="small muted">{working(site) === ALL_CONNECTED ? <Badge tone="ok">{ALL_CONNECTED}</Badge> : `Сервисы: ${lower(working(site))}`}</span>}
      {note?.text && !note.warn && <span className="small muted">Отчет: {note.text}</span>}
      {owner && !f.staffOwner && <span className="small muted">Владелец: {ownerLine(c)}</span>}
    </div>
  );
}

/** Раскрытое действие. box: место, куда вернуть клавиатуру, когда блок закрылся сам. */
export function ClientPanels({ c, f, rows, box, onChanged, onArchived, onInvite }: {
  c: AdminClient; f: ClientFacts; rows: SiteRows; box: RefObject<HTMLElement | null>; onChanged: () => void;
  onArchived?: (gone: { id: string; name: string } | null) => void; onInvite: () => void;
}) {
  const { name, project, site } = f;
  // Ответ пришел: закрываем только свою панель (человек мог открыть другую) и не теряем место для клавиатуры
  const pauseDone = () => {
    if (box.current?.contains(document.activeElement)) box.current.focus();
    rows.closeOnly(c.id, "pause");
    onChanged();
  };
  return <>
    {rows.opened(c.id, "asks") && <ClientAsks id={c.id} name={name} onSent={onChanged} onGroup={() => rows.toggle(c.id, "report")} onClose={rows.close} />}
    {rows.opened(c.id, "places") && <ClientPlaces id={c.id} name={name} company={f.company} onClose={rows.close} />}
    {rows.opened(c.id, "google") && c.site_url && <Panel label={`Санкции Google ${name}`}><ClientGoogleCheck id={c.id} onFound={onChanged} onClose={rows.close} /></Panel>}
    {rows.opened(c.id, "index") && c.site_url && <Panel label={`Страницы в поиске ${name}`}><ClientIndexGate id={c.id} onPaused={onChanged} onClose={rows.close} /></Panel>}
    {rows.opened(c.id, "marks") && <ClientMarks c={c} name={name} canHide={f.canHide} onChanged={(archived) => (archived === undefined || !onArchived ? onChanged() : onArchived(archived ? { id: c.id, name } : null))} />}
    {rows.opened(c.id, "pause") && <Panel label={`Пауза ${name}`}><ClientPause c={c} start onChanged={pauseDone} /></Panel>}
    {rows.opened(c.id, "handoff") && c.site_url && <Panel label={`Передача ${name}`}><ProjectHandoff id={c.id} url={c.site_url} onChanged={onChanged} start /></Panel>}
    <RowPanels project={project} site={site} name={name} rows={rows} onPlan={onChanged} onChats={onChanged} onInvite={onInvite} />
  </>;
}

const lower = (text: string) => text[0].toLowerCase() + text.slice(1);

function Panel({ label, children }: { label: string; children: ReactNode }) {
  return <section className="site-plan" aria-label={label}>{children}</section>;
}
