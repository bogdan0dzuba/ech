import { Navigate, Route, Routes } from "react-router-dom";
import { useMe } from "../auth/session";
import { AdminBadge, Banner, EmptyState, PageHead } from "../ui/kit";
import { SuperAdminOnlyNotice } from "./AdminOnly";
import AiKeys from "./AiKeys";
import Team from "./Team";

// Разделы админки (docs/ADMIN.md, раздел 7). Этот файл и все, что он подключает, живет в отдельном чанке:
// клиентам он не загружается, а доступ к данным всегда проверяет сервер (/api/admin/* с ролью на каждом запросе).
// Экраны с данными добавляются вместе с серверными задачами #66 (пользователи), #67-#69 (финансы).

interface Plan {
  path: string;
  title: string;
  sub: string;
  planned: string[];
  needs: string;
}

export const ADMIN_SCREENS: Plan[] = [
  {
    path: "finance",
    title: "Финансы",
    sub: "Остатки по счетам, ДДС текущего месяца, очередь «Разметить», дата последней выписки.",
    planned: ["ДДС за месяц, квартал, год", "Приходы по клиентам", "Операции и разметка", "Загрузка выписок: предпросмотр, дубли, сверка остатка", "Счета, категории, правила контрагентов"],
    needs: "серверная часть финансов (схема finance, задачи #67 и #68)",
  },
  {
    path: "audit",
    title: "Журнал действий",
    sub: "Кто, что, было и стало, когда. Без паролей и содержимого выписок.",
    planned: ["Входы админов", "Смена ролей", "Загрузки и правки финансов"],
    needs: "серверная часть журнала (audit_log, задача #65)",
  },
];

function Stub({ plan }: { plan: Plan }) {
  return (
    <div className="admin-page stack-lg">
      <PageHead title={plan.title} sub={plan.sub}>
        <AdminBadge />
      </PageHead>
      <Banner kind="admin">Раздел администратора. Данных пока нет: экран появится вместе с серверной частью.</Banner>
      <EmptyState title="Нет данных">
        <span>
          Здесь будет: {plan.planned.join("; ")}. Ждет: {plan.needs}.
        </span>
      </EmptyState>
    </div>
  );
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

export default function AdminApp() {
  return (
    <Routes>
      <Route index element={<Navigate to="finance" replace />} />
      <Route path="ai-keys" element={<AiKeysRoute />} />
      <Route path="team" element={<TeamRoute />} />
      <Route path="users/*" element={<Navigate to="/admin/team" replace />} />
      {ADMIN_SCREENS.map((p) => (
        <Route key={p.path} path={`${p.path}/*`} element={<Stub plan={p} />} />
      ))}
      <Route path="*" element={<Navigate to="/admin/finance" replace />} />
    </Routes>
  );
}
