// Что открывается сотруднику при входе: выбор человека, иначе первый открытый ему раздел (Issue #1671).
import type { Me, Project } from "./api/types";
import { readableSite } from "./domain";
import { hasSection } from "./roles";

export interface StartPage {
  /** Хранится на сервере (app_user.start_page): ключ у страницы не меняем. */
  key: string;
  label: string;
  to: string;
  /** Обзор нашего сайта: перед открытием кабинет переключается на него. */
  site?: string;
}

interface Item extends StartPage {
  section: string;
  /** Раздел, внутри которого эта страница уже есть: так же устроено меню. */
  unless?: string;
  superOnly?: boolean;
}

/** Порядок первых шести задает страницу по правам, когда человек не выбирал. */
const ITEMS: Item[] = [
  { key: "clients", label: "Клиенты", to: "/admin/clients", section: "clients" },
  { key: "finance", label: "Финансы", to: "/admin/finance/view", section: "finance" },
  { key: "profit", label: "Прибыль по клиентам", to: "/admin/finance/view", section: "finance_view", unless: "finance" },
  { key: "receipts", label: "Поступления", to: "/admin/finance/receipts", section: "receipts", unless: "finance" },
  { key: "leads", label: "Заявки аудита", to: "/admin/leads", section: "leads" },
  { key: "tariffs", label: "Тарифы", to: "/admin/finance/tariffs", section: "tariffs", unless: "finance" },
  { key: "bank", label: "Движение по счету", to: "/admin/finance/view/account", section: "finance_view", unless: "finance" },
  { key: "audit_sales", label: "Аудит для продаж", to: "/admin/site-audit", section: "clients" },
  { key: "team", label: "Команда", to: "/admin/team", section: "team", superOnly: true },
  { key: "tests", label: "Тестовые сайты", to: "/admin/clients?tab=tests", section: "clients", superOnly: true },
  { key: "keys", label: "Ключи и боты", to: "/admin/ai-keys", section: "ai_keys" },
  { key: "log", label: "Журнал", to: "/admin/audit", section: "audit" },
];
const BY_RIGHTS = 6;

const open = (me: Me, i: Item) => hasSection(me, i.section) && !(i.unless && hasSection(me, i.unless)) && (!i.superOnly || me.platform_role === "super_admin");

/** Начало управления: «Клиенты», где стоит и своя работа (Issue #1206), без этого раздела первый открытый из списка. null: таких разделов нет. */
export function adminStartPath(me: Me): string | null {
  return ITEMS.slice(0, BY_RIGHTS).find((i) => open(me, i))?.to ?? null;
}

/** По правам: без раздела «Клиенты» тот, кто ведет несколько сайтов, начинает со своего списка (Issue #1316). null: сайт. */
export function staffStartPath(me: Me): string | null {
  const own = me.projects?.filter((p) => p.role === "owner").length ?? 0;
  if (me.platform_role === "admin" && own > 1 && !hasSection(me, "clients")) return "/sites";
  return adminStartPath(me);
}

const ourSite = (me: Me): Project | undefined => me.projects?.find((p) => p.team_shared && p.site_url && !p.test && !p.archived);

/** Страницы на выбор: только то, что человеку открыто. */
export function startPages(me: Me): StartPage[] {
  if (me.platform_role === "client" || me.support) return [];
  const site = ourSite(me);
  return [
    ...(site ? [{ key: "site", label: `Обзор ${readableSite(site.site_url)}`, to: "/overview", site: site.id }] : []),
    ...(hasSection(me, "clients") ? [] : [{ key: "sites", label: "Мои сайты", to: "/sites" }]),
    ...ITEMS.filter((i) => open(me, i)).map(({ key, label, to }) => ({ key, label, to })),
  ];
}

/** Выбирать есть из чего: по этому же правилу видны строка в «Настройках» и пункт меню аккаунта. */
export const choosesStart = (me: Me): boolean => me.admin_mfa !== "verify" && startPages(me).length > 1;

/** Выбранная страница, если она человеку еще открыта: раздел могли закрыть, а сайт убрать. */
export const chosenStart = (me: Me): StartPage | undefined => startPages(me).find((p) => p.key === me.start_page);
