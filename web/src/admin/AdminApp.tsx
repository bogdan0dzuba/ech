import type { ReactNode } from "react";
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useMe } from "../auth/session";
import { adminStartPath, staffStartPath } from "../startPage";
import { canEditTariffs, hasSection } from "../roles";
import { visibleAdminItems } from "../screens/Layout";
import { InTabs, PageHead } from "../ui/kit";
import { SectionClosedNotice, SectionsPendingNotice, SuperAdminOnlyNotice } from "./AdminOnly";
import AiKeys from "./AiKeys";
import DraftRewrite from "./DraftRewrite";
import AiProbe from "./AiProbe";
import Audit from "./Audit";
import Organizations from "./Organizations";
import Profitability from "./Profitability";
import LeadCredit from "./LeadCredit";
import ManageSettings from "./ManageSettings";
import BusinessOverview from "./BusinessOverview";
import EngineStatus from "./EngineStatus";
import Clients from "./Clients";
import { Dds, FinanceOverview, FinanceSettings, Imports, Income, Transactions } from "./Ledger";
import Sales from "./Sales";
import SalesAudit from "./SalesAudit";
import ThreadsApp from "./ThreadsApp";
import VkKey from "./VkKey";
import NotifyBot from "./NotifyBot";
import FinanceClients from "./FinanceClients";
import { FINANCE_VIEW_PATH, FinanceViewAccount, FinanceViewProfit, MonthSelect, useMonthSearch } from "./FinanceView";
import FinanceMore, { FINANCE_MORE, FINANCE_MORE_PATH } from "./FinanceMore";
import Payments, { Reconciliation } from "./Payments";
import Receipts, { RECEIPTS_PATH } from "./Receipts";
import { Tariffs } from "./ServicePackage";
import Team from "./Team";
import { Security, TotpGate } from "./Totp";

// Разделы админки (docs/ADMIN.md, раздел 7). Этот файл и все, что он подключает, живет в отдельном чанке:
// клиентам он не загружается, а доступ к данным всегда проверяет сервер (/api/admin/* с ролью на каждом запросе).
// Финансы: вкладки «Прибыль по клиентам», «Движение по счету», «Оплаты», «Тарифы»; остальное (операции, расходы, счета, ДДС, сверка)
// открываются со вкладки «Еще».

/** Раздел открыт: суперадмину всегда, админу только если суперадмин его открыл. Закрытый раздел не грузит данные: экран даже не монтируется. */
function Gate({ section, children }: { section: string; children: ReactNode }) {
  const me = useMe();
  return hasSection(me, section) ? <>{children}</> : <SectionClosedNotice />;
}

/** «Команда»: только super_admin. Сервер все равно отвечает admin 403 super_admin_only на каждом запросе. */
function TeamRoute() {
  const me = useMe();
  return me.platform_role === "super_admin" ? <Team /> : <SuperAdminOnlyNotice />;
}

/** Деньги: только суперадмин, как и на сервере. */
function AiProbeRoute() {
  return useMe().platform_role === "super_admin" ? <AiProbe /> : <SuperAdminOnlyNotice />;
}

function LeadsRoute() {
  return <Sales siteAudit={hasSection(useMe(), "clients")} />;
}

function AiKeysRoute() {
  const me = useMe();
  const isSuper = me.platform_role === "super_admin";
  return (
    <>
      <AiKeys canEdit={isSuper} />
      {isSuper && <DraftRewrite />}
    </>
  );
}

/** «Состояние движка»: сводка по всей платформе только суперадмину. */
function EngineRoute() {
  return useMe().platform_role === "super_admin" ? <EngineStatus /> : <SuperAdminOnlyNotice />;
}

/** Telegram-бот входит в раздел «Ключи ИИ» (решение 52): видит открывший раздел, токен меняет только суперадмин. */
function NotifyBotRoute() {
  const me = useMe();
  return <NotifyBot canEdit={me.platform_role === "super_admin"} />;
}

function ThreadsAppRoute() {
  return <ThreadsApp canEdit={useMe().platform_role === "super_admin"} />;
}

function VkKeyRoute() {
  return <VkKey canEdit={useMe().platform_role === "super_admin"} />;
}

