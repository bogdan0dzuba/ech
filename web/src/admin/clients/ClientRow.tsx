import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { AdminClient, AdminClientStall } from "../../api/types";
import { siteOverviewPath } from "../../auth/session";
import { PlanFact, StepActions, VisitsFact } from "../../screens/SiteRow";
import type { SiteRows } from "../../screens/useSiteRows";
import { Badge } from "../../ui/kit";
import { SiteTags } from "../../ui/SiteTags";
import { ClientPanels, ClientTodo, ClientTools, ownerLine, useClientFacts } from "./ClientTools";
import { activityText, PROGRESS_WHO } from "./view";

/** Возраст остановки: часы до двух суток, дальше дни. */
export const stallAge = (hours: number): string => (hours < 1 ? "меньше часа" : hours < 48 ? `${hours} ч` : `${Math.floor(hours / 24)} дн.`);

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
  const f = useClientFacts(c);
  const { me, mine, name, company, ours, project, site, step } = f;
  const [more, setMore] = useState(false);
  const row = useRef<HTMLElement>(null);
  const to = `/admin/clients/${encodeURIComponent(c.id)}`;
  // Самая давняя остановка: без ее имени «Стоит» рядом с «Все работает» непонятно
  const oldest = (c.stalls ?? []).reduce<AdminClientStall | null>((x, y) => (x && x.hours >= y.hours ? x : y), null);
  const mark = !site ? "none" : site.group === "run" && !f.fine && site.next.code === "ok" ? "act" : site.group;

  return (
    <article className="cl-row" ref={row} tabIndex={-1} aria-label={`Сайт ${name}`}>
      <div className="cl-who">
        <span className={`cl-mark cl-mark-${mark}`} aria-hidden="true">{MARK[mark]}</span>
        <div>
          <span className="site-name">
            {f.opens ? <button type="button" className="site-open cl-name" aria-label={`Кабинет ${name}`} title="Открыть кабинет сайта" disabled={rows.busy} onClick={() => void rows.choose(project, siteOverviewPath(me))}>{name}</button>
              : <Link className="cl-name" to={to}>{name}</Link>}
            <SiteTags test={c.test} tag={c.test_tag} internal={ours} hidden={c.hidden} />
            {c.domain_move && <Badge tone="warn">{c.domain_move === "pending" ? "Ожидает выдачи" : "Переход отменен"}</Badge>}
            {(c.duplicates?.length ?? 0) > 0 && <Link to={`${to}#dups`} title="Тот же сайт есть у другого клиента. Сравнение и как решить: в карточке."><Badge tone="warn">Возможный дубль</Badge></Link>}
          </span>
          {(company !== null || f.opens) && <Link className="small cl-sub" to={to} aria-label={company !== null ? `Карточка клиента: ${company}` : `Карточка клиента ${name}`}>{company ?? "Карточка клиента"}</Link>}
          {about === "owner" && ownerLine(c) !== f.lead && <span className="small muted">{ownerLine(c)}</span>}
          {about === "activity" && <span className="small muted">в кабинете: {activityText(c.last_activity_at, c.owner?.last_login_at ?? c.last_login_at)}</span>}
        </div>
      </div>
      <ClientTodo c={c} f={f} rows={rows}>{!stalls && oldest && <small>{oldest.title}: {oldest.who === "client" ? "ждем" : "стоит"} {stallAge(oldest.hours)}</small>}</ClientTodo>
      {site ? <><VisitsFact site={site} closed={!mine} /><PlanFact project={project} site={site} name={name} rows={rows} /></> : <><span /><span /></>}
      <div className="site-fact cl-lead"><span>Ведет: </span>{f.lead}{mine?.role === "member" && !ours && <small>Вы участник</small>}</div>
      <div className="cl-go">
        <StepActions project={project} site={site} step={step} rows={rows} />
        {!full && <button type="button" className="cl-act" aria-label={`Еще ${name}`} aria-expanded={more} onClick={() => { setMore(!more); if (more && rows.open?.id === c.id) rows.close(); }}>Еще <span aria-hidden="true">{more ? "⌃" : "⌄"}</span></button>}
      </div>
      {stalls && c.stalls && c.stalls.length > 0 && <Stalls items={c.stalls} name={name} />}
      {(full || more) && <ClientTools c={c} f={f} rows={rows}>{company !== null && <Link className="cl-act" to={to}>Карточка клиента</Link>}</ClientTools>}
      <ClientPanels c={c} f={f} rows={rows} box={row} onChanged={onChanged} onArchived={onArchived} onInvite={onInvite} />
    </article>
  );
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
