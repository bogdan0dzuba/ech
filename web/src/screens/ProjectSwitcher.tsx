import { useEffect, useId, useRef, useState, type FocusEvent, type KeyboardEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { toast } from "../ui/kit";
import type { Me, Project } from "../api/types";
import { readableSite } from "../domain";

export const promotionLabel: Record<NonNullable<Project["promotion"]>, string> = {
  enabled: "Продвижение подключено",
  finishing: "Завершаем оплаченные статьи",
  completed: "Продвижение завершено",
  scheduled: "Начало работ запланировано",
  setup: "Продвижение не подключено",
  awaiting_payment: "Ждем подтверждения оплаты",
  paused: "Работы приостановлены",
};

/** Общий обзор открывается отдельно от проекта, выбранного для запросов кабинета. */
export function viewedSite(me: Me, pathname: string, search: string) {
  const id = pathname === "/sites" ? new URLSearchParams(search).get("team") : null;
  const team = !me.support && id ? me.projects?.find((p) => p.id === id && p.role === "team_viewer") : undefined;
  return team
    ? { id: team.id, name: team.name, url: team.site_url, team: true }
    : { id: me.client?.id ?? "", name: me.client?.name ?? "", url: me.site?.url ?? null, team: false };
}

const domain = (p: Project) => readableSite(p.site_url);

/** Текущий проект как карточка; для обычного входа это переключатель проектов и кнопка «Новый проект» (решение 107). */
export function ProjectSwitcher({ onNavigate }: { onNavigate?: () => void }) {
  const me = useMe();
  const { switchProject } = useSession();
  const navigate = useNavigate();
  const location = useLocation();
  const selected = viewedSite(me, location.pathname, location.search);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const popId = useId();
  // В карточке сам сайт, а не имя проекта: оно часто повторяет почту аккаунта (замечание владельца 22.12).
  const host = readableSite(selected.url);
  // два проекта с одним адресом: без названия их не различить и в закрытой кнопке
  const twin = Boolean(host) && (me.projects ?? []).filter((p) => domain(p) === host).length > 1;
  const title = host ?? selected.name;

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
        <b>{title}</b>
        {!host && <span>сайт не указан</span>}
      </div>
    );
  }

  const projects: Project[] = me.projects && me.projects.length > 0 ? me.projects : [{ id: me.client.id, name: me.client.name, slug: me.client.slug, role: me.membership_role, site_url: me.site?.url ?? null, current: true }];
  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.stopPropagation();
      close(true);
    }
  };

  // Уход клавишей Tab закрывает список, как в меню аккаунта: иначе фокус попадал на пункты, которые он закрывает.
  const onBlur = (e: FocusEvent<HTMLDivElement>) => {
    if (open && e.relatedTarget && !wrap.current?.contains(e.relatedTarget as Node)) setOpen(false);
  };

  async function choose(p: Project) {
    if (p.role === "team_viewer") {
      close(false);
      navigate(`/sites?team=${encodeURIComponent(p.id)}`);
      onNavigate?.();
      return;
    }
    if (p.id === me.client.id) {
      close(false);
      navigate(siteOverviewPath(me));
      onNavigate?.();
      return;
    }
    setBusy(true);
    try {
      await switchProject(p.id);
      close(false);
      navigate(siteOverviewPath(me)); // экраны другого проекта начинают с обзора
      onNavigate?.();
    } catch (e) {
      toast(projectErrorText(e));
    } finally {
      setBusy(false);
    }
  }


  return (
    <div className="proj-wrap" ref={wrap} onKeyDown={onKeyDown} onBlur={onBlur}>
      <button
        ref={button}
        type="button"
        className="site-card proj-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        aria-label={`Сайт: ${title}${twin ? ` (${selected.name})` : ""}. Сменить сайт`}
        onClick={() => setOpen((v) => !v)}
      >
        <b>{title}</b>
        {!host && <span>сайт не указан</span>}
        {twin && <span>{selected.name}</span>}
        <span className="proj-caret" aria-hidden="true">▾</span>
      </button>
      {open && (
        <div className="pop proj-pop" id={popId} role="menu" aria-label="Сайты">
          {projects.map((p) => {
            const site = domain(p);
            // имя проекта только там, где без него два пункта не различить или сайта нет
            const extra = [
              !site ? "сайт не указан" : projects.filter((x) => domain(x) === site).length > 1 ? p.name : "",
              p.team_shared || p.role === "team_viewer" ? "общий сайт команды" : p.role === "member" ? "вы участник" : "",
            ].filter(Boolean).join(" · ");
            return (
            <button key={p.id} type="button" role="menuitemradio" aria-checked={p.id === selected.id} className="it proj-item" disabled={busy} onClick={() => void choose(p)}>
              <span className="proj-name">
                <b>{site ?? p.name}</b>
                {extra && <span>{extra}</span>}
                {p.role === "owner" && p.promotion && <span>{promotionLabel[p.promotion]}</span>}
              </span>
              {p.id === selected.id && <span aria-hidden="true">✓</span>}
            </button>
            );
          })}
          <hr />
          <button type="button" role="menuitem" className="it" onClick={() => {
            close(false);
            navigate("/sites");
            onNavigate?.();
          }}>Все мои сайты</button>
          <button type="button" role="menuitem" className="it" onClick={() => {
            close(false);
            const first = me.platform_role === "client" && projects.length === 1 && !me.site && me.membership_role === "owner";
            navigate(first ? "/connect?step=site&guided=1" : "/sites?add=1");
            onNavigate?.();
          }}>Добавить сайт</button>
        </div>
      )}
    </div>
  );
}
