import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Project, type ProjectList } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { promotionLabel } from "./ProjectSwitcher";
import { TeamOverview, TeamSettings } from "./TeamOverview";
import "./MySites.css";

/** Имя сайта для подсказки о дубле совпадает с проверкой сервера: без www, пути и протокола. */
export function siteHost(value: string): string | null {
  const raw = value.trim();
  if (!raw) return null;
  try {
    const url = new URL(raw.includes("://") ? raw : `https://${raw}`);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    return url.hostname.toLowerCase().replace(/^www\./, "") || null;
  } catch {
    return null;
  }
}

export function existingSite(projects: Project[], address: string): Project | undefined {
  const host = siteHost(address);
  return host ? projects.find((p) => p.site_url && siteHost(p.site_url) === host) : undefined;
}

/** Список проектов аккаунта. В режиме поддержки маршруты аккаунта закрыты. */
export function MySites() {
  const me = useMe();
  return me.support ? null : <SitesForAccount key={me.user.id} />;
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
  const params = new URLSearchParams(location.search);
  const teamId = params.get("team");
  const addRequested = params.get("add") === "1";
  const [adding, setAdding] = useState(addRequested);
  const addressInput = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<Project | null>(null);
  const [busy, setBusy] = useState(false);
  // При смене проекта оболочка пересоздает экран. Передаем цель фокуса через переход.
  const focused = location.state?.focusSite;
  const cards = useRef(new Map<string, HTMLElement>());

  useEffect(() => {
    let active = true;
    setLoadError(null);
    setList(null);
    api.listProjects().then((data) => { if (active) setList(data); })
      .catch((e: unknown) => { if (active) setLoadError(projectErrorText(e)); });
    return () => { active = false; };
  }, [api, attempt]);

  useEffect(() => {
    if (!focused || !list) return;
    const card = cards.current.get(focused);
    const group = card?.closest("details");
    if (group) group.open = true;
    card?.focus();
  }, [focused, list]);

  const owned = list?.projects.filter((p) => p.role === "owner") ?? [];
  const member = list?.projects.filter((p) => p.role === "member") ?? [];
  const team = list?.projects.filter((p) => p.team_shared || p.role === "team_viewer") ?? [];
  const firstSite = me.platform_role === "client" && owned.length === 1 && owned[0].id === me.client.id &&
    !owned[0].site_url && !member.length;
  const atLimit = list !== null && owned.length >= list.limit;
  const matchingSite = duplicate ?? existingSite(list?.projects ?? [], address);

  useEffect(() => {
    if (addRequested) setAdding(true);
  }, [addRequested]);

  useEffect(() => {
    if (adding && list && !atLimit) addressInput.current?.focus();
  }, [adding, list, atLimit]);

  async function choose(project: Project, showCard = false, connections = false) {
    if (project.role === "team_viewer") {
      navigate(`/sites?team=${encodeURIComponent(project.id)}`);
      return;
    }
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      if (project.id !== me.client.id) await switchProject(project.id);
      if (showCard) {
        setAdding(false);
        setDuplicate(null);
        navigate(location.pathname + location.search + location.hash, { replace: true, state: { focusSite: project.id } });
        setAttempt((n) => n + 1);
      } else {
        navigate(connections ? "/connect" : siteOverviewPath(me));
      }
    } catch (e) {
      setError(projectErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    if (busy || !list || atLimit || !name.trim() || !address.trim()) return;
    const match = existingSite(list.projects, address);
    if (match) {
      setDuplicate(match);
      setError(null);
      return;
    }
    setBusy(true);
    setError(null);
    setDuplicate(null);
    try {
      await addProject({ name: name.trim(), site_url: address.trim() });
      setAdding(false);
      setName("");
      setAddress("");
      navigate(siteOverviewPath(me));
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "project_exists") {
        // Другой запрос мог добавить сайт после загрузки списка.
        try {
          const fresh = await api.listProjects();
          setList(fresh);
          const found = existingSite(fresh.projects, address);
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

  function group(title: string, projects: Project[]) {
    return (
      <div className="stack">
        <h3>{title}</h3>
        {projects.length === 0 && <p className="small muted">Сайтов нет.</p>}
        {projects.map((p) => (
          <article key={p.id} className="card stack" tabIndex={-1}
            ref={(el) => { if (el) cards.current.set(p.id, el); else cards.current.delete(p.id); }}
            aria-label={`Сайт ${p.name}`}>
            <div className="panel-title"><b>{p.name}</b>{p.id === me.client.id && <span className="small">Текущий сайт</span>}</div>
            <span className="small muted">{p.site_url ?? "Адрес не указан"}</span>
            {p.role !== "team_viewer" && <span className="small">{p.role === "owner" ? "Вы владелец" : "Вы участник"}</span>}
            {p.role === "owner" && <span className="small">{p.promotion ? promotionLabel[p.promotion] : "Нет данных о продвижении"}</span>}
            <div className="site-card-actions">
              <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(p)}>Открыть обзор</button>
              {p.role !== "team_viewer" && <Link className="btn sm" to="/connect" aria-disabled={busy}
                onClick={(e) => { e.preventDefault(); if (!busy) void choose(p, false, true); }}>Подключения</Link>}
            </div>
          </article>
        ))}
      </div>
    );
  }

  if (teamId && list) {
    const allowed = list.projects.some((p) => p.id === teamId && p.role === "team_viewer");
    return <section className="stack">
      <div><Link className="btn sm" to="/sites">Все мои сайты</Link></div>
      {allowed ? <TeamOverview key={teamId} projectId={teamId} /> : <p role="alert">Общий сайт недоступен.</p>}
    </section>;
  }

  return (
    <section className="card stack my-sites" id="my-sites" aria-labelledby="my-sites-heading">
      <h2 id="my-sites-heading">Мои сайты</h2>
      {!list && !loadError && <p role="status">Загружаем сайты…</p>}
      {loadError && <div role="alert">{loadError} <button type="button" className="btn sm" onClick={() => setAttempt((n) => n + 1)}>Повторить</button></div>}
      {list && <>
        {firstSite && <div><Link className="btn primary" to="/connect?step=site&guided=1">Подключить сайт</Link></div>}
        {!firstSite && !adding && <div><button type="button" className="btn primary" disabled={atLimit || busy} onClick={() => { setAdding(true); setError(null); }}>Добавить сайт</button></div>}
        {!firstSite && adding && <form className="stack site-add-form" onSubmit={(e) => void create(e)}>
          <label>Адрес сайта
            <input className="input" inputMode="url" autoCapitalize="none" ref={addressInput} value={address} onChange={(e) => { setAddress(e.target.value); setDuplicate(null); }} placeholder="example.ru" maxLength={300} required />
          </label>
          <label>Название сайта или компании
            <input className="input" value={name} onChange={(e) => { setName(e.target.value); setDuplicate(null); }} maxLength={200} required />
          </label>
          <p className="small muted">У каждого сайта свои подключения, статьи и статистика.</p>
          {matchingSite && <div role="alert">
            Сайт уже добавлен как «{matchingSite.name}».
            <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(matchingSite, true)}>Открыть карточку сайта</button>
          </div>}
          <div className="row">
            <button type="submit" className="btn primary" disabled={busy || atLimit || !name.trim() || !address.trim()}>{busy ? "Подождите…" : "Создать сайт"}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setAdding(false); setDuplicate(null); setError(null); }}>Отмена</button>
          </div>
        </form>}
        <p className="small muted">Сайтов в собственности: {owned.length} из {list.limit}. Участие в других сайтах в предел не входит.</p>
        {team.length > 0 && group("Общий сайт команды", team)}
        {group("Мои сайты как владельца", owned.filter((p) => !p.team_shared))}
        {member.some((p) => !p.team_shared) && group("Сайты, где я участник", member.filter((p) => !p.team_shared))}
        {error && <div className="err" role="alert">{error}</div>}
        {atLimit && <p className="small muted">Достигнут предел собственных сайтов.</p>}
        {me.platform_role === "super_admin" && <TeamSettings projects={list.projects} onChanged={() => setAttempt((n) => n + 1)} />}
      </>}
    </section>
  );
}
