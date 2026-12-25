import { useEffect, useId, useRef, useState, type FocusEvent, type KeyboardEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { hasSection } from "../roles";
import { SiteTags } from "../ui/SiteTags";
import { toast } from "../ui/kit";
import type { Me, Project } from "../api/types";
import { readableSite } from "../domain";
import { useTrackMoves, watchMoves } from "./lastMove";
import { sectionFor } from "./siteNext";
import { emptyOwn, SEARCH_FROM, siteMatches } from "./siteSearch";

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
  useTrackMoves();
  const selected = viewedSite(me, location.pathname, location.search);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState("");
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const tabbing = useRef(false);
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

  useEffect(() => {
    if (!open) return;
    setQuery("");
    search.current?.focus();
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
  // убранные командой в архив не показываем, тестовые внизу: рука идет к рабочим сайтам
  const listed = projects.filter((p) => p.id === selected.id || (!emptyOwn(me, p) && !p.archived)).sort((a, b) => Number(a.test ?? false) - Number(b.test ?? false));
  const found = listed.filter((p) => siteMatches(p, query));
  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    tabbing.current = e.key === "Tab";
    if (!open) return;
    if (e.key === "Escape") {
      e.stopPropagation();
      close(true);
    }
  };

  // Уход клавишей Tab закрывает список, как в меню аккаунта: иначе фокус попадал на пункты, которые он закрывает.
  // Фокус, который забрал сам экран (карточка ссылки после загрузки), список не закрывает.
  const onBlur = (e: FocusEvent<HTMLDivElement>) => {
    const left = tabbing.current;
    tabbing.current = false;
    if (open && left && e.relatedTarget && !wrap.current?.contains(e.relatedTarget as Node)) setOpen(false);
  };

  async function choose(p: Project) {
    if (p.role === "team_viewer") {
      close(false);
      navigate(`/sites?team=${encodeURIComponent(p.id)}`);
      onNavigate?.();
      return;
    }
    // Остаемся в том же разделе: «Подключения» одного сайта открывают «Подключения» другого.
    const to = sectionFor(location.pathname, siteOverviewPath(me));
    if (p.id === me.client.id) {
      // выбор показанного сайта отменяет еще идущее переключение на другой
      void switchProject(p.id).catch((e) => toast(projectErrorText(e)));
      close(false);
      navigate(to);
      onNavigate?.();
      return;
    }
    setBusy(true);
    const movedTo = watchMoves();
    try {
      const latest = await switchProject(p.id);
      close(false);
      if (!latest) return;
      const moved = movedTo();
      if (moved) {
        // Пока сайт переключался, человек сам открыл другой экран (например, «Все мои сайты»): остаемся там (№1206)
        if (moved.to !== moved.path) navigate(moved.to, { replace: true });
        return;
      }
      navigate(to);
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
        <div className="pop proj-pop">
          {listed.length >= SEARCH_FROM && <input ref={search} className="input proj-search" type="search" aria-label="Найти сайт"
            placeholder="Найти сайт" value={query} onChange={(e) => setQuery(e.target.value)} maxLength={200}
            onKeyDown={(e) => { if (e.key === "Enter" && found.length === 1 && !busy) void choose(found[0]); }} />}
          <div id={popId} role="menu" aria-label="Сайты">
          {found.length === 0 && <p className="small muted proj-none" role="status">Таких сайтов нет.</p>}
          {found.map((p) => {
            const site = domain(p);
            // имя проекта только там, где без него два пункта не различить или сайта нет
            const extra = [
              !site ? "сайт не указан" : projects.filter((x) => domain(x) === site).length > 1 ? p.name : "",
              p.lead ? "" : p.team_shared || p.role === "team_viewer" ? "общий сайт команды" : p.role === "member" ? "вы участник" : "",
            ].filter(Boolean).join(" · ");
            return (
            <button key={p.id} type="button" role="menuitemradio" aria-checked={p.id === selected.id} className="it proj-item" disabled={busy} onClick={() => void choose(p)}>
              <span className="proj-name">
                <b>{site ?? p.name}</b>
                {extra && <span>{extra}</span>}
                <SiteTags test={p.test} tag={p.test_tag} lead={p.lead} />
                {p.role === "owner" && p.promotion && <span>{promotionLabel[p.promotion]}</span>}
              </span>
              {p.id === selected.id && <span aria-hidden="true">✓</span>}
            </button>
            );
          })}
          <hr />
          <button type="button" role="menuitem" className="it" onClick={() => {
            close(false);
            navigate(hasSection(me, "clients") ? "/admin/clients" : "/sites");
            onNavigate?.();
          }}>{hasSection(me, "clients") ? "Все клиенты" : "Все мои сайты"}</button>
          <button type="button" role="menuitem" className="it" onClick={() => {
            close(false);
            const first = me.platform_role === "client" && projects.length === 1 && !me.site && me.membership_role === "owner";
            navigate(first ? "/connect?step=site&guided=1" : "/sites?add=1");
            onNavigate?.();
          }}>Добавить сайт</button>
          </div>
        </div>
      )}
    </div>
  );
}
