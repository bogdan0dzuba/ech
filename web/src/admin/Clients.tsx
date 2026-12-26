import { useCallback, useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { AdminDeletionList, ProjectList } from "../api/types";
import { useMe } from "../auth/session";
import { projectErrorText } from "../errors";
import { AddSite, siteLimit } from "../screens/AddSite";
import { TeamSettings } from "../screens/TeamSettings";
import { useSiteRows } from "../screens/useSiteRows";
import { Banner, LoadingBlock, PageHead, fmtDate } from "../ui/kit";
import Attention from "./Attention";
import ClientInvites from "./ClientInvites";
import { DeletionRequests } from "./DeletionRequests";
import { ReceiptsNote } from "./Receipts";
import ClientCard from "./clients/ClientCard";
import ClientsList from "./clients/ClientsList";

/**
 * Раздел «Клиенты» (админка): один список с отборами, решения и заявки на удаление только когда они есть.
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
  const navigate = useNavigate();
  const { search } = useLocation();
  const [params, setParams] = useSearchParams();
  const rows = useSiteRows();
  const [deletions, setDeletions] = useState<AdminDeletionList | null>(null);
  const [adding, setAdding] = useState(params.get("add") === "1");
  // Свои сайты нужны только форме «Добавить сайт» и общему сайту команды: список клиентов их не ждет
  const [own, setOwn] = useState<ProjectList | null>(null);
  const [ownError, setOwnError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const loadOwn = useCallback(() => {
    setOwnError(null);
    api.listProjects().then(setOwn).catch((e: unknown) => setOwnError(projectErrorText(e)));
  }, [api]);
  useEffect(loadOwn, [loadOwn]);
  const { full, limit } = own ? siteLimit(me, own) : { full: false, limit: 0 };

  const urgent = deletions ? deletions.counts.new : 0;
  // одобренная заявка: удаление выполняет человек, срок 30 дней от подачи; ближайший срок первым
  const due = (deletions?.items ?? []).filter((d) => d.delete_near && d.delete_by).map((d) => d.delete_by!).sort();
  const deletionNote = [
    urgent > 0 && `Новых заявок на удаление данных: ${urgent}.`,
    due.length > 0 && `Подходит срок удаления по одобренным заявкам: ${due.length}, выполнить до ${fmtDate(due[0])}.`,
  ].filter(Boolean).join(" ");
  const closeForm = (left = false) => {
    setAdding(false);
    if (left || !params.has("add")) return;
    const next = new URLSearchParams(params);
    next.delete("add");
    setParams(next, { replace: true });
  };
  return (
    <div className="stack-lg">
      <PageHead title="Клиенты" />
      {deletionNote && <Banner kind="warn">{deletionNote} <Link to={{ search, hash: "#deletion" }}>Разобрать</Link></Banner>}
      <ReceiptsNote />
      <Attention />
      <section className="card stack my-sites cl-one" id="all-clients" aria-label="Список клиентов">
        <ClientInvites>
          {!adding && <button type="button" className="btn" disabled={full || rows.busy} onClick={() => setAdding(true)}>Добавить сайт</button>}
          {!adding && full && <span className="small muted">Своих сайтов уже {limit}, больше добавить нельзя</span>}
        </ClientInvites>
        {(adding || me.platform_role === "super_admin") && ownError && <Banner kind="warn">{ownError} <button type="button" className="btn sm" onClick={loadOwn}>Повторить</button></Banner>}
        {adding && !own && !ownError && <LoadingBlock rows={1} label="Загружаем ваши сайты" />}
        {adding && own && <AddSite list={own} rows={rows} onList={setOwn} onFull={loadOwn} onClose={closeForm} onExisting={(p) => navigate(`/admin/clients/${encodeURIComponent(p.id)}`)} />}
        <ClientsList rows={rows} version={version} quiet={adding} />
        {me.platform_role === "super_admin" && own && <TeamSettings projects={own.projects} onChanged={() => { loadOwn(); setVersion((n) => n + 1); }} />}
      </section>
      <DeletionRequests onLoaded={setDeletions} />
    </div>
  );
}
