import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, Navigate } from "react-router-dom";
import { useApi } from "../api/context";
import { type Project, type ProjectList, type SiteGroup, type SiteSummary } from "../api/types";
import { useMe } from "../auth/session";
import { projectErrorText } from "../errors";
import { decodeHost } from "../domain";
import { hasSection } from "../roles";
import { Badge, PageHead } from "../ui/kit";
import { SiteTags } from "../ui/SiteTags";
import { Segmented } from "../ui/Segmented";
import { promotionLabel } from "./ProjectSwitcher";
import { AddSite, siteLimit } from "./AddSite";
import { emptyOwn, SEARCH_FROM, siteHost, siteMatches } from "./siteSearch";
import { SiteColumns, SiteRow, StepActions, useStep } from "./SiteRow";
import { TeamOverview, TeamSettings } from "./TeamOverview";
import { useSiteRows } from "./useSiteRows";
import "./MySites.css";
import { withContact } from "../ui/contact";

const FILTERS: { id: SiteGroup; label: string; short: string; client?: string }[] = [
  { id: "act", label: "Нужно действие", short: "Действие" },
  { id: "wait", label: "Ждем клиента", short: "Ждем", client: "Ждем" },
  { id: "run", label: "Работает", short: "Работает" },
  { id: "stopped", label: "Остановлены", short: "Стоп" },
];
/** Список проектов аккаунта. В режиме поддержки маршруты аккаунта закрыты. */
export function MySites() {
  const me = useMe();
  return me.support ? null : <SitesForAccount key={me.user.id} />;
}

/** Адрес /sites. У сотрудника с разделом «Клиенты» его сайты стоят на том экране (Issue #1206); просмотр сайта коллеги остается здесь. */
export function SitesScreen() {
  const me = useMe();
  const location = useLocation();
  if (!me.support && me.platform_role !== "client" && hasSection(me, "clients") && !new URLSearchParams(location.search).has("team"))
    return <Navigate to={{ pathname: "/admin/clients", search: location.search, hash: location.hash }} state={location.state} replace />;
  // сайт коллеги показывает свой заголовок
  if (new URLSearchParams(location.search).has("team")) return <MySites />;
  return <div className="stack-lg my-sites-page"><PageHead title="Мои сайты" /><MySites /></div>;
}

