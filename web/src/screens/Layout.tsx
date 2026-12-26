import { lazy, Suspense, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactElement } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { IS_MOCK } from "../api";
import { isAdmin, siteOverviewPath, useMe, useSession } from "../auth/session";
import { beginConnect, beginGoogleConnect } from "../auth/login";
import { hasSection, isTeam } from "../roles";
import { loadRest, needed } from "../screenLoad";
import { ScreenApi, useApi } from "../api/context";
import { onLeftUnsaved } from "../api/events";
import type { Me } from "../api/types";
import { errorText, googleErrorText } from "../errors";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { readableSite } from "../domain";
import { reconnectNotice } from "../setup";
import { asksAdd, GA4_LOST_NOTE, losesGa4, mayAdd, GOOGLE_ADD_NOTE, GOOGLE_UNVERIFIED_ADD_NOTE, GOOGLE_UNVERIFIED_NOTE, googleReconnectNotice, warnsUnverified } from "../google";
import { helpUrl } from "../help";
import { AuditPendingClaim } from "./Audit";
import { AccountSwitchItems } from "./AccountSwitcher";
import { useTrackMoves } from "./lastMove";
import { ProjectSwitcher, viewedSite } from "./ProjectSwitcher";
import { adminStartPath, chosenStart } from "../startPage";
import { manageBack, siteBack, useLastPlace } from "./lastPlace";
import { emptyOwn } from "./siteSearch";
import { currentPromotion } from "./home/PromotionHome";
import { SiteOffBanner } from "./SiteOff";
import { CrashGuard } from "../ui/CrashGuard";
import { Banner, DemoTag, LoadingBlock, toast } from "../ui/kit";
import "../styles/v10-nav.css";
import "./MySites.css";
import { BRAND } from "../brand";

function V10Logo({ to = "/" }: { to?: string }) {
  return <Link className="v10-logo" to={to} aria-label={`${BRAND}, на главную`}>
    <span className="v10-logo-mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="white" strokeWidth="2.6" strokeLinecap="round">
        <path d="m7 15 2-8m3 12 3-14m2 12 2-8" />
      </svg>
    </span>
    {BRAND}
  </Link>;
}

const I = (d: string) => (
  <svg className="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={d} />
  </svg>
);
export const ICONS = {
  overview: I("M3 12h4l3-8 4 16 3-8h4"),
  back: I("M19 12H5M11 6l-6 6 6 6"),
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
  lock: I("M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3"),
  chart: I("M4 20V10M10 20V4M16 20v-7M22 20H2"),
  diag: I("M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3zM9 12l2 2 4-4"),
  ai: I("M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16z"),
  user: I("M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z"),
  heart: I("M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8l1.1 1.1L12 21.2l7.7-7.7 1.1-1.1a5.5 5.5 0 0 0 0-7.8z"),
  out: I("M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"),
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
  /** Раздел, с которым отдельный пункт не нужен: то же самое есть внутри него. */
  unless?: string;
  /** Другие адреса, на которых пункт тоже подсвечен (вкладки того же экрана). */
  also?: string[];
}

/**
 * Меню клиента: шесть разделов кабинета услуги (решение 134, docs/SERVICE-CABINET.md, раздел 2). Вкладки раздела
 * подсвечивают его пункт (also): «Статьи» это и план месяца, и вышедшие; «Настройки» это и анкета о компании, и уведомления.
 */
export const CLIENT_NAV: NavItem[] = [
  { to: "/", label: "Обзор", icon: ICONS.overview, end: true },
  { to: "/analytics", label: "Аналитика", icon: ICONS.chart },
  { to: "/articles", label: "Статьи", icon: ICONS.blog, also: ["/published", "/strategy"] },
  { to: "/ai", label: "Нейросети", icon: ICONS.ai },
  { to: "/connect", label: "Подключения", icon: ICONS.plug },
  { to: "/settings", label: "Настройки", icon: ICONS.set, also: ["/notifications", "/brief"] },
];

/**
 * «Работа по сайту»: технические экраны клиента для нашей команды (решение 134, раздел 3). Видят админ и режим
 * поддержки; клиенту экраны остаются по прямой ссылке (ничего не удаляется), но в меню их нет: числа ушли в «Аналитику»,
 * разрешение править сайт в «Настройки».
 */
