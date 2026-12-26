import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClient, AdminClientList, AdminClientsQuery, AdminClientStall, ClientStage, ClientsView, Project } from "../../api/types";
import { siteOverviewPath, useMe } from "../../auth/session";
import { brokenService } from "../../screens/siteNext";
import { SiteColumns, SiteRow, StepActions, useGaps, useStep } from "../../screens/SiteRow";
import type { SiteRows } from "../../screens/useSiteRows";
import { withContact } from "../../ui/contact";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, useAsync } from "../../ui/kit";
import { Segmented } from "../../ui/Segmented";
import { SiteTags } from "../../ui/SiteTags";
import { AdminOnlyNotice, SectionClosedNotice } from "../AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "../aiKeysModel";
import { ClientMarks, useClientMarks } from "./ClientMarks";
import { activityText, domainOf, OWNER_STATE, ownerStateOf, PROGRESS_WHO, STAGE, STAGES } from "./view";

import "../../styles/clients.css";

const PAGE = 50;
type Sort = { id: string; label: string; sort: NonNullable<AdminClientsQuery["sort"]>; dir: "asc" | "desc" };
const WAITING: Sort = { id: "waiting:asc", label: "Сначала те, кто ждет дольше", sort: "waiting", dir: "asc" };
const SORTS: Sort[] = [
  { id: "created:desc", label: "Сначала новые", sort: "created", dir: "desc" },
  { id: "created:asc", label: "Сначала старые", sort: "created", dir: "asc" },
  { id: "activity:desc", label: "Недавно были в кабинете", sort: "activity", dir: "desc" },
  { id: "name:asc", label: "По названию", sort: "name", dir: "asc" },
  { id: "domain:asc", label: "По домену", sort: "domain", dir: "asc" },
  { id: "email:asc", label: "По почте", sort: "email", dir: "asc" },
  { id: "stage:asc", label: "По этапу аналитики: с начала", sort: "stage", dir: "asc" },
  { id: "stage:desc", label: "По этапу аналитики: подключенные сверху", sort: "stage", dir: "desc" },
];
/** Поиск и отборы в адресе страницы: их сбрасывает одна кнопка. */
const FILTERS = ["q", "stage", "problem", "no_email", "dup", "sort", "page"];
/** Вкладки прежнего экрана: их адреса стоят в сообщениях Telegram и закладках. */
const TAB_OF: Record<ClientsView, string> = { all: "all", mine: "sites", stalls: "stalls", archive: "archive" };

/** Возраст остановки: часы до двух суток, дальше дни. */
export const stallAge = (hours: number): string => (hours < 1 ? "меньше часа" : hours < 48 ? `${hours} ч` : `${Math.floor(hours / 24)} дн.`);

/**
 * Список клиентов: все строки одинаковые, «Мои» и «Что стоит» это отборы в нем (просьба владельца 25.12.2026). Поиск,
 * отборы и сортировка на сервере по всем клиентам и хранятся в адресе: ссылкой можно поделиться, «Назад» возвращает поиск.
 * version: сменился, список перечитывается. quiet: ошибку перехода показывает форма над списком.
 */
