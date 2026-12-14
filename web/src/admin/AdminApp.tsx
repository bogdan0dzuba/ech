import type { ReactNode } from "react";
import { Navigate, NavLink, Outlet, Route, Routes } from "react-router-dom";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { ADMIN_NAV } from "../screens/Layout";
import { Banner, EmptyState, InTabs, PageHead } from "../ui/kit";
import { SectionClosedNotice, SectionsPendingNotice, SuperAdminOnlyNotice } from "./AdminOnly";
import AiKeys from "./AiKeys";
import Audit from "./Audit";
import Clients from "./Clients";
import Leads from "./Leads";
import NotifyBot from "./NotifyBot";
import Payments, { Reconciliation } from "./Payments";
import Team from "./Team";
import { Security, TotpGate } from "./Totp";

// Разделы админки (docs/ADMIN.md, раздел 7). Этот файл и все, что он подключает, живет в отдельном чанке:
// клиентам он не загружается, а доступ к данным всегда проверяет сервер (/api/admin/* с ролью на каждом запросе).
// Финансы: вкладки «Обзор» (заглушка до экрана счетов и выписок), «Оплаты клиентов» и «Сверка оплат» (Issue #93).

interface Plan {
  path: string;
  /** Ключ раздела в каталоге сервера. */
  section: string;
  title: string;
  sub: string;
  planned: string[];
  needs: string;
}

export const ADMIN_SCREENS: Plan[] = [
  {
    path: "finance",
    section: "finance",
    title: "Обзор финансов",
    sub: "Остатки по счетам, ДДС текущего месяца, очередь «Разметить», дата последней выписки.",
    planned: ["ДДС за месяц, квартал, год", "Приходы по клиентам", "Операции и разметка", "Загрузка выписок: предпросмотр, дубли, сверка остатка", "Счета, категории, правила контрагентов"],
    needs: "серверная часть финансов (схема, импорт выписок)",
  },
];

function Stub({ plan }: { plan: Plan }) {
  return (
    <div className="stack-lg">
      <PageHead title={plan.title} sub={plan.sub} />
      <Banner kind="admin">Раздел администратора. Данных пока нет: экран появится вместе с серверной частью.</Banner>
      <EmptyState title="Нет данных">
        <span>
          Здесь будет: {plan.planned.join("; ")}. Ждет: {plan.needs}.
        </span>
      </EmptyState>
    </div>
  );
}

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

function AiKeysRoute() {
  const me = useMe();
  return <AiKeys canEdit={me.platform_role === "super_admin"} />;
}

/** Telegram-бот входит в раздел «Ключи ИИ» (решение 52): видит открывший раздел, токен меняет только суперадмин. */
function NotifyBotRoute() {
  const me = useMe();
  return <NotifyBot canEdit={me.platform_role === "super_admin"} />;
}

/** Вкладки одного пункта меню «Ключи и боты». Адреса у вкладок свои, старые ссылки работают. */
const KEYS_TABS = [
  { to: "/admin/ai-keys", label: "Ключи ИИ" },
  { to: "/admin/telegram-bot", label: "Telegram-бот" },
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

const FINANCE_TABS = [
  { to: "/admin/finance", label: "Обзор", end: true },
  { to: "/admin/finance/payments", label: "Оплаты клиентов", end: false },
  { to: "/admin/finance/reconciliation", label: "Сверка оплат", end: false },
];

/** «Финансы» с вкладками; раздел «finance» проверяет Gate, данные решает сервер на каждом запросе. */
function Finance() {
  return (
    <div className="stack-lg">
      <PageHead title="Финансы" />
      <nav className="tabs" aria-label="Финансы">
        {FINANCE_TABS.map((t) => (
          <NavLink key={t.to} to={t.to} end={t.end}>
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

/** Первый доступный раздел в порядке меню. Админ без разделов: «Раздел закрыт». */
function AdminIndex() {
  const me = useMe();
  // «Защита входа» есть у каждого админа, но стартовым разделом не становится: без разделов показываем «Раздел закрыт»
  const first = ADMIN_NAV.find((it) => it.section && (!it.superOnly || me.platform_role === "super_admin") && hasSection(me, it.section));
  if (first) return <Navigate to={first.to} replace />;
  return me.admin_sections.length ? <SectionsPendingNotice /> : <SectionClosedNotice />;
}

export default function AdminApp() {
  const me = useMe();
  // Второй фактор (Issue #64): пока сервер не открыл админку этой сессии, вместо разделов подключение или код.
  if (me.admin_mfa === "setup" || me.admin_mfa === "verify") return <TotpGate mode={me.admin_mfa} />;
  return (
    <Routes>
      <Route index element={<AdminIndex />} />
      <Route path="security" element={<Security />} />
      <Route
        element={
          <Gate section="ai_keys">
            <KeysAndBots />
          </Gate>
        }
      >
        <Route path="ai-keys" element={<AiKeysRoute />} />
        <Route path="telegram-bot" element={<NotifyBotRoute />} />
      </Route>
      <Route
        path="audit/*"
        element={
          <Gate section="audit">
            <Audit />
          </Gate>
        }
      />
      <Route
        path="leads/*"
        element={
          <Gate section="leads">
            <Leads />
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
      <Route path="team" element={<TeamRoute />} />
      <Route path="users/*" element={<Navigate to="/admin/team" replace />} />
      <Route
        path="finance"
        element={
          <Gate section="finance">
            <Finance />
          </Gate>
        }
      >
        <Route index element={<Stub plan={ADMIN_SCREENS[0]} />} />
        <Route path="payments/*" element={<Payments />} />
        <Route path="reconciliation" element={<Reconciliation />} />
        <Route path="*" element={<Navigate to="/admin/finance" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/admin" replace />} />
    </Routes>
  );
}
