import { useMe } from "../auth/session";
import { canEditTariffs, hasSection, readOnly } from "../roles";
import { PageHead } from "../ui/kit";
import { LinkCard, type LinkItem } from "./LinkCard";
import { RECEIPTS_PATH } from "./Receipts";

/** «Настройки» управления (Issue #1671): все, что нужно редко. Показываем только открытое человеку, права решает сервер. */
export default function ManageSettings() {
  const me = useMe();
  const boss = me.platform_role === "super_admin";
  const finance = hasSection(me, "finance");
  const only = (...items: (LinkItem | false)[]) => items.filter((x): x is LinkItem => Boolean(x));
  return (
    <div className="stack-lg">
      <PageHead title="Настройки" />
      <LinkCard title="Аккаунт" items={only(
        { to: "/account", label: "Мой аккаунт", note: "Имя, способы входа, устройства, стартовая страница" },
        { to: "/admin/security", label: "Защита входа", note: "Приложение с кодами и коды восстановления" },
        Boolean(me.client?.id) && !readOnly(me) && { to: "/notifications", label: "Уведомления", note: "Отчеты и сообщения об ошибках" },
      )} />
      {/* у кого есть «Финансы», это стоит там */}
      <LinkCard title="Клиенты" items={only(
        !finance && canEditTariffs(me) && { to: "/admin/finance/tariffs", label: "Тарифы", note: "Список тарифов, цены и условия" },
        !finance && hasSection(me, "receipts") && hasSection(me, "clients") && { to: RECEIPTS_PATH, label: "Поступления без клиента", note: "Чей это платеж и какой период оплачен" },
      )} />
      <LinkCard title="Система" items={only(
        boss && { to: "/admin/engine", label: "Состояние движка", note: "Подключения, сбор данных, публикации, что ждет человека" },
        hasSection(me, "ai_keys") && { to: "/admin/ai-keys", label: "Ключи и боты", note: "Нейросети, Telegram, ВКонтакте" },
        boss && { to: "/admin/ai-probe", label: "Замер нейросетей", note: "Что спрашивать, сколько это стоит, включить и остановить" },
        hasSection(me, "audit") && { to: "/admin/audit", label: "Журнал действий", note: "Кто и что менял, входы" },
        boss && { to: "/admin/telegram-bot#bank", label: "Банк", note: "Какой счет смотреть и куда писать о поступлениях" },
        boss && { to: "/admin/team#registration", label: "Регистрация", note: "Кто может завести аккаунт сам, разрешенные логины" },
      )} />
    </div>
  );
}
