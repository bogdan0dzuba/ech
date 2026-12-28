import { useCallback, useEffect, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { AdminAttention, AdminDeletionList, ProjectList } from "../api/types";
import { useMe } from "../auth/session";
import { projectErrorText } from "../errors";
import { TeamSettings } from "../screens/TeamSettings";
import { useSiteRows } from "../screens/useSiteRows";
import { Banner, PageHead } from "../ui/kit";
import Attention from "./Attention";
import ClientInvites from "./ClientInvites";
import { DeletionRequests } from "./DeletionRequests";
import AddClient from "./clients/AddClient";
import ClientCard from "./clients/ClientCard";
import ClientsList from "./clients/ClientsList";
import { Waiting } from "./clients/Waiting";

/**
 * Раздел «Клиенты» (админка): сверху строка «Ждет решения», ниже один список с отборами; сами решения и заявки на удаление под ним, только когда они есть.
 * Карточка клиента по адресу /admin/clients/<id>: кто, как связаться, что подключено, где проблема, что делать дальше,
 * действия (вход как поддержка, пауза, срез, тариф, бриф, стратегия). Статусы аккаунтов и оплаты: «Финансы».
 */
export default function Clients() {
  const rest = useParams()["*"] ?? "";
  const id = rest.split("/")[0];
  if (id) return <ClientCard key={id} id={id} />;
  return <ClientsHome />;
}

function ClientsHome() {
  const me = useMe();
  const api = useApi();
  const [params, setParams] = useSearchParams();
  const rows = useSiteRows();
  const [deletions, setDeletions] = useState<AdminDeletionList | null>();
  const [attention, setAttention] = useState<AdminAttention | null>();
  const [adding, setAdding] = useState(params.get("add") === "1");
  const [from] = useState({ sale: params.get("sale") || undefined, receipt: params.get("receipt") || undefined });
  // Из оплаты возвращаются прямо к приглашению: тогда оно над списком, иначе открытая форма осталась бы далеко внизу
  const [invited] = useState(params.has("invite"));
  const boss = me.platform_role === "super_admin";
  // Свои сайты нужны только общему сайту команды: список клиентов их не ждет
  const [own, setOwn] = useState<ProjectList | null>(null);
  const [ownError, setOwnError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const loadOwn = useCallback(() => {
    setOwnError(null);
    api.listProjects().then(setOwn).catch((e: unknown) => setOwnError(projectErrorText(e)));
  }, [api]);
  useEffect(() => { if (boss) loadOwn(); }, [boss, loadOwn]);

  const closeForm = () => {
    setAdding(false);
    if (!params.has("add")) return;
    const next = new URLSearchParams(params);
    next.delete("add");
    next.delete("sale");
    next.delete("receipt");
    setParams(next, { replace: true });
  };
  return (
    <div className="stack-lg">
      <PageHead title="Клиенты">
        {!adding && <button type="button" className="btn primary" onClick={() => setAdding(true)}>Добавить клиента</button>}
      </PageHead>
      {adding && <AddClient {...(params.get("add") === "1" ? from : {})} onClose={closeForm} />}
      <Waiting attention={attention} deletions={deletions} />
      <section className="card stack my-sites cl-one" id="all-clients" aria-label="Список клиентов">
        {boss && ownError && <Banner kind="warn">{ownError} <button type="button" className="btn sm" onClick={loadOwn}>Повторить</button></Banner>}
        {invited && <ClientInvites />}
        <ClientsList rows={rows} version={version} />
        {!invited && <ClientInvites />}
        {boss && own && <TeamSettings projects={own.projects} onChanged={() => { loadOwn(); setVersion((n) => n + 1); }} />}
      </section>
      <Attention onLoaded={setAttention} />
      <DeletionRequests onLoaded={setDeletions} />
    </div>
  );
}
