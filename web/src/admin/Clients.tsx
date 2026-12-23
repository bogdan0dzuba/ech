import { useEffect, useState } from "react";
import { useLocation, useParams } from "react-router-dom";
import type { AdminClientList } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { MySites } from "../screens/MySites";
import { Badge, PageHead } from "../ui/kit";
import Attention from "./Attention";
import ClientInvites from "./ClientInvites";
import { DeletionRequests } from "./DeletionRequests";
import { useHashFold } from "./hashFold";
import ClientCard from "./clients/ClientCard";
import ClientsList from "./clients/ClientsList";

// Был ли открыт список на этой записи истории: «Назад» из карточки возвращает его таким же
const listOpen = new Map<string, boolean>();

const LIST_PARAMS = ["q", "stage", "problem", "no_email", "dup", "sort", "page"];

/**
 * Раздел «Клиенты» (админка). Список: поиск, фильтры, сортировка, основные колонки (Issue #192, 18.12.2026).
 * Карточка клиента по адресу /admin/clients/<id>: кто, как связаться, что подключено, где проблема, что делать дальше,
 * действия (вход как поддержка, пауза, срез, тариф, бриф, стратегия). Статусы аккаунтов и оплаты: «Финансы».
 */
export default function Clients() {
  const rest = useParams()["*"] ?? "";
  const id = rest.split("/")[0];
  if (id) return <ClientCard key={id} id={id} />;
  return <ClientsHome />;
}

/**
 * Один экран вместо «Обзора бизнеса», «Клиентов», «Ждет решения» и «Моих сайтов» (Issue #1206, выбор 23.12.2026): сверху то,
 * что ждет решения, ниже сайты с одним следующим шагом у каждого, первыми те, где нужно действие, ниже все клиенты Echo AI.
 */
function ClientsHome() {
  const me = useSessionOptional()?.state;
  const { search, key } = useLocation();
  const [list, setList] = useState<AdminClientList | null>(null);
  // «← Все клиенты» из карточки ведет на #all-clients
  const { ref, open, setOpen, onToggle } = useHashFold("all-clients", true, listOpen.get(key));
  // Адрес с поиском или фильтром это ссылка на список всех клиентов: он открыт сразу
  const asked = LIST_PARAMS.some((k) => new URLSearchParams(search).has(k));
  useEffect(() => {
    if (asked) setOpen(true);
  }, [asked, setOpen]);
  useEffect(() => {
    listOpen.set(key, open);
  }, [key, open]);
  return (
    <div className="stack-lg">
      <PageHead title="Клиенты" />
      <DeletionRequests />
      {me?.status === "ready" && <>
        <Attention />
        <MySites />
      </>}
      <details className="card cl-fold" id="all-clients" ref={ref} open={open} onToggle={onToggle}>
        <summary>
          <h2>Все клиенты Echo AI</h2>
          {list && <Badge>{list.total}</Badge>}
          {list && list.new > 0 && <Badge tone="warn">Новых за неделю: {list.new}</Badge>}
        </summary>
        <div className="stack-lg">
          <ClientInvites />
          <ClientsList onLoaded={setList} />
          <p className="small muted">Вход в кабинет клиента открывается только для просмотра на 30 минут и записывается в журнал. Статусы аккаунтов и оплаты: «Финансы» → «Оплаты клиентов».</p>
        </div>
      </details>
    </div>
  );
}