export default function ClientsList({ rows, version = 0, quiet = false }: { rows: SiteRows; version?: number; quiet?: boolean }) {
  const api = useApi();
  const [params, setParams] = useSearchParams();
  const urlQ = params.get("q") ?? "";
  const view = (Object.keys(TAB_OF) as ClientsView[]).find((v) => TAB_OF[v] === params.get("tab")) ?? "all";
  const stage = (STAGES as string[]).includes(params.get("stage") ?? "") ? (params.get("stage") as ClientStage) : null;
  const problem = params.get("problem") === "1";
  const noEmail = params.get("no_email") === "1";
  const dup = params.get("dup") === "1";
  const sorts = view === "stalls" ? [WAITING, ...SORTS] : SORTS;
  const sort = sorts.find((s) => s.id === params.get("sort")) ?? sorts[0];
  const page = Math.max(0, Number(params.get("page") ?? 0) || 0);

  // строка поиска набирается свободно, в адрес и на сервер уходит через паузу или по Enter
  const [typed, setTyped] = useState(urlQ);
  useEffect(() => setTyped(urlQ), [urlQ]);
  const patch = (changes: Record<string, string | null>, keepPage = false) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    if (!keepPage) next.delete("page");
    setParams(next, { replace: true });
  };
  useEffect(() => {
    // После Enter или сброса адрес может обновиться отдельным рендером.
    // Отменяем прежний таймер, чтобы он не вернул список поверх открытой карточки или другого отбора.
    if (typed.trim() === urlQ.trim()) return;
    const t = setTimeout(() => patch({ q: typed.trim() || null }), 350);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, urlQ, params]);

  const query: AdminClientsQuery = { offset: page * PAGE, view, q: urlQ, stage, problem, noEmail, dup, sort: sort.sort, dir: sort.dir };
  const key = JSON.stringify(query);
  // Ответ помнит свой вопрос: по нему видно, можно ли показывать прежние строки после сбоя
  const q = useAsync(() => api.listClients(query).then((data) => ({ key, data })), [api, key, version]);
  const [last, setLast] = useState<{ key: string; data: AdminClientList } | null>(null);
  const got = q.status === "ready" ? q.data : null;
  useEffect(() => { if (got) setLast(got); }, [got]);
  // Страница за концом списка (старая ссылка, «Дальше» до ответа нового отбора): строк нет, а клиенты есть. Возвращаем на первую
  const past = got?.key === key && page > 0 && got.data.items.length === 0 && got.data.matched > 0;
  useEffect(() => {
    if (past) patch({ page: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [past]);
  // Убрали строку в архив: она сразу исчезает, поэтому говорим куда и даем вернуть
  const [gone, setGone] = useState<{ id: string; name: string } | null>(null);
  const back = useClientMarks(() => { setGone(null); q.reload(); });
  // Бота добавляют в группу в Telegram: вернулись в кабинет, перечитали список
  const invited = useRef(false), reload = useRef(q.reload);
  reload.current = q.reload;
  useEffect(() => {
    const onFocus = () => { if (invited.current) reload.current(); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);

  if (q.status === "error" && isAdminOnly(q.error)) return <AdminOnlyNotice />;
  if (q.status === "error" && isSectionClosed(q.error)) return <SectionClosedNotice />;
  // Пока идет следующий ответ, прежний остается на экране: полоса отборов не мигает. После сбоя старые строки оставляем,
  // только если они отвечают на тот же вопрос
  const failed = q.status === "error";
  const data = got ? got.data : failed && last?.key !== key ? undefined : last?.data;
  // Прежний ответ пуст, а новый отбор еще грузится: «клиентов нет» было бы сказано не о том
  const waiting = !data || past || (!got && last?.key !== key && data.items.length === 0);
  const counts = (data ?? last?.data)?.counts;
  const extra = [stage !== null, problem, noEmail, dup, sort !== sorts[0]].filter(Boolean).length;
  const filtered = urlQ !== "" || stage !== null || problem || noEmail || dup;
  const reset = () => {
    setTyped("");
    patch(Object.fromEntries(FILTERS.map((k) => [k, null])));
  };
  const all = counts ? STAGES.reduce((n, k) => n + counts[k], 0) : null;
  const tab = (id: ClientsView, label: string, short = label) => ({ id, label: counts ? `${label} ${counts.views[id]}` : label, short: counts ? `${short} ${counts.views[id]}` : short });
  const check = (label: string, name: string, on: boolean, n: number | undefined) => (
    <label className="cl-check">
      <input type="checkbox" checked={on} onChange={(e) => patch({ [name]: e.target.checked ? "1" : null })} />
      <span>{label}{n === undefined ? "" : ` · ${n}`}</span>
    </label>
  );

  return (
    <div className="stack">
      <form className="site-filters" role="search" onSubmit={(e) => { e.preventDefault(); patch({ q: typed.trim() || null }); }}>
        <Segmented<ClientsView> label="Каких клиентов показать" value={view} onChange={(v) => patch({ tab: v === "all" ? null : TAB_OF[v], sort: null })} options={[
          tab("all", "Все"), tab("mine", "Мои"), tab("stalls", "Что стоит", "Стоит"),
          // пока архив пуст, отбора нет
          ...(view === "archive" || (counts?.views.archive ?? 0) > 0 ? [tab("archive", "Архив")] : []),
        ]} />
        <input className="input" type="search" aria-label="Поиск по названию, домену, имени, почте и телефону" value={typed} maxLength={100} placeholder="Домен, имя, почта или телефон" onChange={(e) => setTyped(e.target.value)} />
        {(data?.new ?? 0) > 0 && <Badge tone="warn">Новых за неделю: {data!.new}</Badge>}
      </form>
      <details className="cl-more" open={extra > 0 || undefined}>
        <summary>Фильтры и сортировка{extra > 0 && <> <Badge>{extra}</Badge></>}</summary>
        <div className="cl-filters">
          <label className="cl-sort">
            <span className="small muted">Этап аналитики</span>
            <select className="input" value={stage ?? "all"} onChange={(e) => patch({ stage: e.target.value === "all" ? null : e.target.value })}>
              <option value="all">Любой{all === null ? "" : ` · ${all}`}</option>
              {STAGES.map((k) => <option key={k} value={k}>{STAGE[k].label}{counts ? ` · ${counts[k]}` : ""}</option>)}
            </select>
          </label>
          <label className="cl-sort">
            <span className="small muted">Сортировка</span>
            <select className="input" value={sort.id} onChange={(e) => patch({ sort: e.target.value === sorts[0].id ? null : e.target.value })}>
              {sorts.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </label>
          {check("Нужно внимание", "problem", problem, counts?.problem)}
          {check("Без почты", "no_email", noEmail, counts?.no_email)}
          {(dup || (counts?.dup ?? 0) > 0) && check("Возможные дубли", "dup", dup, counts?.dup)}
        </div>
      </details>
      {filtered && <div className="row" role="status">
        {data && <span className="small muted">Найдено: {data.matched} из {data.total}</span>}
        <button type="button" className="btn ghost sm" onClick={reset}>Сбросить</button>
      </div>}
      {gone && <Banner kind="info"><span role="status">{gone.name} убран в архив.</span> <button type="button" className="btn sm" disabled={back.busy} onClick={() => void back.archive(gone.id, false)}>Вернуть</button></Banner>}
      {back.error && <div className="err" role="alert">{back.error}</div>}
      {rows.error && !quiet && <div className="err" role="alert">{withContact(rows.error)}</div>}
      {failed && (data
        ? <Banner kind="warn">Список не обновился: {aiKeyErrorText(q.error)} <button type="button" className="btn sm" onClick={q.retry}>Повторить</button></Banner>
        : <ErrorState title="Не удалось загрузить клиентов" hint={aiKeyErrorText(q.error)} onRetry={q.retry} />)}
      {data && data.items.some((c) => !c.summary) && <Banner kind="warn">Не удалось узнать состояние сайтов. <button type="button" className="btn sm" onClick={q.reload}>Повторить</button></Banner>}
      {waiting ? !failed && <LoadingBlock rows={4} label="Загружаем клиентов" />
        : data.items.length === 0 ? (filtered
          ? <EmptyState title="Никого не нашли" action={<button type="button" className="btn" onClick={reset}>Сбросить поиск и фильтры</button>}>Под этот поиск и фильтры клиентов нет.</EmptyState>
          : <p className="small muted" role="status">{view === "stalls" ? "По клиентам ничего не стоит." : view === "mine" ? "Сайтов, которые ведете вы, пока нет." : view === "archive" ? "Архив пуст." : "Клиентов пока нет. Первый появится здесь после приглашения или регистрации."}</p>)
        : <div className="site-rows" aria-busy={q.status === "loading"}>
          {data.items.some((c) => c.summary) && <SiteColumns first="Клиент" />}
          {data.items.map((c) => <Row key={c.id} c={c} rows={rows} stalls={view === "stalls"} byActivity={sort.sort === "activity"} onChanged={q.reload} onArchived={(x) => { setGone(x); rows.close(); q.reload(); }} onInvite={() => { invited.current = true; }} />)}
        </div>}
      {data && (page > 0 || data.matched > PAGE) && <div className="row">
        <button type="button" className="btn" disabled={page === 0} onClick={() => patch({ page: page > 1 ? String(page - 1) : null }, true)}>Назад</button>
        <button type="button" className="btn" disabled={(page + 1) * PAGE >= data.matched} onClick={() => patch({ page: String(page + 1) }, true)}>Дальше</button>
      </div>}
    </div>
  );
}

/** Почта для связи. Подтвержденная, иначе адрес из Яндекс ID с пометкой; «ждет кода» и «нет» словами, без адреса. */
function ownerLine(c: AdminClient): string {
  const state = ownerStateOf(c), o = c.owner;
  const mail = o?.email ?? (state === "yandex_only" && o?.yandex_email ? `${o.yandex_email} (из Яндекс ID)` : OWNER_STATE[state].label);
  return o?.name ? `${o.name}, ${/^[А-Я]/.test(mail) ? mail[0].toLowerCase() + mail.slice(1) : mail}` : mail;
}

/** Строка клиента. Имя ведет в карточку, «Кабинет» открывает кабинет сайта таким, каким его видит клиент. */
function Row({ c, rows, stalls, byActivity, onChanged, onArchived, onInvite }: { c: AdminClient; rows: SiteRows; stalls: boolean; byActivity: boolean; onChanged: () => void; onArchived: (gone: { id: string; name: string } | null) => void; onInvite: () => void }) {
  const me = useMe();
  const stepOf = useStep(), gapsOf = useGaps();
  const mine = me.projects?.find((p) => p.id === c.id);
  const domain = domainOf(c.site_url);
  const name = domain ?? c.name;
  // Общий сайт команды это тоже наш сайт
  const ours = c.internal === true || mine?.team_shared === true;
  // Кто ведет: сотрудник-владелец. Себя не подписываем
  const staffOwner = c.owner?.is_staff === true;
  const lead = staffOwner && mine?.role !== "owner" ? c.owner?.name ?? c.owner?.email?.split("@")[0] ?? "коллега" : undefined;
  const project: Project = { id: c.id, name: c.name, slug: c.slug, role: mine?.role ?? "team_viewer", site_url: c.site_url, current: false, ...(lead && !ours ? { lead } : {}) };
  const site = c.summary ?? undefined;
  const step = stepOf(site, project);
  const gaps = gapsOf(site, project);
  const fine = site?.next.code === "ok" && !site.next.reason && !brokenService(site) && gaps.length === 0;
  const about = [domain !== null && domainOf(c.name) !== domain && c.name, !staffOwner && ownerLine(c),
    byActivity && `в кабинете: ${activityText(c.last_activity_at, c.owner?.last_login_at ?? c.last_login_at)}`].filter(Boolean).join(" · ");
  return (
    <SiteRow project={project} site={site} name={name} rows={rows} closed={!mine} onPlan={onChanged} onChats={onChanged} onInvite={onInvite}
      actions={<>
        <StepActions project={project} site={site} step={step} rows={rows} />
        {mine && c.site_url && <button type="button" className="btn ghost sm" aria-label={`Кабинет ${name}`} disabled={rows.busy} onClick={() => void rows.choose(project, siteOverviewPath(me))}>Кабинет</button>}
        <button type="button" className="btn ghost sm" aria-label={`Метка и архив ${name}`} aria-expanded={rows.opened(c.id, "marks")} onClick={() => rows.toggle(c.id, "marks")}>Еще</button>
      </>}
      after={<>
        {stalls && c.stalls && c.stalls.length > 0 && <Stalls items={c.stalls} name={name} />}
        {rows.opened(c.id, "marks") && <ClientMarks c={c} name={name} canHide={me.platform_role === "super_admin" && (!ours || c.hidden === true)} onChanged={(archived) => (archived === undefined ? onChanged() : onArchived(archived ? { id: c.id, name } : null))} />}
      </>}>
      <span className="site-name">
        <Link className="cl-name" to={`/admin/clients/${encodeURIComponent(c.id)}`}>{name}</Link>
        <SiteTags test={c.test} tag={c.test_tag} internal={ours} lead={ours ? undefined : lead} hidden={c.hidden} />
        {c.domain_move && <Badge tone="warn">{c.domain_move === "pending" ? "Ожидает выдачи" : "Переход отменен"}</Badge>}
        {/* шаг строки может назвать другое дело, тогда о паузе говорит метка */}
        {c.publishing_paused && site?.next.code !== "paused" && <Badge tone="warn">Публикации на паузе</Badge>}
        {(c.duplicates?.length ?? 0) > 0 && <Link to={`/admin/clients/${encodeURIComponent(c.id)}#dups`} title="Тот же сайт есть у другого клиента. Сравнение и как решить: в карточке."><Badge tone="warn">Возможный дубль</Badge></Link>}
      </span>
      {about && <span className="small muted">{about}</span>}
      {fine && step ? <Badge tone="ok">{step.text}</Badge> : step ? <span className={`site-next site-${site?.group}`}>{withContact(step.text)}</span> : !c.site_url && <span className="small muted">сайт не указан</span>}
      {gaps.map((g) => <span key={g.text} className="site-gap">
        <span className="site-next site-act">{g.text}</span>
        <StepActions project={project} site={undefined} step={{ text: g.text, action: g.action }} rows={rows} />
      </span>)}
      {mine?.role === "member" && !ours && <span className="small muted">Вы участник</span>}
    </SiteRow>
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