/** Экран, который открывают из другого раздела: сверху ссылка назад. */
function Under({ to, label, show = true }: { to: string; label: string; show?: boolean }) {
  return show ? <div className="stack-lg"><Link className="page-crumb" to={to}>← {label}</Link><Outlet /></div> : <Outlet />;
}

function SalesAuditRoute() {
  return <Under to="/admin/leads" label="Продажи" show={hasSection(useMe(), "leads")} />;
}

/** Вкладки экрана «Ключи и боты». Адреса у вкладок свои, старые ссылки работают. */
const KEYS_TABS = [
  { to: "/admin/ai-keys", label: "Ключи ИИ" },
  { to: "/admin/telegram-bot", label: "Telegram-бот" },
  { to: "/admin/vk-key", label: "ВКонтакте" },
  { to: "/admin/threads-app", label: "Threads" },
];

/** Общая рамка вкладок: при переключении вкладки заголовок и вкладки не пересоздаются, меняется только содержимое. */
function KeysAndBots() {
  return (
    <div className="stack-lg">
      <PageHead title="Ключи и боты" />
      <nav className="tabs" aria-label="Ключи и боты">
        {KEYS_TABS.map((t) => (
          <NavLink key={t.to} to={t.to}>
            {t.label}
          </NavLink>
        ))}
      </nav>
      <InTabs.Provider value={true}>
        <Outlet />
      </InTabs.Provider>
    </div>
  );
}

const VIEW_TABS = [
  { to: FINANCE_VIEW_PATH, label: "Прибыль по клиентам" },
  { to: `${FINANCE_VIEW_PATH}/account`, label: "Движение по счету" },
];
/** Остальные экраны собраны на вкладке «Еще» (FinanceMore.tsx), адреса у них прежние. */
const FINANCE_TABS = [
  { to: "/admin/finance", label: "Оплаты", inside: ["/admin/finance/payments", RECEIPTS_PATH] },
  { to: "/admin/finance/tariffs", label: "Тарифы" },
  { to: FINANCE_MORE_PATH, label: "Еще", inside: FINANCE_MORE.map((it) => it.to) },
];

/** «Финансы» с вкладками. Без раздела «finance» открыты только просмотр прибыли и счета, поступления и список тарифов, у кого есть на них право. Данные решает сервер на каждом запросе. */
function Finance() {
  const me = useMe();
  const path = useLocation().pathname.replace(/\/$/, "");
  const month = useMonthSearch();
  const full = hasSection(me, "finance");
  const view = VIEW_TABS.some((t) => t.to === path);
  if (!full && !(view && hasSection(me, "finance_view"))) {
    const title = canEditTariffs(me) && path === "/admin/finance/tariffs" ? "Тарифы" : hasSection(me, "receipts") && path === RECEIPTS_PATH ? "Поступления без клиента" : null;
    return title ? (
      <div className="stack-lg">
        {path !== RECEIPTS_PATH ? <Link className="page-crumb" to="/admin/settings">← Настройки</Link>
          : hasSection(me, "clients") && <Link className="page-crumb" to="/admin/clients">← Клиенты</Link>}
        <PageHead title={title} />
        <InTabs.Provider value={true}><Outlet /></InTabs.Provider>
      </div>
    ) : <SectionClosedNotice />;
  }
  const extra = FINANCE_MORE.find((it) => path.startsWith(it.to));
  const tab = (to: string, inside: string[] = []) => (path === to || inside.some((x) => path === x || path.startsWith(`${x}/`)) ? { className: "active", "aria-current": "page" as const } : {});
  return (
    <div className="stack-lg">
      <PageHead title="Финансы">{view && <MonthSelect />}</PageHead>
      <nav className="tabs fin-tabs" aria-label="Финансы">
        {VIEW_TABS.map((t) => <Link key={t.to} to={{ pathname: t.to, search: view ? month : "" }} {...tab(t.to)}>{t.label}</Link>)}
        {full && FINANCE_TABS.map((t) => <Link key={t.to} to={t.to} {...tab(t.to, t.inside)}>{t.label}</Link>)}
      </nav>
      {extra && <div className="fin-crumb"><Link to={FINANCE_MORE_PATH}>← Еще</Link><h2 aria-hidden="true">{extra.label}</h2></div>}
      {path === RECEIPTS_PATH && <div className="fin-crumb"><Link to="/admin/finance">← Оплаты</Link><h2 aria-hidden="true">Поступления</h2></div>}
      <InTabs.Provider value={true}>
        <Outlet />
      </InTabs.Provider>
    </div>
  );
}