export const WORK_NAV: NavItem[] = [
  { to: "/health", label: "Здоровье сайта", icon: ICONS.heart },
  { to: "/plan", label: "План оптимизации", icon: ICONS.log },
  { to: "/edit", label: "Безопасная правка", icon: ICONS.log },
  { to: "/audit", label: "Аудит сайта", icon: ICONS.diag },
];

/** Блок «Управление · для админов». Добавляется только для admin и super_admin. */
export const ADMIN_NAV: NavItem[] = [
  { to: "/admin/clients", label: "Клиенты", icon: ICONS.users, section: "clients" },
  { to: "/admin/finance", label: "Финансы", icon: ICONS.money, section: "finance" },
  { to: "/admin/finance/view", label: "Финансы", icon: ICONS.money, section: "finance_view", unless: "finance" },
  { to: "/admin/finance/receipts", label: "Поступления", icon: ICONS.money, section: "receipts", unless: "finance" },
  // у кого открыты «Финансы», тарифы видит там отдельной вкладкой
  { to: "/admin/finance/tariffs", label: "Тарифы", icon: ICONS.money, section: "tariffs", unless: "finance" },
  { to: "/admin/team", label: "Команда", icon: ICONS.users, superOnly: true, section: "team" },
  { to: "/admin/site-audit", label: "Аудит для продаж", icon: ICONS.diag, section: "clients" },
  { to: "/admin/leads", label: "Заявки аудита", icon: ICONS.users, section: "leads" },
  { to: "/admin/audit", label: "Журнал", icon: ICONS.log, section: "audit" },
  // Один пункт с вкладками «Ключи ИИ» | «Telegram-бот» (оба в разделе ai_keys, решение 52). Старые адреса открываются.
  { to: "/admin/ai-keys", label: "Ключи и боты", icon: ICONS.key, section: "ai_keys", also: ["/admin/telegram-bot"] },
  // второй фактор входа (Issue #64): у каждого админа, раздел не нужен
  { to: "/admin/security", label: "Защита входа", icon: ICONS.lock },
];

export function visibleAdminItems(me: Me) {
  return ADMIN_NAV.filter((it) => (!it.superOnly || me.platform_role === "super_admin")
    && (!it.section || hasSection(me, it.section)) && !(it.unless && hasSection(me, it.unless)));
}

function NavigationLink({ item, onNavigate }: { item: NavItem; onNavigate?: () => void }) {
  const path = useLocation().pathname;
  const onTab = item.also?.some((p) => path === p || path.startsWith(`${p}/`)) ?? false;
  if (onTab) return <Link to={item.to} onClick={onNavigate} aria-current="page" className="active">{item.icon}{item.label}</Link>;
  return <NavLink to={item.to} end={item.end} onClick={onNavigate} className={({ isActive }) => isActive ? "active" : ""}>{item.icon}{item.label}</NavLink>;
}

function ClientNav({ onNavigate }: { onNavigate?: () => void }) {
  const home = siteOverviewPath(useMe());
  const nav = useRef<HTMLElement>(null);
  const path = useLocation().pathname;
  useEffect(() => {
    const bar = nav.current;
    const link = bar?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!bar || !link || bar.scrollWidth <= bar.clientWidth) return;
    const rect = link.getBoundingClientRect();
    bar.scrollLeft += rect.left - bar.getBoundingClientRect().left + (rect.width - bar.clientWidth) / 2;
  }, [path]);
  return <nav className="v10-nav" ref={nav} aria-label="Разделы кабинета">
    {CLIENT_NAV.map((item) => <NavigationLink key={item.to} item={item.to === "/" ? { ...item, to: home, also: [home === "/" ? "/overview" : "/"] } : item} onNavigate={onNavigate} />)}
  </nav>;
}

const ADMIN_GROUPS = [
  { name: "Управление", paths: ["/admin/clients", "/admin/finance/view", "/admin/finance/receipts", "/admin/finance/tariffs"] },
  { name: "Продажи", paths: ["/admin/site-audit", "/admin/leads"] },
  { name: "Система", paths: ["/admin/finance", "/admin/team", "/admin/audit", "/admin/ai-keys", "/admin/security"] },
];

