import { useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import type { AdminAttention, AdminClientList, AdminDeletionList } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { MySites } from "../screens/MySites";
import { emptyOwn } from "../screens/siteSearch";
import { Badge, Banner, PageHead, fmtDate } from "../ui/kit";
import { Segmented } from "../ui/Segmented";
import Attention from "./Attention";
import ClientInvites from "./ClientInvites";
import { DeletionRequests } from "./DeletionRequests";
import Stalls, { byClient } from "./Stalls";
import ClientCard from "./clients/ClientCard";
import ClientsList, { LIST_PARAMS } from "./clients/ClientsList";

type Tab = "sites" | "stalls" | "all";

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

/** Вкладка живет в адресе: «Назад» из карточки и ссылка из сообщения открывают тот же список. */
function tabOf(params: URLSearchParams, hash: string): Tab {
  const tab = params.get("tab");
  if (tab === "stalls" || tab === "all" || tab === "sites") return tab;
  // Прежние адреса: поиск или фильтр без вкладки и #all-clients
  return hash === "#all-clients" || LIST_PARAMS.some((k) => params.has(k)) ? "all" : "sites";
}

/**
 * Один экран: сверху только то, что ждет решения человека, ниже один список из трех, а не все подряд (просьба владельца
 * 24.12.2026: те же клиенты повторялись в очереди, «Моих сайтах» и «Всех клиентах»).
 */
function ClientsHome() {
  const session = useSessionOptional()?.state;
  const me = session?.status === "ready" ? session.me : null;
  const { hash } = useLocation();
  const [params, setParams] = useSearchParams();
  const [list, setList] = useState<AdminClientList | null>(null);
  const [deletions, setDeletions] = useState<AdminDeletionList | null>(null);
  // undefined: еще читаем; null: не загрузилось
  const [attention, setAttention] = useState<AdminAttention | null | undefined>(undefined);
  const queue = attention && (attention.queue ?? []);
  const tab = me ? tabOf(params, hash) : "all";
  const mine = me?.projects?.filter((p) => !emptyOwn(me, p)).length;
  const option = (id: Tab, label: string, short: string, n: number | undefined) =>
    ({ id, label: n === undefined ? label : `${label} ${n}`, short: n === undefined ? short : `${short} ${n}` });
  const pick = (id: Tab) => {
    const next = new URLSearchParams(params);
    next.set("tab", id);
    setParams(next, { replace: true });
  };
  const urgent = deletions ? deletions.counts.new : 0;
  // одобренная заявка: удаление выполняет человек, срок 30 дней от подачи; ближайший срок первым
  const due = (deletions?.items ?? []).filter((d) => d.delete_near && d.delete_by).map((d) => d.delete_by!).sort();
  const deletionNote = [
    urgent > 0 && `Новых заявок на удаление данных: ${urgent}.`,
    due.length > 0 && `Подходит срок удаления по одобренным заявкам: ${due.length}, выполнить до ${fmtDate(due[0])}.`,
  ].filter(Boolean).join(" ");
  return (
    <div className="stack-lg">
      <PageHead title="Клиенты" />
      {deletionNote && <Banner kind="warn">{deletionNote} <Link to={{ search: params.toString(), hash: "#deletion" }}>Разобрать</Link></Banner>}
      {me && <>
        <Attention onLoaded={setAttention} />
        <Segmented<Tab> label="Какой список показать" value={tab} onChange={pick} options={[
          option("sites", "Мои сайты", "Мои", mine),
          option("stalls", "Что стоит", "Стоит", queue ? byClient(queue).length : undefined),
          option("all", "Все клиенты", "Все", list?.total),
        ]} />
        {/* Скрытый список остается собранным: набранное и раскрытое в нем не теряется при переключении */}
        <div hidden={tab !== "sites"}><MySites /></div>
        {tab === "stalls" && <Stalls items={queue} />}
      </>}
      <div hidden={tab !== "all"}>
        <section className="card stack-lg" aria-labelledby="all-clients-h">
          <div className="row">
            <h2 id="all-clients-h">Все клиенты Echo AI</h2>
            {list && list.new > 0 && <Badge tone="warn">Новых за неделю: {list.new}</Badge>}
          </div>
          <ClientInvites />
          <ClientsList onLoaded={setList} />
          <p className="small muted">Вход в кабинет клиента открывается только для просмотра на 30 минут и записывается в журнал. Статусы аккаунтов и оплаты: «Финансы» → «Оплаты клиентов».</p>
        </section>
      </div>
      <DeletionRequests onLoaded={setDeletions} />
    </div>
  );
}