/** Первый доступный раздел в порядке меню. Админ без разделов: «Раздел закрыт». */
function AdminIndex() {
  const me = useMe();
  // «Защита входа» есть у каждого админа, но стартовым разделом не становится: без разделов показываем «Раздел закрыт»
  const start = adminStartPath(me);
  if (start) return <Navigate to={start} replace />;
  const first = visibleAdminItems(me).find((it) => it.section);
  if (first) return <Navigate to={first.to} replace />;
  return me.admin_sections.length ? <SectionsPendingNotice /> : <SectionClosedNotice />;
}

/** Прежний «Обзор бизнеса»: клиенты и решения на экране «Клиенты», выручка и заявки во вкладке «Финансы» (Issue #1206). */
function OldOverview() {
  return <Navigate to={staffStartPath(useMe()) ?? "/admin"} replace />;
}

export default function AdminApp() {
  const me = useMe();
  // Второй фактор (Issue #64, решение 93): добровольный. Кто подключил приложение, в новой сессии сначала вводит код;
  // без приложения админка открыта сразу, подключить его можно в «Защите входа».
  if (me.admin_mfa === "verify") return <TotpGate />;
  return (
    <Routes>
      <Route index element={<AdminIndex />} />
      <Route path="overview" element={<OldOverview />} />
      <Route path="settings" element={<ManageSettings />} />
      <Route element={<Under to="/admin/settings" label="Настройки" />}>
        <Route path="security" element={<Security />} />
        <Route path="ai-probe" element={<AiProbeRoute />} />
        <Route path="engine" element={<EngineRoute />} />
        <Route
          element={
            <Gate section="ai_keys">
              <KeysAndBots />
            </Gate>
          }
        >
          <Route path="ai-keys" element={<AiKeysRoute />} />
          <Route path="telegram-bot" element={<NotifyBotRoute />} />
          <Route path="vk-key" element={<VkKeyRoute />} />
          <Route path="threads-app" element={<ThreadsAppRoute />} />
        </Route>
        <Route
          path="audit/*"
          element={
            <Gate section="audit">
              <Audit />
            </Gate>
          }
        />
      </Route>
      <Route element={<SalesAuditRoute />}>
        <Route path="site-audit" element={<Gate section="clients"><SalesAudit leads={hasSection(me, "leads")} /></Gate>} />
      </Route>
      <Route
        path="leads/*"
        element={
          <Gate section="leads">
            <LeadsRoute />
          </Gate>
        }
      />
      <Route
        path="clients/*"
        element={
          <Gate section="clients">
            <Clients />
          </Gate>
        }
      />
      <Route
        path="attention"
        element={
          <Gate section="clients">
            <Navigate to={{ pathname: "/admin/clients", hash: "#decisions" }} replace />
          </Gate>
        }
      />
      <Route path="article-rules" element={<Navigate to="/admin/clients" replace />} />
      <Route path="team" element={<TeamRoute />} />
      <Route path="users/*" element={<Navigate to="/admin/team" replace />} />
      <Route
        path="finance"
        element={<Finance />}
      >
        <Route index element={<FinanceClients />} />
        <Route path="more" element={<FinanceMore />} />
        <Route path="accounts" element={<FinanceOverview />} />
        <Route path="business" element={<BusinessOverview />} />
        <Route path="dds" element={<Dds />} />
        <Route path="clients" element={<Income />} />
        <Route path="transactions" element={<Transactions />} />
        <Route path="import" element={<Imports />} />
        <Route path="settings" element={<FinanceSettings />} />
        <Route path="organizations" element={<Organizations />} />
        <Route path="profitability" element={<Profitability />} />
        <Route path="lead-credit" element={<Gate section="leads"><Gate section="clients"><LeadCredit /></Gate></Gate>} />
        <Route path="payments/*" element={<Payments />} />
        <Route path="reconciliation" element={<Reconciliation />} />
        <Route path="view" element={<FinanceViewProfit />} />
        <Route path="view/account" element={<FinanceViewAccount />} />
        <Route path="receipts" element={<Receipts />} />
        <Route path="tariffs" element={<Tariffs />} />
        <Route path="*" element={<Navigate to="/admin/finance" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/admin" replace />} />
    </Routes>
  );
}
