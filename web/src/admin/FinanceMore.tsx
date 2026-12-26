import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { Badge, PageHead, useAsync } from "../ui/kit";

export const FINANCE_MORE_PATH = "/admin/finance/more";

/** Редкие экраны «Финансов». Адреса прежние: старые ссылки открываются. */
export const FINANCE_MORE = [
  { to: "/admin/finance/accounts", label: "Счета и остатки", note: "Сколько денег на счетах и когда банк обновил данные", group: "Отчеты" },
  { to: "/admin/finance/dds", label: "Движение денег", note: "Приходы и расходы по статьям за месяц, квартал или год", group: "Отчеты" },
  { to: "/admin/finance/clients", label: "Приходы по клиентам", note: "Кто сколько перевел по месяцам", group: "Отчеты" },
  { to: "/admin/finance/business", label: "Сводка бизнеса", note: "Выручка, начисления и долг", group: "Отчеты" },
  { to: "/admin/finance/view", label: "Вид для совладельца", note: "Прибыль по клиентам и движение по счету, только просмотр", group: "Отчеты" },
  { to: "/admin/finance/receipts", label: "Поступления без клиента", note: "Чей это платеж и какой период оплачен", group: "Учет" },
  { to: "/admin/finance/reconciliation", label: "Сверка оплат", note: "Отмеченные оплаты и приходы в банке", group: "Учет" },
  { to: "/admin/finance/organizations", label: "Организации", note: "Какие сайты принадлежат одному плательщику", group: "Учет" },
  { to: "/admin/finance/import", label: "Загрузка выписок", note: "Файл из банка, который не подключен", group: "Учет" },
  { to: "/admin/finance/settings", label: "Счета и статьи", note: "Список счетов и статей для разметки", group: "Учет" },
  { to: "/admin/finance/lead-credit", label: "Первые оплаты", note: "Из какой заявки пришел клиент", group: "Учет", sales: true },
];

export default function FinanceMore() {
  const me = useMe();
  const api = useApi();
  const sales = hasSection(me, "leads") && hasSection(me, "clients");
  // Сверка убрана с глаз, поэтому расхождение в ней видно здесь числом. Не загрузилось: строка без числа.
  const rec = useAsync(() => api.getReconciliation(), [api]);
  const trouble = rec.status === "ready" ? rec.data.mismatch.total + rec.data.no_period.total : 0;
  return (
    <div className="stack-lg">
      <PageHead title="Еще" />
      {["Отчеты", "Учет"].map((group) => (
        <section className="card" key={group}>
          <div className="panel-title"><h2>{group}</h2></div>
          <ul className="list fin-more-list">
            {FINANCE_MORE.filter((it) => it.group === group && (!it.sales || sales)).map((it) => (
              <li key={it.to} className="fin-more">
                <span className="fin-more-text"><Link to={it.to}>{it.label}</Link><span className="small muted">{it.note}</span></span>
                {it.label === "Сверка оплат" && trouble > 0 && <Badge tone="warn">Проверить: {trouble}</Badge>}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
