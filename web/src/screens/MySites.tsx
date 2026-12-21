import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Project, type ProjectList } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { promotionLabel } from "./ProjectSwitcher";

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
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<Project | null>(null);
  const [busy, setBusy] = useState(false);
  // При смене проекта оболочка пересоздает экран. Передаем цель фокуса через переход.
  const location = useLocation();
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
  const member = list?.projects.filter((p) => p.role !== "owner") ?? [];
  const atLimit = list !== null && owned.length >= list.limit;

  async function choose(project: Project, showCard = false) {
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
        navigate(siteOverviewPath(me));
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
            <span className="small">{p.role === "owner" ? "Вы владелец" : "Вы участник"}</span>
            {p.role === "owner" && <span className="small">{p.promotion ? promotionLabel[p.promotion] : "Нет данных о продвижении"}</span>}
            {p.id !== me.client.id && <div><button type="button" className="btn sm" disabled={busy} onClick={() => void choose(p)}>Переключиться</button></div>}
          </article>
        ))}
      </div>
    );
  }

  return (
    <section className="card stack" id="my-sites" aria-labelledby="my-sites-heading">
      <h2 id="my-sites-heading">Мои сайты</h2>
      {!list && !loadError && <p role="status">Загружаем сайты…</p>}
      {loadError && <div role="alert">{loadError} <button type="button" className="btn sm" onClick={() => setAttempt((n) => n + 1)}>Повторить</button></div>}
      {list && <>
        <p className="small muted">Сайтов в собственности: {owned.length} из {list.limit}. Участие в других сайтах в предел не входит.</p>
        {group("Мои сайты как владельца", owned)}
        {group("Сайты, где я участник", member)}
        {error && <div className="err" role="alert">{error}</div>}
        {atLimit && <p className="small muted">Достигнут предел собственных сайтов.</p>}
        {!adding && <div><button type="button" className="btn" disabled={atLimit || busy} onClick={() => { setAdding(true); setError(null); }}>Добавить сайт</button></div>}
        {adding && <form className="stack" onSubmit={(e) => void create(e)}>
          <label>Название сайта или компании
            <input value={name} onChange={(e) => { setName(e.target.value); setDuplicate(null); }} maxLength={200} required />
          </label>
          <label>Адрес сайта
            <input value={address} onChange={(e) => { setAddress(e.target.value); setDuplicate(null); }} placeholder="example.ru" maxLength={300} required />
          </label>
          <p className="small muted">Новый сайт создается отдельно. Состояние продвижения зависит от подтверждения работ и оплаты.</p>
          {duplicate && <div role="alert">
            Сайт уже добавлен как «{duplicate.name}».
            <button type="button" className="btn sm" disabled={busy} onClick={() => void choose(duplicate, true)}>Открыть карточку сайта</button>
          </div>}
          <div className="row">
            <button type="submit" className="btn primary" disabled={busy || atLimit || !name.trim() || !address.trim()}>{busy ? "Подождите…" : "Создать сайт"}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setAdding(false); setDuplicate(null); setError(null); }}>Отмена</button>
          </div>
        </form>}
      </>}
    </section>
  );
}
