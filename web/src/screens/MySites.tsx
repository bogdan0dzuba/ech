import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Project, type ProjectList } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { decodeHost } from "../domain";
import { Badge } from "../ui/kit";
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

  function group(title: string | null, projects: Project[]) {
    return (
      <div className="stack">
        {title && <h3>{title}</h3>}
        {projects.length === 0 && <p className="small muted">Сайтов нет.</p>}
        <div className="site-rows">
          {projects.map((p) => {
            const promotion = p.role === "owner" && (p.promotion ? promotionLabel[p.promotion] : "Нет данных о продвижении");
            // Крупно сам сайт: имя проекта часто повторяет почту аккаунта. Имя рядом, только если адрес у двух проектов один
            const address = (x: Project) => x.site_url ? siteHost(x.site_url) ?? x.site_url : null;
            const host = address(p);
            const shown = host && decodeHost(host);
            const twin = host !== null && (list?.projects ?? []).filter((x) => address(x) === host).length > 1;
            return (
              <article key={p.id} className="site-row" tabIndex={-1}
                ref={(el) => { if (el) cards.current.set(p.id, el); else cards.current.delete(p.id); }}
                aria-label={`Сайт ${shown ?? p.name}`}>
                <div className="site-row-text">
                  <b>{shown ?? p.name}</b>
                  <span className="small muted">{[host === null ? "Адрес не указан" : twin && p.name, promotion].filter(Boolean).join(" · ")}</span>
                </div>
                <div className="site-card-actions">
                  {p.id === me.client.id && <Badge tone="ok">Выбран</Badge>}
                  <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(p)}>Открыть обзор</button>
                  {p.role !== "team_viewer" && <Link className="btn ghost sm" to="/connect" aria-disabled={busy}
                    onClick={(e) => { e.preventDefault(); if (!busy) void choose(p, false, true); }}>Подключения</Link>}
                </div>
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
        {!firstSite && !adding && <div><button type="button" className="btn" disabled={atLimit || busy} onClick={() => { setAdding(true); setError(null); }}>Добавить сайт</button></div>}
        {!firstSite && adding && <form className="stack site-add-form" onSubmit={(e) => void create(e)}>
          <label>Адрес сайта
            <input className="input" inputMode="url" autoCapitalize="none" ref={addressInput} value={address} onChange={(e) => { setAddress(e.target.value); setDuplicate(null); }} placeholder="example.ru" maxLength={300} required />
          </label>
          <label>Название сайта или компании
            <input className="input" value={name} onChange={(e) => { setName(e.target.value); setDuplicate(null); }} maxLength={200} required />
          </label>
          <p className="small muted">У каждого сайта свои подключения, статьи и статистика.</p>
          {matchingSite && <div role="alert">
            Этот сайт уже добавлен.
            <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(matchingSite, true)}>Открыть карточку сайта</button>
          </div>}
          <div className="row">
            <button type="submit" className="btn primary" disabled={busy || atLimit || !name.trim() || !address.trim()}>{busy ? "Подождите…" : "Создать сайт"}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setAdding(false); setDuplicate(null); setError(null); }}>Отмена</button>
          </div>
        </form>}
        {team.length > 0 && group("Общий сайт команды", team)}
        {group(team.length > 0 || member.some((p) => !p.team_shared) ? "Вы владелец" : null, owned.filter((p) => !p.team_shared))}
        {member.some((p) => !p.team_shared) && group("Вы участник", member.filter((p) => !p.team_shared))}
        {error && <div className="err" role="alert">{error}</div>}
        <p className="small muted">Своих сайтов: {owned.length} из {list.limit}.{atLimit ? " Больше добавить нельзя." : ""}</p>
        {me.platform_role === "super_admin" && <TeamSettings projects={list.projects} onChanged={() => setAttempt((n) => n + 1)} />}
      </>}
    </section>
  );
}
