import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { useApi } from "../api/context";
import { ApiRequestError, type Me, type Project, type ProjectList } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { decodeHost } from "../domain";
import { projectErrorText } from "../errors";
import { withContact } from "../ui/contact";
import { watchMoves } from "./lastMove";
import { emptyOwn, siteHost } from "./siteSearch";
import type { SiteRows } from "./useSiteRows";

export function existingSite(projects: Project[], address: string): Project | undefined {
  const host = siteHost(address);
  return host ? projects.find((p) => p.site_url && siteHost(p.site_url) === host) : undefined;
}

/** Сколько своих сайтов есть и сколько можно. Сервер считает и скрытый пустой проект: мест для новых сайтов на него меньше. */
export function siteLimit(me: Me, list: ProjectList): { owned: number; limit: number; full: boolean } {
  const hidden = list.projects.filter((p) => emptyOwn(me, p)).length;
  const owned = list.projects.filter((p) => p.role === "owner" && !emptyOwn(me, p)).length;
  return { owned, limit: list.limit - hidden, full: owned >= list.limit - hidden };
}

/** Форма «Добавить сайт». Сотрудник после нее сразу просит доступы у клиента, хозяин сайта начинает с обзора. */
export function AddSite({ list, rows, initial = "", onList, onExisting, onFull, onClose }: {
  list: ProjectList;
  /** Адрес уже известен: например, из заявки в «Продажах». */
  initial?: string;
  rows: SiteRows;
  onList: (list: ProjectList) => void;
  /** Такой сайт уже есть: открыть его. */
  onExisting: (project: Project) => void;
  /** Сервер отказал: место кончилось, список пора перечитать. */
  onFull: () => void;
  /** left: человек уже ушел на другой экран, адрес трогать нельзя (№1206). */
  onClose: (left?: boolean) => void;
}) {
  const me = useMe();
  const api = useApi();
  const { addProject } = useSession();
  const navigate = useNavigate();
  const [address, setAddress] = useState(initial);
  const [duplicate, setDuplicate] = useState<Project | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const { busy, setBusy, setError } = rows;
  const { full } = siteLimit(me, list);
  // Сайт коллеги добавить второй раз можно: решает сервер
  const own = (all: ProjectList) => all.projects.filter((p) => !p.lead);
  const match = duplicate ?? existingSite(own(list).filter((p) => !emptyOwn(me, p)), address);

  useEffect(() => {
    if (!full) input.current?.focus();
  }, [full]);

  async function create(e: FormEvent) {
    e.preventDefault();
    if (busy || full || !siteHost(address)) return;
    const same = existingSite(own(list), address);
    setError(null);
    setDuplicate(same ?? null);
    if (same) return;
    setBusy(true);
    try {
      const movedTo = watchMoves();
      // Имя проекта это домен: переименовать можно в «Настройках».
      await addProject({ name: decodeHost(siteHost(address)!).slice(0, 200), site_url: address.trim() });
      const moved = movedTo();
      onClose(moved !== null);
      if (moved) {
        // Человек уже открыл другой экран сам (№1206); запись прежнего сайта заменяем ее разделом
        if (moved.to !== moved.path) navigate(moved.to, { replace: true });
        return;
      }
      navigate(me.platform_role === "client" ? siteOverviewPath(me) : ACCESS_INVITE_PATH);
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "project_exists") {
        // Другой запрос мог добавить сайт после загрузки списка.
        try {
          const fresh = await api.listProjects();
          onList(fresh);
          const found = existingSite(own(fresh), address);
          if (found) setDuplicate(found);
          else setError(projectErrorText(e));
        } catch {
          setError(projectErrorText(e));
        }
      } else {
        setError(projectErrorText(e));
        if (e instanceof ApiRequestError && e.code === "project_limit") onFull();
      }
    } finally {
      setBusy(false);
    }
  }

  return <form className="stack site-add-form" onSubmit={(e) => void create(e)}>
    <label>Адрес сайта
      <input className="input" inputMode="url" autoCapitalize="none" ref={input} value={address} onChange={(e) => { setAddress(e.target.value); setDuplicate(null); }} placeholder="example.ru" maxLength={300} required />
    </label>
    <p className="small muted">У каждого сайта свои подключения, статьи и статистика.</p>
    {match && <div role="alert">
      Этот сайт уже добавлен.
      <button type="button" className="btn sm" disabled={busy} onClick={() => onExisting(match)}>Открыть карточку сайта</button>
    </div>}
    <div className="row">
      <button type="submit" className="btn primary" disabled={busy || full || !siteHost(address)}>{busy ? "Подождите…" : "Создать сайт"}</button>
      <button type="button" className="btn" disabled={busy} onClick={() => { setError(null); onClose(); }}>Отмена</button>
    </div>
    {rows.error && <div className="err" role="alert">{withContact(rows.error)}</div>}
  </form>;
}
