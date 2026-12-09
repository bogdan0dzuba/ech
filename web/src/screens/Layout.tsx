import { useEffect, useState, type ReactElement } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { IS_MOCK } from "../api";
import { isAdmin, useMe, useSession } from "../auth/session";
import { beginConnect } from "../auth/login";
import { hasSection } from "../roles";
import { useApi } from "../api/context";
import { errorText } from "../errors";
import { reconnectNotice } from "../setup";
import { AdminBadge, Banner, DemoTag, Logo, toast } from "../ui/kit";

const I = (d: string) => (
  <svg className="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={d} />
  </svg>
);
export const ICONS = {
  overview: I("M3 12h4l3-8 4 16 3-8h4"),
  plug: I("M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0V8zM12 18v4"),
  brief: I("M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6zM14 3v6h6M8 13h8M8 17h5"),
  blog: I("M4 4h16v16H4zM8 9h8M8 13h8M8 17h5"),
  set: I("M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 12h3M18 12h3M12 3v3M12 18v3"),
  more: I("M4 6h16M4 12h16M4 18h16"),
  money: I("M3 6h18v12H3zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"),
  users: I("M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM23 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"),
  log: I("M9 11l3 3 8-8M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9"),
  bell: I("M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0"),
  key: I("M21 2l-2 2m-7.6 7.6a5.5 5.5 0 1 1-7.8 7.8 5.5 5.5 0 0 1 7.8-7.8zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"),
};

export interface NavItem {
  to: string;
  label: string;
  icon: ReactElement;
  end?: boolean;
  short?: string;
  /** Пункт только для суперадмина: админ его не видит. */
  superOnly?: boolean;
  /** Ключ раздела в каталоге сервера (me.admin_sections): админ видит пункт, только если раздел ему открыт. */
  section?: string;
}

/** Разделы клиента. Каждый следующий PR добавляет сюда свои пункты. */
export const CLIENT_NAV: NavItem[] = [
  { to: "/", label: "Обзор", icon: ICONS.overview, end: true },
  { to: "/articles", label: "Блог", icon: ICONS.blog },
  { to: "/connect", label: "Подключение", icon: ICONS.plug },
  { to: "/brief", label: "Бриф", icon: ICONS.brief },
  { to: "/notifications", label: "Уведомления", icon: ICONS.bell },
  { to: "/settings", label: "Настройки", icon: ICONS.set, short: "Еще" },
];

/** Раздел админки: другой цвет и значок «Админ». Добавляется только для admin и super_admin. */
export const ADMIN_NAV: NavItem[] = [
  { to: "/admin/finance", label: "Финансы", icon: ICONS.money, section: "finance" },
  { to: "/admin/team", label: "Команда", icon: ICONS.users, superOnly: true, section: "team" },
  { to: "/admin/audit", label: "Журнал", icon: ICONS.log, section: "audit" },
  { to: "/admin/ai-keys", label: "Ключи ИИ", icon: ICONS.key, section: "ai_keys" },
  { to: "/admin/telegram-bot", label: "Telegram-бот", icon: ICONS.bell, section: "ai_keys" },
];

function Nav({ onNavigate }: { onNavigate?: () => void }) {
  const me = useMe();
  const adminItems = ADMIN_NAV.filter((it) => (!it.superOnly || me.platform_role === "super_admin") && (!it.section || hasSection(me, it.section)));
  return (
    <nav className="nav" aria-label="Разделы кабинета">
      {CLIENT_NAV.map((it) => (
        <NavLink key={it.to} to={it.to} end={it.end} onClick={onNavigate} className={({ isActive }) => (isActive ? "active" : "")}>
          {it.icon}
          {it.label}
        </NavLink>
      ))}
      {isAdmin(me.platform_role) && adminItems.length > 0 && (
        <div className="nav-admin" role="group" aria-label="Админка">
          <div className="nav-title">
            <span>Админка</span>
            <AdminBadge />
          </div>
          {adminItems.map((it) => (
            <NavLink key={it.to} to={it.to} onClick={onNavigate} className={({ isActive }) => `admin ${isActive ? "active" : ""}`}>
              {it.icon}
              {it.label}
            </NavLink>
          ))}
        </div>
      )}
    </nav>
  );
}

/** На всех экранах, пока подключение Яндекса требует действия. */
export function ReconnectBanner() {
  const me = useMe();
  const api = useApi();
  const notice = reconnectNotice(me);
  if (!notice) return null;
  const start = () => beginConnect(api).catch((e) => toast(errorText(e)));
  return (
    <Banner kind="warn">
      {notice.text}{" "}
      {notice.canReconnect && (
        <button className="btn sm primary" onClick={() => void start()}>
          Подключить заново
        </button>
      )}
    </Banner>
  );
}

export default function Layout() {
  const me = useMe();
  const { logout } = useSession();
  const loc = useLocation();
  const signOut = () => logout().catch(() => toast("Не удалось выйти: нет связи с сервером. Повторите."));
  const [menu, setMenu] = useState(false);
  useEffect(() => {
    window.scrollTo(0, 0);
    setMenu(false);
  }, [loc.pathname]);

  const project = me.client.name;
  const mobile = CLIENT_NAV.slice(0, 3);
  return (
    <div className="app">
      <aside className="side">
        <Logo to="/" />
        <div className="project-pill">
          <b>{project}</b>
          <span className="mono xs muted">{me.site?.url.replace(/^https?:\/\//, "") ?? "сайт не указан"}</span>
        </div>
        <Nav />
        <div style={{ marginTop: "auto" }} className="stack" >
          {IS_MOCK && <DemoTag label="Демо-режим" />}
          <span className="xs muted">{[me.user.display_name, me.user.yandex_login ?? me.user.email].filter(Boolean).join(" · ")}</span>
          <button className="btn sm" onClick={() => void signOut()}>
            Выйти
          </button>
        </div>
      </aside>
      <div className="main">
        <div className="topbar">
          <div className="row">
            <button className="btn sm burger" onClick={() => setMenu(true)} aria-label="Открыть меню">
              {ICONS.more}
            </button>
            <span className="small">
              <b>{project}</b>
            </span>
          </div>
          {IS_MOCK && <DemoTag label="Демо-режим: данные вымышленные" />}
        </div>
        <div className="content">
          <ReconnectBanner />
          <Outlet />
        </div>
      </div>
      <nav className="mobile-nav" aria-label="Быстрые разделы">
        {mobile.map((it) => (
          <NavLink key={it.to} to={it.to} end={it.end} className={({ isActive }) => (isActive ? "active" : "")}>
            {it.icon}
            {it.short ?? it.label}
          </NavLink>
        ))}
        <a
          href="#menu"
          onClick={(e) => {
            e.preventDefault();
            setMenu(true);
          }}
        >
          {ICONS.more}Меню
        </a>
      </nav>
      {menu && (
        <div className="sheet" role="dialog" aria-modal="true" aria-label="Меню кабинета">
          <div className="row-between">
            <Logo to="/" />
            <button className="btn sm" onClick={() => setMenu(false)}>
              Закрыть
            </button>
          </div>
          <Nav onNavigate={() => setMenu(false)} />
          <button className="btn" onClick={() => void signOut()}>
            Выйти
          </button>
        </div>
      )}
    </div>
  );
}
