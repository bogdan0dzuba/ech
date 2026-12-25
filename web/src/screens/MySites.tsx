import { lazy, Suspense, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, Navigate } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Project, type ProjectList, type SiteGroup, type SiteSummary } from "../api/types";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { decodeHost } from "../domain";
import { googleVisible } from "../google";
import { hasSection } from "../roles";
import { needed } from "../screenLoad";
import { Badge, fmtDate, PageHead } from "../ui/kit";
import { SiteTags } from "../ui/SiteTags";
import { Segmented } from "../ui/Segmented";
import { promotionLabel } from "./ProjectSwitcher";
import { emptyOwn, SEARCH_FROM, siteHost, siteMatches } from "./siteSearch";
import { SiteConnections } from "./SiteConnections";
import { useTrackMoves, watchMoves } from "./lastMove";
import { reportNote, SERVICE_STATE, SERVICES, servicesLine, type SiteStep, siteStep, siteTariff, visitsChange } from "./siteNext";
import { SiteReport } from "./SiteReport";
import { TeamOverview, TeamSettings } from "./TeamOverview";
import "./MySites.css";
import { withContact } from "../ui/contact";

// Окно тарифа только у сотрудника: клиенту его код не грузим
const PlanPanel = lazy(() => needed(() => import("../admin/ServicePackage")));