function SystemNav({ name, items, here, onNavigate }: { name: string; items: NavItem[]; here: boolean; onNavigate?: () => void }) {
  const [open, setOpen] = useState(here);
  useEffect(() => { if (here) setOpen(true); }, [here]);
  return <details className="v10-nav-fold" aria-label={name} open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary className="v10-caption">{name}</summary>
    <div>{items.map((item) => <NavigationLink key={item.to} item={item} onNavigate={onNavigate} />)}</div>
  </details>;
}

function AdminNav({ onNavigate }: { onNavigate?: () => void }) {
  const me = useMe();
  const items = visibleAdminItems(me);
  const path = useLocation().pathname;
  return <nav className="v10-admin-nav" aria-label="Управление">
    {ADMIN_GROUPS.map(({ name, paths }) => {
      const group = paths.map((path) => items.find((it) => it.to === path)).filter((it): it is NavItem => Boolean(it));
      // Редкое свернуто: сотрудник, который ведет сайты, сюда почти не заходит (Issue #1316).
      if (name === "Система" && group.length > 0) return <SystemNav key={name} name={name} items={group} here={group.some((it) => path.startsWith(it.to) || it.also?.some((p) => path.startsWith(p)))} onNavigate={onNavigate} />;
      return group.length > 0 && <div key={name} role="group" aria-label={name}>
        <div className="v10-caption">{name}</div>
        {group.map((item) => <NavigationLink key={item.to} item={item} onNavigate={onNavigate} />)}
      </div>;
    })}
  </nav>;
}

/** На всех экранах, пока подключение Яндекса или Google требует действия. Плашки отдельные: у каждого свои причины и своя кнопка. */
export function ReconnectBanner() {
  const me = useMe();
  const api = useApi();
  const notice = reconnectNotice(me);
  const googleNotice = googleReconnectNotice(me);
  if (!notice && !googleNotice) return null;
  // Плашка видна на всех экранах: с «Подключений» и шага мастера возвращаем туда же, с остальных на Главную (Issue #695).
  // Сервер просит все предложенные права на чтение, Search Console и GA4 (решение владельца 19.12.2026); выданное раньше право на GA4
  // при настройке `gsc` повторное согласие отнимает: предупреждаем под кнопкой (losesGa4, решение 1531).
  const here = () => window.location.pathname + window.location.search;
  const start = () => beginConnect(api, here()).catch((e) => toast(errorText(e)));
  const startGoogle = () => beginGoogleConnect(api, here(), false, asksAdd(me)).catch((e) => toast(googleErrorText(e)));
  return (
    <>
      {notice && (
        <Banner kind="warn">
          {notice.text}{" "}
          {notice.canReconnect && (
            <button className="btn sm primary" onClick={() => void start()}>
              Подключить заново
            </button>
          )}
          {notice.byLink && <Link className="btn sm primary" to={ACCESS_INVITE_PATH}>Запросить доступ</Link>}
        </Banner>
      )}
      {googleNotice && (
        <Banner kind="warn">
          {googleNotice.text}{" "}
          {googleNotice.canReconnect && (
            <button className="btn sm primary" onClick={() => void startGoogle()}>
              Подключить Google заново
            </button>
          )}
          {googleNotice.byLink && <Link className="btn sm primary" to={ACCESS_INVITE_PATH}>Запросить доступ</Link>}
          {/* GA4 выбран: сервер попросит и GA4, а на нем Google может показать экран о непроверенном приложении (Issue #557) */}
          {googleNotice.canReconnect && asksAdd(me) && (
            <p className="small" data-google-add-note>
              {GOOGLE_ADD_NOTE}{warnsUnverified(me) && ` ${GOOGLE_UNVERIFIED_ADD_NOTE}`}
            </p>
          )}
          {googleNotice.canReconnect && losesGa4(me) && <p className="small" data-google-ga4-lost>{GA4_LOST_NOTE}</p>}
          {googleNotice.canReconnect && !asksAdd(me) && me.site?.ga4_property_id && warnsUnverified(me) && (
            <p className="small" data-google-unverified>
              {mayAdd(me) ? GOOGLE_UNVERIFIED_ADD_NOTE : GOOGLE_UNVERIFIED_NOTE}
            </p>
          )}
        </Banner>
      )}
    </>
  );
}

const ROLE_LABEL: Partial<Record<Me["platform_role"], string>> = { admin: "Админ", super_admin: "Суперадмин" };

