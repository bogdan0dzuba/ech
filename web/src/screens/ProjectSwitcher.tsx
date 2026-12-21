import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { toast } from "../ui/kit";
import type { Project } from "../api/types";

export const promotionLabel: Record<NonNullable<Project["promotion"]>, string> = {
  enabled: "Продвижение подключено",
  finishing: "Завершаем оплаченные статьи",
  completed: "Продвижение завершено",
  scheduled: "Начало работ запланировано",
  setup: "Продвижение не подключено",
  awaiting_payment: "Ждем подтверждения оплаты",
  paused: "Работы приостановлены",
};

/** Текущий проект как карточка; для обычного входа это переключатель проектов и кнопка «Новый проект» (решение 107). */
export function ProjectSwitcher() {
  const me = useMe();
  const { switchProject, addProject } = useSession();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [site, setSite] = useState("");
  const [error, setError] = useState<string | null>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const popId = useId();
  const url = me.site?.url.replace(/^https?:\/\//, "") ?? "сайт не указан";

  useEffect(() => {
    if (!open) return;
    const down = (e: Event) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", down);
    document.addEventListener("touchstart", down);
    return () => {
      document.removeEventListener("mousedown", down);
      document.removeEventListener("touchstart", down);
    };
  }, [open]);

  // Режим «поддержка»: это кабинет клиента, проекты админа не показываются и не переключаются
  if (me.support) {
    return (
      <div className="site-card">
        <b>{me.client.name}</b>
        <span>{url}</span>
      </div>
    );
  }

  const projects: Project[] = me.projects && me.projects.length > 0 ? me.projects : [{ id: me.client.id, name: me.client.name, slug: me.client.slug, role: me.membership_role, site_url: me.site?.url ?? null, current: true }];
  const close = (refocus: boolean) => {
    setOpen(false);
    setAdding(false);
    setError(null);
    if (refocus) button.current?.focus();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.stopPropagation();
      close(true);
    }
  };

  async function choose(p: Project) {
    if (p.id === me.client.id) return close(true);
    setBusy(true);
    try {
      await switchProject(p.id);
      close(false);
      navigate(siteOverviewPath(me)); // экраны другого проекта начинают с обзора
    } catch (e) {
      toast(projectErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await addProject({ name: name.trim(), ...(site.trim() ? { site_url: site.trim() } : {}) });
      setName("");
      setSite("");
      close(false);
      navigate(siteOverviewPath(me));
    } catch (err) {
      setError(projectErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="proj-wrap" ref={wrap} onKeyDown={onKeyDown}>
      <button
        ref={button}
        type="button"
        className="site-card proj-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        aria-label={`Сайт: ${me.client.name}. Сменить сайт`}
        onClick={() => setOpen((v) => !v)}
      >
        <b>{me.client.name}</b>
        <span>{url}</span>
        <span className="proj-caret" aria-hidden="true">▾</span>
      </button>
      {open && (
        <div className="pop proj-pop" id={popId} role="menu" aria-label="Сайты">
          {projects.map((p) => (
            <button key={p.id} type="button" role="menuitemradio" aria-checked={p.id === me.client.id} className="it proj-item" disabled={busy} onClick={() => void choose(p)}>
              <span className="proj-name">
                <b>{p.name}</b>
                <span>{p.site_url?.replace(/^https?:\/\//, "") ?? "сайт не указан"}{p.role === "member" ? " · вы участник" : ""}</span>
                {p.role === "owner" && p.promotion && <span>{promotionLabel[p.promotion]}</span>}
              </span>
              {p.id === me.client.id && <span aria-hidden="true">✓</span>}
            </button>
          ))}
          <hr />
          {adding ? (
            <form className="proj-form" onSubmit={(e) => void create(e)}>
              <label>
                Название сайта или компании
                <input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required autoFocus autoComplete="off" />
              </label>
              <label>
                Адрес сайта (можно указать позже)
                <input value={site} onChange={(e) => setSite(e.target.value)} maxLength={300} placeholder="example.ru" autoComplete="off" inputMode="url" />
              </label>
              <p className="small muted">Для нового сайта тариф и оплату оформляют отдельно. Оплата другого сайта на него не переносится.</p>
              {error && <div className="err" role="alert">{error}</div>}
              <div className="row">
                <button type="submit" className="btn sm primary" disabled={busy || name.trim() === ""}>
                  {busy ? "Создаем…" : "Создать"}
                </button>
                <button type="button" className="btn sm" onClick={() => close(true)} disabled={busy}>
                  Отмена
                </button>
              </div>
            </form>
          ) : (
            <button type="button" role="menuitem" className="it" onClick={() => setAdding(true)}>
              Добавить сайт
            </button>
          )}
        </div>
      )}
    </div>
  );
}