export function existingSite(projects: Project[], address: string): Project | undefined {
  const host = siteHost(address);
  return host ? projects.find((p) => p.site_url && siteHost(p.site_url) === host) : undefined;
}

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
  const { switchProject, addProject } = useSession();
  const navigate = useNavigate();
  const [list, setList] = useState<ProjectList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const location = useLocation();
  useTrackMoves();
  const params = new URLSearchParams(location.search);
  const teamId = params.get("team");
  const addRequested = params.get("add") === "1";
  const [adding, setAdding] = useState(addRequested);
  const addressInput = useRef<HTMLInputElement>(null);
  // null: еще читаем. Сбой сводки список не ломает: строки остаются без состояния.
  const [summary, setSummary] = useState<Map<string, SiteSummary> | "error" | null>(null);
  const [filter, setFilter] = useState<SiteGroup | "all">("all");
  const [query, setQuery] = useState("");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<Project | null>(null);
  const [busy, setBusy] = useState(false);
  // Под строкой сайта раскрыто одно: отчет, подключения или тариф
  const [open, setOpen] = useState<{ id: string; what: "report" | "links" | "plan" } | null>(null);
  const opened = (id: string, what: "report" | "links" | "plan") => open?.id === id && open.what === what;
  // Раскрытый блок это новое действие: еще идущее переключение сайта отменяется, иначе оно закрыло бы его и увело на обзор
  const toggle = (id: string, what: "report" | "links" | "plan") => {
    setOpen(opened(id, what) ? null : { id, what });
    if (!opened(id, what)) void switchProject(me.client.id).catch((e) => setError(projectErrorText(e)));
  };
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
  const hidden = (list?.projects.length ?? 0) - projects.length;
  // Сервер считает и скрытый пустой проект: места для новых сайтов на него меньше
  const limit = (list?.limit ?? 0) - hidden;
  const owned = projects.filter((p) => p.role === "owner");
  const member = projects.filter((p) => p.role === "member");
  // Команде нужны клиенты, а свои и тестовые сайты отдельно от них; владелец сайта видит прежние группы
  const staff = me.platform_role !== "client";
  const tests = projects.filter((p) => p.test);
  const ours = projects.filter((p) => !p.test && (p.team_shared || p.internal || (p.role === "team_viewer" && !p.lead)));
  const clients = projects.filter((p) => !p.test && !ours.includes(p));
  const firstSite = me.platform_role === "client" && owned.length === 1 && owned[0].id === me.client.id &&
    !owned[0].site_url && !member.length;
  const atLimit = list !== null && owned.length >= limit;
  const states = summary instanceof Map ? summary : null;
  // Сайты коллег в отборы не входят: «Нужно действие» это дела самого человека
  // Тестовые тоже: они стоят отдельно и дел не прибавляют
  const own = (p: Project) => p.role !== "team_viewer" && !p.test;
  const inGroup = (g: SiteGroup) => projects.filter((p) => own(p) && states?.get(p.id)?.group === g).length;
  const visible = (p: Project) => siteMatches(p, query) && (!states || filter === "all" || (own(p) && states.get(p.id)?.group === filter));
  const nothing = projects.length > 0 && !projects.some(visible);
  // Сайт коллеги добавить второй раз можно, как и раньше: решает сервер
  const matchingSite = duplicate ?? existingSite(projects.filter((p) => !p.lead), address);

  useEffect(() => {
    if (addRequested) setAdding(true);
  }, [addRequested]);

  useEffect(() => {
    if (adding && list && !atLimit) addressInput.current?.focus();
  }, [adding, list, atLimit]);

  /** `to`: место внутри кабинета этого сайта; без него открывается обзор. */
  async function choose(project: Project, showCard = false, to = siteOverviewPath(me)) {
    if (project.role === "team_viewer") {
      navigate(`/sites?team=${encodeURIComponent(project.id)}`);
      return;
    }
    if (busy) return;
    setBusy(true);
    setError(null);
    const movedTo = watchMoves();
    try {
      if (!(await switchProject(project.id))) return;
      const moved = movedTo();
      if (moved) {
        // Человек уже ушел со списка сам: поздний ответ его не уводит (№1206)
        if (moved.to !== moved.path) navigate(moved.to, { replace: true });
        return;
      }
      if (showCard) {
        setAdding(false);
        setDuplicate(null);
        setFilter("all");
        setQuery("");
        navigate(location.pathname + location.search + location.hash, { replace: true, state: { focusSite: project.id } });
        setAttempt((n) => n + 1);
      } else {
        navigate(to);
      }
    } catch (e) {
      setError(projectErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    if (busy || !list || atLimit || !siteHost(address)) return;
    const match = existingSite(list.projects.filter((p) => !p.lead), address);
    if (match) {
      setDuplicate(match);
      setError(null);
      return;
    }
    setBusy(true);
    setError(null);
    setDuplicate(null);
    try {
      const movedTo = watchMoves();
      // Имя проекта это домен: переименовать можно в «Настройках».
      await addProject({ name: decodeHost(siteHost(address)!).slice(0, 200), site_url: address.trim() });
      setAdding(false);
      setAddress("");
      const moved = movedTo();
      if (moved) {
        // Человек уже открыл другой экран сам (№1206); запись прежнего сайта заменяем ее разделом
        if (moved.to !== moved.path) navigate(moved.to, { replace: true });
        return;
      }
      // Сотрудник сразу просит доступы у клиента, хозяин сайта начинает с обзора.
      navigate(me.platform_role === "client" ? siteOverviewPath(me) : ACCESS_INVITE_PATH);
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "project_exists") {
        // Другой запрос мог добавить сайт после загрузки списка.
        try {
          const fresh = await api.listProjects();
          setList(fresh);
          const found = existingSite(fresh.projects.filter((p) => !p.lead), address);
          if (found) setDuplicate(found);
          else setError(projectErrorText(e));
        } catch {
          setError(projectErrorText(e));
        }
      } else {
        setError(projectErrorText(e));
        if (e instanceof ApiRequestError && e.code === "project_limit") setAttempt((n) => n + 1);
      }
    } finally {
      setBusy(false);
    }
  }

  // Пункт, которого у человека в «Подключениях» нет, не предлагаем: Google включает сервер.
  function shownService(key: string, site: SiteSummary) {
    return key !== "google" || googleVisible(me) || site.services.google !== "off";
  }

  /** Подключения одной строкой: что именно, видно по нажатию. */
  const working = (site: SiteSummary) =>
    servicesLine(SERVICES.filter((s) => shownService(s.key, site)).map((s) => ({ name: s.name, state: site.services[s.key] })));

  // Тариф назначает раздел «ДДС и финансы»; без него ссылка ведет в карточку клиента
  const canPlan = staff && hasSection(me, "clients") && hasSection(me, "finance");

  function facts(site: SiteSummary, p: Project) {
    const plan = siteTariff(site.package);
    // участнику сервер тариф может не показать; что его нет, говорит только шаг no_package
    const hidden = me.platform_role === "client" && p.role !== "owner" && site.next.code !== "no_package";
    const text = plan ? <>{plan.title} <small>{plan.until}</small></> : <small>{hidden ? "нет данных" : "не назначен"}</small>;
    const change = site.visits && visitsChange(site.visits);
    const note = site.report && reportNote(site.report);
    const name = decodeHost(siteHost(p.site_url ?? "") ?? p.name);
    // Отчет еще никуда не приходил: сотруднику вместо пояснения сразу действие (группа, где он ведет клиента)
    const offer = me.platform_role !== "client" && p.role === "owner" && site.report !== null && !site.report.auto && !site.report.sent_at && !site.report.problem;
    return <>
      <div className={`site-fact${plan?.warn ? " warn" : ""}`}><span>Тариф: </span>
        {canPlan ? <button type="button" className="site-report-open" aria-label={`Тариф ${name}: ${plan ? `${plan.title}, ${plan.until}` : "не назначен"}`} aria-expanded={opened(p.id, "plan")}
          onClick={() => toggle(p.id, "plan")}>{plan ? text : "Назначить тариф"}</button>
          : me.platform_role !== "client" && hasSection(me, "clients") ? <Link to={`/admin/clients/${encodeURIComponent(p.id)}`}>{text}</Link> : text}</div>
      <div className="site-fact site-visits" title={site.visits ? `Неделя с ${fmtDate(site.visits.week_start)}, без роботов` : undefined}><span>Визиты за неделю, без роботов: </span>
        {site.visits ? <><b>{site.visits.count.toLocaleString("ru-RU")}</b> {change && <small>{change}</small>}</> : <small>нет данных</small>}
      </div>
      <div className={`site-fact site-bot${note?.warn ? " warn" : ""}`}>
        {site.services.yandex !== "off" && p.role !== "team_viewer" ? <button type="button" className="site-report-open" aria-label={`Отчет ${name}`} aria-expanded={opened(p.id, "report")}
          onClick={() => toggle(p.id, "report")}>Отчет</button> : <span>Отчет: </span>}
        {offer ? <button type="button" className="site-report-open" aria-label={`Подключить группу Telegram для отчета ${name}`} aria-expanded={opened(p.id, "report")}
          onClick={() => toggle(p.id, "report")}>+ Группа Telegram</button> : note && <small>{note.text}</small>}</div>
    </>;
  }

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
          {states && rows.some((p) => states.has(p.id)) && <div className="site-columns" aria-hidden="true">
            <span>Сайт</span><span>Тариф</span><span>Визиты за неделю, без роботов</span><span>Отчет в Telegram</span><span>Подключения</span>
          </div>}
          {rows.map((p) => {
            const promotion = p.role === "owner" && (p.promotion ? promotionLabel[p.promotion] : "Нет данных о продвижении");
            // Крупно сам сайт: имя проекта часто повторяет почту аккаунта. Имя рядом, только если адрес у двух проектов один
            const address = (x: Project) => x.site_url ? siteHost(x.site_url) ?? x.site_url : null;
            const host = address(p);
            const shown = host && decodeHost(host);
            const site = states?.get(p.id);
            // Чужой сайт только для просмотра: действия внутри его кабинета не предлагаем
            const view = p.role === "team_viewer";
            const full = site && siteStep(site, p, me);
            const step: SiteStep | undefined = full && view && !full.action?.account ? { text: full.text } : full;
            const twin = host !== null && (list?.projects ?? []).filter((x) => address(x) === host).length > 1;
            return (
              <article key={p.id} className={`site-row${site ? " site-row-full" : ""}${p.lead ? " site-led" : ""}`} tabIndex={-1}
                ref={(el) => { if (el) cards.current.set(p.id, el); else cards.current.delete(p.id); }}
                aria-label={`Сайт ${shown ?? p.name}`}>
                <div className="site-row-text">
                  <span className="site-name">{site
                    ? <button type="button" className="site-open" title="Открыть обзор" disabled={busy} onClick={() => void choose(p)}>{shown ?? p.name}</button>
                    : <b>{shown ?? p.name}</b>}{p.id === me.client.id && <Badge tone="ok">Выбран</Badge>}<SiteTags test={p.test} lead={p.lead} /></span>
                  {step
                    ? <>
                      {(host === null || twin) && <span className="small muted">{host === null ? "Адрес не указан" : p.name}</span>}
                      <span className={`site-next site-${site?.group}`}>{withContact(step.text)}</span>
                      {staff && p.role === "member" && <span className="small muted">Вы участник</span>}
                    </>
                    : <span className="small muted">{[host === null ? "Адрес не указан" : twin && p.name, promotion, staff && p.role === "member" && "Вы участник"].filter(Boolean).join(" · ")}</span>}
                </div>
                {site && facts(site, p)}
                {site && <ul className="site-services" aria-label="Подключения">
                  <li>{view ? <span className="small">{working(site)}</span> : <button type="button" className="site-report-open" aria-expanded={opened(p.id, "links")} aria-label={`Подключения ${shown ?? p.name}: ${working(site)}`}
                    onClick={() => toggle(p.id, "links")}>{working(site)}</button>}</li>
                  {SERVICES.filter((s) => shownService(s.key, site) && ["act", "unknown"].includes(site.services[s.key])).map((s) => {
                    const state = SERVICE_STATE[site.services[s.key]];
                    if (view) return <li key={s.key}><span className="small muted" title={`${s.name}: ${state.text}`}>{s.name}: {state.text}</span></li>;
                    return <li key={s.key}><button type="button" className={`site-service svc-${site.services[s.key]}`} disabled={busy}
                      title={`${s.name}: ${state.text}`} aria-label={`${s.name}: ${state.text}`} onClick={() => void choose(p, false, s.to)}>
                      <span aria-hidden="true">{state.mark}</span>{s.name}
                    </button></li>;
                  })}
                </ul>}
                <div className="site-card-actions">
                  {step?.action && <button type="button" className={`btn sm${site?.group === "act" ? " primary" : ""}`} disabled={busy}
                    aria-expanded={step.action.plan ? opened(p.id, "plan") : undefined}
                    onClick={() => { if (step.action?.plan) toggle(p.id, "plan"); else if (step.action?.account) navigate(step.action.to); else void choose(p, false, step.action?.to); }}>{step.action.label}</button>}
                  {step?.other && <button type="button" className="btn ghost sm" disabled={busy}
                    onClick={() => void choose(p, false, step.other?.to)}>{step.other.label}</button>}
                  {!step?.action && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void choose(p)}>Открыть обзор</button>}
                  {!site && p.role !== "team_viewer" && <Link className="btn ghost sm" to="/connect" aria-disabled={busy}
                    onClick={(e) => { e.preventDefault(); if (!busy) void choose(p, false, "/connect"); }}>Подключения</Link>}
                </div>
                {site && opened(p.id, "links") && <SiteConnections projectId={p.id} host={shown ?? p.name} busy={busy}
                  canAct={me.platform_role !== "client" || p.role === "owner"} shown={(key) => shownService(key, site)} onOpen={(to) => void choose(p, false, to)} onClose={() => setOpen(null)} />}
                {canPlan && opened(p.id, "plan") && <div className="site-plan">
                  <Suspense fallback={<p role="status">Загружаем тариф…</p>}>
                    <PlanPanel clientId={p.id} name={shown ?? p.name} onChanged={() => showPlan(p.id)} onClose={() => setOpen(null)} />
                  </Suspense>
                  <Link className="small" to={`/admin/clients/${encodeURIComponent(p.id)}`}>Карточка клиента</Link>
                </div>}
                {opened(p.id, "report") && <SiteReport projectId={p.id} host={shown ?? p.name} owner={p.role === "owner"}
                  onChats={refreshSummary} onInvite={() => { invited.current = true; }} onSetup={() => void choose(p, false, "/notifications")} onClose={() => setOpen(null)} />}
              </article>
            );
          })}
        </div>
      </div>
    );
  }

  if (teamId && list) {
    const allowed = list.projects.some((p) => p.id === teamId && p.role === "team_viewer");
    return <section className="stack">
      <div><Link className="btn sm" to="/sites">Все мои сайты</Link></div>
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
        {!firstSite && adding && <form className="stack site-add-form" onSubmit={(e) => void create(e)}>
          <label>Адрес сайта
            <input className="input" inputMode="url" autoCapitalize="none" ref={addressInput} value={address} onChange={(e) => { setAddress(e.target.value); setDuplicate(null); }} placeholder="example.ru" maxLength={300} required />
          </label>
          <p className="small muted">У каждого сайта свои подключения, статьи и статистика.</p>
          {matchingSite && <div role="alert">
            Этот сайт уже добавлен.
            <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(matchingSite, true)}>Открыть карточку сайта</button>
          </div>}
          <div className="row">
            <button type="submit" className="btn primary" disabled={busy || atLimit || !siteHost(address)}>{busy ? "Подождите…" : "Создать сайт"}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setAdding(false); setDuplicate(null); setError(null); }}>Отмена</button>
          </div>
        </form>}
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
        {error && <div className="err" role="alert">{withContact(error)}</div>}
        <p className="small muted">Своих сайтов: {owned.length} из {limit}.{atLimit ? " Больше добавить нельзя." : ""}</p>
        {me.platform_role === "super_admin" && <TeamSettings projects={list.projects} onChanged={() => setAttempt((n) => n + 1)} />}
      </>}
    </section>
  );
}