/** Кнопка аккаунта внизу меню и всплывающее меню над ней: «Настройки аккаунта», смена аккаунта (AccountSwitcher) и «Выйти». */
function AccountMenu({ onNavigate, onSignOut, tools = false }: { onNavigate?: () => void; onSignOut: () => void; tools?: boolean }) {
  const me = useMe();
  // «Работа по сайту» живет здесь, а не в шапке: шапка у команды та же, что у клиента. Правка страниц только у WordPress (Issue #1206)
  const work = tools ? WORK_NAV.filter((item) => item.to !== "/edit" || me.site?.engine === "wordpress") : [];
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const popId = useId();
  const path = useLocation().pathname;
  const onSettings = path.startsWith("/settings") || path.startsWith("/notifications");
  const name = me.user.display_name;
  const ident = me.user.email ?? me.user.yandex_login;
  const role = ROLE_LABEL[me.platform_role];
  const letter = (name || ident || "?").trim().charAt(0);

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
    if (open) wrap.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);

  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.stopPropagation();
      close(true);
      return;
    }
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
      const items = Array.from(wrap.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
      if (!items.length) return;
      e.preventDefault();
      const i = items.indexOf(document.activeElement as HTMLElement);
      const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : e.key === "ArrowDown" ? (i + 1) % items.length : (i - 1 + items.length) % items.length;
      items[next].focus();
    }
  };
  const onBlur = (e: React.FocusEvent<HTMLDivElement>) => {
    if (open && e.relatedTarget && !wrap.current?.contains(e.relatedTarget as Node)) setOpen(false);
  };

  return (
    <div className="acct-wrap" ref={wrap} onKeyDown={onKeyDown} onBlur={onBlur}>
      {open && (
        <div className="pop" id={popId} role="menu" aria-label="Меню аккаунта">
          <div className="pop-head">
            <b>{name}</b>
            {ident && <span>{ident}</span>}
            <span>{me.user.yandex_linked ? `Яндекс ID привязан${me.user.yandex_login && me.user.email ? `: ${me.user.yandex_login}` : ""}` : "Яндекс ID не привязан"}</span>
          </div>
          <Link to="/settings" role="menuitem" onClick={() => { setOpen(false); onNavigate?.(); }}>
            {ICONS.user}
            Настройки аккаунта
          </Link>
          <Link to="/notifications" role="menuitem" onClick={() => { setOpen(false); onNavigate?.(); }}>
            {ICONS.bell}
            Уведомления
          </Link>
          {isAdmin(me.platform_role) && !me.support && <Link to="/settings#start-page" role="menuitem" onClick={() => { setOpen(false); onNavigate?.(); }}>
            {ICONS.overview}
            Стартовая страница
          </Link>}
          {work.length > 0 && <div role="group" aria-label="Работа по сайту">
            <hr />
            {work.map((item) => <Link key={item.to} to={item.to} role="menuitem" onClick={() => { setOpen(false); onNavigate?.(); }}>{item.icon}{item.label}</Link>)}
          </div>}
          <hr />
          <AccountSwitchItems onClose={() => setOpen(false)} onNavigate={onNavigate} />
          <button type="button" role="menuitem" className="it" onClick={() => { setOpen(false); onSignOut(); }}>
            {ICONS.out}
            Выйти
          </button>
        </div>
      )}
      <button ref={button} type="button" aria-label={[name, ident, role].filter(Boolean).join(" ")} className={`acct${onSettings ? " active" : ""}`} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? popId : undefined} onClick={() => setOpen((v) => !v)}>
        <span className="ava" aria-hidden="true">{letter}</span>
        <span className="t">
          <b>{name}</b>
          {ident && <span>{ident}</span>}
          {role && <span>{role}</span>}
        </span>
      </button>
    </div>
  );
}

