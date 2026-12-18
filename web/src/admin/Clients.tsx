import { useParams } from "react-router-dom";
import { Banner, PageHead } from "../ui/kit";
import ClientInvites from "./ClientInvites";
import { DeletionRequests } from "./DeletionRequests";
import ClientCard from "./clients/ClientCard";
import ClientsList from "./clients/ClientsList";

/**
 * Раздел «Клиенты» (админка). Список: поиск, фильтры, сортировка, основные колонки (Issue #192, 18.12.2026).
 * Карточка клиента по адресу /admin/clients/<id>: кто, как связаться, что подключено, где проблема, что делать дальше,
 * действия (вход как поддержка, пауза, срез, тариф, бриф, стратегия). Статусы аккаунтов и оплаты: «Финансы».
 */
export default function Clients() {
  const rest = useParams()["*"] ?? "";
  const id = rest.split("/")[0];
  if (id) return <ClientCard key={id} id={id} />;
  return (
    <div className="stack-lg">
      <PageHead title="Клиенты" sub="Кто подключен к Echo AI, как с ним связаться и что осталось подключить. Нажмите на клиента, чтобы открыть карточку." />
      <Banner kind="admin">Только просмотр: вход в кабинет клиента открывается на 30 минут и записывается в журнал. Статусы аккаунтов и оплаты: «Финансы» → «Оплаты клиентов».</Banner>
      <ClientInvites />
      <DeletionRequests />
      <ClientsList />
    </div>
  );
}