function SitesForAccount() {
  const me = useMe();
  const api = useApi();
  const navigate = useNavigate();
  const [list, setList] = useState<ProjectList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const teamId = params.get("team");
  const addRequested = params.get("add") === "1";
  const [adding, setAdding] = useState(addRequested);
  // null: еще читаем. Сбой сводки список не ломает: строки остаются без состояния.
  const [summary, setSummary] = useState<Map<string, SiteSummary> | "error" | null>(null);
  const [filter, setFilter] = useState<SiteGroup | "all">("all");
  const [query, setQuery] = useState("");
  const rowsOf = useSiteRows();
  const { open, busy, error, setError } = rowsOf;
  const stepOf = useStep();
  // При смене проекта оболочка пересоздает экран. Передаем цель фокуса через переход.
  const focused = location.state?.focusSite;
  const cards = useRef(new Map<string, HTMLElement>());

  useEffect(() => {
    let active = true;
    setLoadError(null);
    setList(null);
    api.listProjects().then((data) => { if (active) setList(data); })
      .catch((e: unknown) => { if (active) setLoadError(projectErrorText(e)); });
    setSummary(null);
    api.sitesOverview().then((rows) => { if (active) setSummary(new Map(rows.map((row) => [row.id, row]))); })
      .catch(() => { if (active) setSummary("error"); });
    return () => { active = false; };
  }, [api, attempt]);

  // Сотруднику порядок строк задает сводка: до ее ответа строк нет, иначе они менялись бы местами под рукой (решение 1515)
  const refreshSummary = () => {
    api.sitesOverview().then((rows) => setSummary(new Map(rows.map((row) => [row.id, row])))).catch(() => {}); // прежняя сводка остается на экране
  };
  // Отчет закрыли, а бота добавляют в Telegram: вернулись в кабинет, перечитали сводку
  const invited = useRef(false), refresh = useRef(refreshSummary);
  refresh.current = refreshSummary;
  useEffect(() => {
    const back = () => { if (invited.current) refresh.current(); };
    window.addEventListener("focus", back);
    return () => window.removeEventListener("focus", back);
  }, []);
  // Тариф назначили: в строке он виден сразу, а порядок строк меняем, когда окно закроют, иначе строка уехала бы из-под руки
  const planChanged = useRef<string | null>(null);
  const openNow = useRef(open);
  openNow.current = open;
  const showPlan = (id: string) => {
    // ответ пришел, когда окно уже закрыли: перечитываем все сразу
    if (openNow.current?.what !== "plan" || openNow.current.id !== id) return refresh.current();
    planChanged.current = id;
    api.sitesOverview().then((rows) => {
      const fresh = rows.find((row) => row.id === id);
      setSummary((now) => {
        const row = now instanceof Map ? now.get(id) : undefined;
        return row && fresh ? new Map(now as Map<string, SiteSummary>).set(id, { ...fresh, group: row.group }) : now;
      });
    }).catch(() => {}); // окно уже сказало, что тариф назначен; сводку перечитаем при закрытии
  };
  useEffect(() => {
    if (!planChanged.current || (open?.what === "plan" && open.id === planChanged.current)) return;
    planChanged.current = null;
    refresh.current();
  }, [open]);
  const ready = list !== null && (me.platform_role === "client" || summary !== null);

  useEffect(() => {
    if (!focused || !ready) return;
    const card = cards.current.get(focused);
    const group = card?.closest("details");
    if (group) group.open = true;
    card?.focus();
  }, [focused, ready]);

  const projects = list?.projects.filter((p) => !emptyOwn(me, p)) ?? [];
  const owned = projects.filter((p) => p.role === "owner");
  const member = projects.filter((p) => p.role === "member");
  // Команде нужны клиенты, а свои и тестовые сайты отдельно от них; владелец сайта видит прежние группы
  const staff = me.platform_role !== "client";
  const tests = projects.filter((p) => p.test);
  const ours = projects.filter((p) => !p.test && (p.team_shared || p.internal || (p.role === "team_viewer" && !p.lead)));
  const clients = projects.filter((p) => !p.test && !ours.includes(p));
  const firstSite = me.platform_role === "client" && owned.length === 1 && owned[0].id === me.client.id &&
    !owned[0].site_url && !member.length;
  const room = list && siteLimit(me, list);
  const atLimit = room !== null && room.full;
  const states = summary instanceof Map ? summary : null;
  // Сайты коллег в отборы не входят: «Нужно действие» это дела самого человека
  // Тестовые тоже: они стоят отдельно и дел не прибавляют
  const own = (p: Project) => p.role !== "team_viewer" && !p.test;
  const inGroup = (g: SiteGroup) => projects.filter((p) => own(p) && states?.get(p.id)?.group === g).length;
  const visible = (p: Project) => siteMatches(p, query) && (!states || filter === "all" || (own(p) && states.get(p.id)?.group === filter));
  const nothing = projects.length > 0 && !projects.some(visible);
  useEffect(() => {
    if (addRequested) setAdding(true);
  }, [addRequested]);

  /** Открыть карточку уже добавленного сайта в этом же списке. */
  const showCard = (project: Project) => void rowsOf.choose(project, undefined, () => {
    setAdding(false);
    setFilter("all");
    setQuery("");
    navigate(location.pathname + location.search + location.hash, { replace: true, state: { focusSite: project.id } });
    setAttempt((n) => n + 1);
  });

  function group(title: string | null, all: Project[]) {
    // Сотруднику сверху сайты, где нужно действие (Issue #1206); внутри групп порядок прежний
    const rank = (p: Project) => FILTERS.findIndex((f) => f.id === states?.get(p.id)?.group) + 1 || FILTERS.length + 1;
    const rows = all.filter(visible);
    if (states && me.platform_role !== "client") rows.sort((a, b) => rank(a) - rank(b));
    if (all.length > 0 && rows.length === 0) return null;
    return (
      <div className="stack">
        {title && <h3>{title}</h3>}
        {rows.length === 0 && <p className="small muted">Сайтов нет.</p>}
        <div className="site-rows">
          {states && rows.some((p) => states.has(p.id)) && <SiteColumns first="Сайт" />}
          {rows.map((p) => {
            const promotion = p.role === "owner" && (p.promotion ? promotionLabel[p.promotion] : "Нет данных о продвижении");
            // Крупно сам сайт: имя проекта часто повторяет почту аккаунта. Имя рядом, только если адрес у двух проектов один
            const address = (x: Project) => x.site_url ? siteHost(x.site_url) ?? x.site_url : null;
            const host = address(p);
            const shown = host && decodeHost(host);
            const site = states?.get(p.id);
            const step = stepOf(site, p);
            const twin = host !== null && (list?.projects ?? []).filter((x) => address(x) === host).length > 1;
            return (
              <SiteRow key={p.id} project={p} site={site} name={shown ?? p.name} rows={rowsOf}
                rowRef={(el) => { if (el) cards.current.set(p.id, el); else cards.current.delete(p.id); }}
                onPlan={() => showPlan(p.id)} onChats={refreshSummary} onInvite={() => { invited.current = true; }}
                actions={<>
                  <StepActions project={p} site={site} step={step} rows={rowsOf} />
                  {!step?.action && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void rowsOf.choose(p)}>Открыть обзор</button>}
                  {!site && p.role !== "team_viewer" && <Link className="btn ghost sm" to="/connect" aria-disabled={busy}
                    onClick={(e) => { e.preventDefault(); if (!busy) void rowsOf.choose(p, "/connect"); }}>Подключения</Link>}
                </>}>
                <span className="site-name">{site
                  ? <button type="button" className="site-open" title="Открыть обзор" disabled={busy} onClick={() => void rowsOf.choose(p)}>{shown ?? p.name}</button>
                  : <b>{shown ?? p.name}</b>}{p.id === me.client.id && <Badge tone="ok">Выбран</Badge>}<SiteTags test={p.test} tag={p.test_tag} lead={p.lead} /></span>
                {step
                  ? <>
                    {(host === null || twin) && <span className="small muted">{host === null ? "Адрес не указан" : p.name}</span>}
                    <span className={`site-next site-${site?.group}`}>{withContact(step.text)}</span>
                    {staff && p.role === "member" && <span className="small muted">Вы участник</span>}
                  </>
                  : <span className="small muted">{[host === null ? "Адрес не указан" : twin && p.name, promotion, staff && p.role === "member" && "Вы участник"].filter(Boolean).join(" · ")}</span>}
              </SiteRow>
            );
          })}
        </div>
      </div>
    );
  }

  if (teamId && list) {
    const allowed = list.projects.some((p) => p.id === teamId && p.role === "team_viewer");
    return <section className="stack">
      <div>{hasSection(me, "clients") ? <Link className="btn sm" to="/admin/clients">Клиенты</Link> : <Link className="btn sm" to="/sites">Все мои сайты</Link>}</div>
      {allowed ? <TeamOverview key={teamId} projectId={teamId} /> : <p role="alert">Сайт недоступен.</p>}
    </section>;
  }

  return (
    <section className="card stack my-sites" id="my-sites" aria-labelledby="my-sites-heading">
      <div className="site-head">
        <h2 id="my-sites-heading">Мои сайты</h2>
        {list && !firstSite && !adding && <button type="button" className="btn" disabled={atLimit || busy} onClick={() => { setAdding(true); setError(null); }}>Добавить сайт</button>}
      </div>
      {!list && !loadError && <p role="status">Загружаем сайты…</p>}
      {loadError && <div role="alert">{withContact(loadError)} <button type="button" className="btn sm" onClick={() => setAttempt((n) => n + 1)}>Повторить</button></div>}
      {list && <>
        {firstSite && <div><Link className="btn primary" to="/connect?step=site&guided=1">Подключить сайт</Link></div>}
        {!firstSite && adding && <AddSite list={list} rows={rowsOf} onList={setList} onExisting={showCard} onFull={() => setAttempt((n) => n + 1)} onClose={() => setAdding(false)} />}
        {projects.length > 1 && <div className="site-filters">
          {states && <Segmented label="Какие сайты показать" size="sm" value={filter} onChange={setFilter} options={[
            { id: "all" as const, label: `Все ${projects.length}` },
            ...FILTERS.filter((f) => f.id === filter || inGroup(f.id) > 0)
              .map((f) => ({ id: f.id, label: `${me.platform_role === "client" && f.client ? f.client : f.label} ${inGroup(f.id)}`, short: `${f.short} ${inGroup(f.id)}` })),
          ]} />}
          {projects.length >= SEARCH_FROM && <input className="input" type="search" aria-label="Найти сайт" placeholder="Найти сайт"
            value={query} onChange={(e) => setQuery(e.target.value)} maxLength={200} />}
        </div>}
        {summary === "error" && <p className="small" role="status">Не удалось узнать состояние сайтов.{" "}
          <button type="button" className="btn sm" onClick={() => setAttempt((n) => n + 1)}>Повторить</button></p>}
        {!ready && <p className="small muted" role="status">Проверяем, где нужно действие…</p>}
        {ready && nothing && <p className="small muted" role="status">Таких сайтов нет.</p>}
        {ready && <>
        {staff ? <>
          {clients.length > 0 && group("Сайты клиентов", clients)}
          {ours.length > 0 && group("Наши сайты", ours)}
          {projects.length === 0 && <p className="small muted">Сайтов нет.</p>}
          {tests.some(visible) && <details className="site-tests" open={query.trim() !== "" || undefined}>
            <summary><h3>Тестовые</h3> <Badge>{tests.length}</Badge></summary>
            {group(null, tests)}
          </details>}
        </> : <>
        {group(member.length > 0 ? "Вы владелец" : null, owned)}
        {member.length > 0 && group("Вы участник", member)}
        </>}
        </>}
        {error && !adding && <div className="err" role="alert">{withContact(error)}</div>}
        <p className="small muted">Своих сайтов: {owned.length} из {room?.limit}.{atLimit ? " Больше добавить нельзя." : ""}</p>
        {me.platform_role === "super_admin" && <TeamSettings projects={list.projects} onChanged={() => setAttempt((n) => n + 1)} />}
      </>}
    </section>
  );
}