function SupportBanner() {
  const me = useMe();
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [, tick] = useState(0);
  // минуты до конца поддержки идут на экране; сам конец ловит SessionProvider и перечитывает /api/me (Issue #623)
  useEffect(() => {
    if (!me.support) return;
    const id = setInterval(() => tick((n) => n + 1), 15000);
    return () => clearInterval(id);
  }, [me.support]);
  if (!me.support) return null;
  const minutes = Math.max(0, Math.ceil((new Date(me.support.expires_at).getTime() - Date.now()) / 60000));
  async function leave() {
    setBusy(true);
    try {
      await api.endSupport();
    } finally {
      window.location.assign("/admin/clients");
    }
  }
  return (
    <Banner kind="admin">
      <b>Вы в кабинете клиента «{me.client.name}», режим поддержки: только просмотр.</b> Осталось минут: {minutes}. Каждый запрос записывается в журнал.{" "}
      <button className="btn sm" onClick={() => void leave()} disabled={busy}>
        {busy ? "Выходим…" : "Выйти из режима"}
      </button>
    </Banner>
  );
}

// Экран кода админа живет в чанке админки: клиент его не скачивает (грузится, только если сервер просит код)
const TotpGate = lazy(() => needed(() => import("../admin/Totp")).then((m) => ({ default: m.TotpGate })));

export default function Layout() {
  const me = useMe();
  const { logout } = useSession();
  const loc = useLocation();
  useTrackMoves();
  useEffect(() => loadRest(), []);
  // Сайт сменили посреди сохранения (Issue #1269): плашка остается, пока человек ее не закроет
  const [unsaved, setUnsaved] = useState<string | null>(null);
  useEffect(() => onLeftUnsaved(setUnsaved), []);
  const unsavedSite = me.projects?.find((p) => p.id === unsaved)?.name;
  const signOut = () => logout().catch(() => toast("Не удалось выйти: нет связи с сервером. Повторите."));
  // Та же граница, что у боковой панели в v10-nav.css.
  const [wide, setWide] = useState(() => window.matchMedia?.("(min-width: 1051px)")?.matches ?? false);
  useEffect(() => {
    const media = window.matchMedia?.("(min-width: 1051px)");
    if (!media) return;
    const sync = () => setWide(media.matches);
    sync();
    media.addEventListener?.("change", sync);
    return () => media.removeEventListener?.("change", sync);
  }, []);
  const [menu, setMenu] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const drawer = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menu) return;
    const onDocumentKeyDown = (e: globalThis.KeyboardEvent) => {
      // После нажатия на пустой фон меню фокус может уйти на body.
      if (e.key !== "Escape" || e.defaultPrevented || (e.target !== document && e.target !== document.body)) return;
      setMenu(false);
      menuButton.current?.focus();
    };
    document.addEventListener("keydown", onDocumentKeyDown);
    return () => document.removeEventListener("keydown", onDocumentKeyDown);
  }, [menu]);
  const dismissMenu = () => {
    setMenu(false);
    menuButton.current?.focus();
  };
  const onDrawerKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      dismissMenu();
      return;
    }
    if (e.key !== "Tab" || !drawer.current) return;
    const items = Array.from(drawer.current.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])',
    )).filter((item) => {
      if (item.closest("[hidden], [inert]")) return false;
      const details = item.closest("details:not([open])");
      return !details || item === details.querySelector("summary");
    });
    if (!items.length) return;
    const index = items.indexOf(document.activeElement as HTMLElement);
    if (e.shiftKey && index <= 0) {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (!e.shiftKey && (index === -1 || index === items.length - 1)) {
      e.preventDefault();
      items[0].focus();
    }
  };
  useEffect(() => {
    window.scrollTo(0, 0);
    setMenu(false);
  }, [loc.pathname, me.client?.id]); // и смена проекта закрывает меню телефона

  const mfaGate = isAdmin(me.platform_role) && me.admin_mfa === "verify";
  const admin = isAdmin(me.platform_role) && !me.support;
  const inAdmin = loc.pathname.startsWith("/admin");
  const adminHome = adminStartPath(me) ?? "/admin/security";
  // логотип ведет на стартовую страницу: выбранную человеком открывает корневой адрес
  const logoHome = chosenStart(me) ? "/" : adminHome;
  // У сотрудника с разделом «Клиенты» его сайты стоят на этом же экране, отдельного пункта для них нет (Issue #1206)
  const oneList = admin && hasSection(me, "clients");
  const sites = oneList ? { to: "/admin/clients", label: "Клиенты" } : { to: "/sites", label: "Мои сайты" };
  const onOverview = loc.pathname === "/" || loc.pathname === "/overview";
  const hasProject = Boolean(me.client?.id);
  const selected = viewedSite(me);
  // Боковое меню только в управлении; в кабинете сайта сотрудник видит тот же экран, что клиент (решение 1666)
  const manage = admin && (inAdmin || loc.pathname === "/sites" || !hasProject);
  useLastPlace(me, !admin || mfaGate ? null : manage ? "manage" : "site");
  const current = me.projects?.find((p) => p.id === me.client?.id);
  // свой пустой проект сотрудника кабинетом не считается: возвращаться некуда
  const cabinet = manage && hasProject && !(current && emptyOwn(me, current));
  const promotion = !hasProject || inAdmin || manage || loc.pathname.startsWith("/help") ? undefined : currentPromotion(me);
  const lead = current?.lead;
  const closeMenu = () => setMenu(false);
  const sideSwitcher = manage && wide && hasProject;
  const siteUrl = readableSite(selected.url) ?? "сайт не указан";
  const help = <Link className="btn sm v10-help" to={helpUrl(loc.pathname, loc.search)} aria-label="Нужна помощь">{ICONS.heart}<span>Нужна помощь</span></Link>;
  // У админа с подключенным приложением кабинет только после кода (решения 82 и 93): сервер без кода отвечает
  // 403 totp_required. Разделов и сайтов здесь нет, но выйти, сменить аккаунт (решение 954) и открыть помощь можно.
  if (mfaGate) return (
    <div className="v10-shell">
      <div className="v10-main">
        <header className="v10-header">
          <div className="v10-brand"><V10Logo to="/" /></div>
          <div className="v10-header-actions">{help}<AccountMenu onSignOut={() => void signOut()} /></div>
        </header>
        <div className="content">
          <Suspense fallback={<LoadingBlock rows={3} />}>{loc.pathname === "/help" ? <Outlet /> : <TotpGate />}</Suspense>
        </div>
      </div>
    </div>
  );
  return (
    <div className={`v10-shell${manage ? " v10-managed" : ""}`}>
      {manage && <aside className="v10-sidebar">
        <V10Logo to={logoHome} />
        {hasProject && <div className="v10-project">
          {!oneList && <Link to="/sites" className={loc.pathname === "/sites" ? "v10-site-link active" : "v10-site-link"}>
            {ICONS.overview}Мои сайты
          </Link>}
          {sideSwitcher && cabinet && <Link to={siteBack(me)} className="v10-site-link" aria-label={`В кабинет ${selected.url ? siteUrl : selected.name}`}>{ICONS.back}В кабинет</Link>}
          {sideSwitcher && <ProjectSwitcher />}
        </div>}
        <AdminNav />
        <div className="v10-side-foot">
          {IS_MOCK && <DemoTag label="Демо-режим" />}
          <AccountMenu onSignOut={() => void signOut()} />
        </div>
      </aside>}
      <div className="v10-main">
        <header className="v10-header">
          <div className="v10-brand">
            {manage && <button ref={menuButton} type="button" className="v10-burger" onClick={() => setMenu(true)} aria-label="Открыть меню" aria-haspopup="dialog">{ICONS.more}</button>}
            {!manage && <V10Logo to={siteOverviewPath(me)} />}
            {manage && <span className="v10-mobile-logo"><V10Logo to={logoHome} /></span>}
          </div>
          {!manage && !inAdmin && hasProject && <ClientNav />}
          <div className="v10-header-actions">
            {/* На широком экране возврат стоит в боковой панели над выбором сайта. */}
            {cabinet && !sideSwitcher && <Link className="btn sm v10-sites-button" to={siteBack(me)}>
              <span>В кабинет<small>{selected.url ? siteUrl : selected.name}</small></span>
            </Link>}
            {IS_MOCK && inAdmin && <DemoTag label="Демо-режим: данные вымышленные" />}
            {help}
            {!manage && <AccountMenu tools={isTeam(me) && hasProject} onSignOut={() => void signOut()} />}
          </div>
        </header>
        <div className="content">
          {!manage && !inAdmin && hasProject && <div className="v10-project-bar">
            {me.support ? <span>Сайт клиента</span> : admin ? <Link className="btn primary v10-to-manage" to={manageBack(me, adminHome)}>В управление</Link> : <Link to={sites.to}>{sites.label}</Link>}<ProjectSwitcher />
            {IS_MOCK && <DemoTag label="Демо-режим: данные вымышленные" />}
          </div>}
            <>
              <SupportBanner />
              {me.view_only && !manage && <Banner kind="info">
                Вы видите то же, что клиент. {lead && `Сайт ведет ${lead}. `}Изменения вносит только тот, кто ведет сайт.
              </Banner>}
              {unsaved && (
                <Banner kind="warn">
                  Кабинет сменился, пока сохранялись изменения {unsavedSite ? `сайта «${unsavedSite}»` : "прежнего"}. Проверьте, все ли там сохранилось.{" "}
                  <button className="btn sm" onClick={() => setUnsaved(null)}>Понятно</button>
                </Banner>
              )}
              {/* Полосы об одном сайте в управлении не к месту: там все сайты сразу, и непонятно, о каком речь. */}
              {hasProject && !manage && !inAdmin && <SiteOffBanner />}
              {!onOverview && (promotion === "setup" || promotion === "awaiting_payment") && (
                <Banner kind="info">
                  {promotion === "setup"
                    ? "Продвижение этого сайта пока не подключено. Для начала работы свяжитесь с менеджером."
                    : "Ждем подтверждения оплаты этого сайта. Если вы уже оплатили, сообщите менеджеру."}{" "}
                  <Link to={helpUrl(loc.pathname, loc.search)}>Как связаться</Link>
                </Banner>
              )}
              {promotion === "finishing" && <Banner kind="info">Срок продвижения завершен. Оставшиеся оплаченные статьи выпустим без доплаты.</Banner>}
              {!onOverview && promotion === "completed" && <Banner kind="info">Продвижение завершено. История работ и аналитика сохранены.</Banner>}
              {!onOverview && promotion === "scheduled" && (
                <Banner kind="info">Начало работ запланировано. До старта новые статьи не готовятся и не публикуются, а история и аналитика остаются доступны.</Banner>
              )}
              {!onOverview && promotion === "paused" && (
                <Banner kind="warn">Продвижение приостановлено. Новые статьи не готовятся и не публикуются, а история и аналитика остаются доступны.</Banner>
              )}
              {hasProject && !manage && !inAdmin && <ReconnectBanner />}
              {!me.view_only && <AuditPendingClaim />}
              {/* экраны другого проекта и вход в поддержку или выход из нее монтируют экраны заново: данные прежнего
                  кабинета не остаются на странице (решение 107, Issue #623) */}
              {/* Ключ проекта перемонтирует экраны при смене проекта: на нем держится и изоляция черновиков анкеты (Issue #694). */}
              {/* Код экрана, который вкладка уже не показывает, запросов в новый сайт не шлет (Issue #1269). */}
              {/* Ошибка одного экрана не уносит меню: можно перейти в другой раздел. */}
              <CrashGuard resetKey={`${me.client?.id}|${Boolean(me.support)}|${loc.pathname}`}>
                <ScreenApi client={me.client?.id} support={Boolean(me.support)}>
                  <Suspense fallback={<LoadingBlock rows={3} />}>
                    <Outlet key={me.support ? `${me.client?.id}:support` : me.client?.id} />
                  </Suspense>
                </ScreenApi>
              </CrashGuard>
            </>
        </div>
      </div>
      {menu && (
        <div className="v10-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) dismissMenu(); }}>
          <div ref={drawer} className="v10-drawer" role="dialog" aria-modal="true" aria-label="Меню кабинета"
            onKeyDown={onDrawerKeyDown}>
            <div className="v10-drawer-head"><V10Logo to={logoHome} /><button className="btn sm" onClick={dismissMenu} autoFocus>Закрыть</button></div>
            {hasProject && <div className="v10-project">
              {!oneList && <Link className="v10-site-link" to="/sites" onClick={closeMenu}>{ICONS.overview}Мои сайты</Link>}
              <ProjectSwitcher onNavigate={closeMenu} />
            </div>}
            {manage && <AdminNav onNavigate={closeMenu} />}
            <Link className="btn sm" to={helpUrl(loc.pathname, loc.search)} onClick={closeMenu}>Нужна помощь</Link>
            <AccountMenu onNavigate={closeMenu} onSignOut={() => { closeMenu(); void signOut(); }} />
          </div>
        </div>
      )}
    </div>
  );
}
