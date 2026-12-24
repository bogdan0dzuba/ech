import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClient, AdminClientList, AdminClientsQuery, ClientStage } from "../../api/types";
import { useSessionOptional } from "../../auth/session";
import { hasSection } from "../../roles";
import { SiteReport } from "../../screens/SiteReport";
import { Segmented } from "../../ui/Segmented";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, useAsync } from "../../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "../AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "../aiKeysModel";
import { PlanCell, PublishBadge, Sources, StageBadge } from "./parts";
import { useClientPayments } from "./useClientPayments";
import { useTariffs } from "./useTariffs";
import { SiteTags } from "../../ui/SiteTags";
import { activityText, domainOf, loginText, OWNER_STATE, ownerStateOf, STAGE, STAGES, whenText } from "./view";

import "../../styles/clients.css";

const PAGE = 50;
const SORTS: { id: string; label: string; sort: NonNullable<AdminClientsQuery["sort"]>; dir: "asc" | "desc" }[] = [
  { id: "created:desc", label: "Сначала новые", sort: "created", dir: "desc" },
  { id: "created:asc", label: "Сначала старые", sort: "created", dir: "asc" },
  { id: "activity:desc", label: "Недавно были в кабинете", sort: "activity", dir: "desc" },
  { id: "name:asc", label: "По названию", sort: "name", dir: "asc" },
  { id: "domain:asc", label: "По домену", sort: "domain", dir: "asc" },
  { id: "email:asc", label: "По почте", sort: "email", dir: "asc" },
  { id: "stage:asc", label: "По этапу аналитики: с начала", sort: "stage", dir: "asc" },
  { id: "stage:desc", label: "По этапу аналитики: подключенные сверху", sort: "stage", dir: "desc" },
];

/** Параметры списка в адресе: ссылка с любым из них ведет на вкладку «Все клиенты» (`tab=all`). */
export const LIST_PARAMS = ["q", "stage", "problem", "no_email", "dup", "sort", "page"];

/**
 * Список клиентов (раздел «Клиенты», админка): основное сразу, подробности в карточке. Поиск, фильтры и сортировка
 * на сервере по всем клиентам, они хранятся в адресе страницы (ссылкой можно поделиться, «Назад» возвращает поиск).
 */
export default function ClientsList({ onLoaded }: { onLoaded?: (data: AdminClientList) => void } = {}) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session && session.state.status === "ready" ? session.state.me : null;
  const payments = useClientPayments(me !== null && hasSection(me, "finance"));
  const tariffs = useTariffs(me !== null && hasSection(me, "finance"));
  const [params, setParams] = useSearchParams();
  const urlQ = params.get("q") ?? "";
  const stage = (STAGES as string[]).includes(params.get("stage") ?? "") ? (params.get("stage") as ClientStage) : null;
  const problem = params.get("problem") === "1";
  const noEmail = params.get("no_email") === "1";
  const dup = params.get("dup") === "1";
  const sortId = SORTS.some((s) => s.id === params.get("sort")) ? (params.get("sort") as string) : "created:desc";
  const page = Math.max(0, Number(params.get("page") ?? 0) || 0);
  const sort = SORTS.find((s) => s.id === sortId) ?? SORTS[0];

  // строка поиска набирается свободно, в адрес и на сервер уходит через паузу или по Enter
  const [typed, setTyped] = useState(urlQ);
  useEffect(() => setTyped(urlQ), [urlQ]);
  const patch = (changes: Record<string, string | null>, keepPage = false) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    if (!keepPage) next.delete("page");
    if (!next.has("tab")) next.set("tab", "all"); // адрес без вкладки со снятым поиском не уводит к «Моим сайтам»
    setParams(next, { replace: true });
  };
  useEffect(() => {
    // После Enter или сброса адрес может обновиться отдельным рендером.
    // Отменяем прежний таймер, чтобы он не вернул список поверх открытой карточки или другой вкладки.
    if (typed.trim() === urlQ.trim()) return;
    const t = setTimeout(() => patch({ q: typed.trim() || null }), 350);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, urlQ, params]);

  const query: AdminClientsQuery = { offset: page * PAGE, q: urlQ, stage, problem, noEmail, dup, sort: sort.sort, dir: sort.dir };
  const q = useAsync(() => api.listClients(query), [api, urlQ, stage, problem, noEmail, dup, sortId, page]);
  const [last, setLast] = useState<AdminClientList | null>(null);
  useEffect(() => {
    if (q.status !== "ready") return;
    setLast(q.data);
    onLoaded?.(q.data);
  }, [q, onLoaded]);
  const filtered = urlQ !== "" || stage !== null || problem || noEmail || dup;
  const reset = () => {
    setTyped("");
    patch(Object.fromEntries(LIST_PARAMS.map((k) => [k, null])));
  };

  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    return <ErrorState title="Не удалось загрузить клиентов" hint={aiKeyErrorText(q.error)} onRetry={q.retry} />;
  }
  // пока грузится следующий ответ, прежний остается на экране: полоса фильтров не мигает, счетчики не пропадают
  const data = q.status === "ready" ? q.data : last;
  const counts = data?.counts;
  const all = counts ? STAGES.reduce((n, k) => n + counts[k], 0) : null;
  const waitingBaseline = data ? data.items.filter((c) => c.baseline.waiting > 0).length : 0;
  const stageOptions = [
    { id: "all", label: `Все${all === null ? "" : ` · ${all}`}` },
    ...STAGES.map((k) => ({ id: k, label: `${STAGE[k].label}${counts ? ` · ${counts[k]}` : ""}` })),
  ];

  return (
    <div className="stack">
      <form className="cl-bar" role="search" onSubmit={(e) => { e.preventDefault(); patch({ q: typed.trim() || null }); }}>
        <label className="cl-search">
          <span className="sr-only">Поиск по названию, домену, имени, почте и телефону</span>
          <input className="input" type="search" value={typed} maxLength={100} placeholder="Поиск: название, домен, имя, почта или телефон" onChange={(e) => setTyped(e.target.value)} />
        </label>
        <label className="cl-sort">
          <span className="small muted">Сортировка</span>
          <select className="input" value={sortId} onChange={(e) => patch({ sort: e.target.value === "created:desc" ? null : e.target.value })}>
            {SORTS.map((s) => (
              <option key={s.id} value={s.id}>{s.label}</option>
            ))}
          </select>
        </label>
      </form>
      <div className="cl-filters">
        <Segmented label="Этап аналитики" value={stage ?? "all"} options={stageOptions} onChange={(v) => patch({ stage: v === "all" ? null : v })} size="sm" />
        <label className="cl-check">
          <input type="checkbox" checked={problem} onChange={(e) => patch({ problem: e.target.checked ? "1" : null })} />
          <span>Нужно внимание{counts ? ` · ${counts.problem}` : ""}</span>
        </label>
        <label className="cl-check">
          <input type="checkbox" checked={noEmail} onChange={(e) => patch({ no_email: e.target.checked ? "1" : null })} />
          <span>Без почты{counts ? ` · ${counts.no_email}` : ""}</span>
        </label>
        {(dup || (counts?.dup ?? 0) > 0) && (
          <label className="cl-check">
            <input type="checkbox" checked={dup} onChange={(e) => patch({ dup: e.target.checked ? "1" : null })} />
            <span>Возможные дубли{counts ? ` · ${counts.dup}` : ""}</span>
          </label>
        )}
        {filtered && <button className="btn ghost sm" onClick={reset}>Сбросить</button>}
      </div>

      {!data ? (
        <LoadingBlock rows={4} label="Загружаем клиентов" />
      ) : data.items.length === 0 ? (
        filtered ? (
          <EmptyState title="Никого не нашли" action={<button className="btn" onClick={reset}>Сбросить поиск и фильтры</button>}>
            Под этот поиск и фильтры клиентов нет. Всего в списке {data.total}.
          </EmptyState>
        ) : (
          <EmptyState title="Клиентов пока нет">Первый клиент появится здесь после регистрации.</EmptyState>
        )
      ) : (
        <>
          <p className="small muted" role="status">
            Найдено: {data.matched} из {data.total}. С сайтом: {data.with_site}. Яндекс подключен: {data.yandex_connected}.
          </p>
          {waitingBaseline > 0 && (
            <Banner kind="warn">
              Ждут исходного среза (на этой странице): {waitingBaseline}. Срез снимается сам перед выходом первой статьи, чисел ждем около суток. Если статья ждет дольше, снимите срез кнопкой «Срез» в карточке клиента; у клиента без сайта сначала нужен адрес сайта в его кабинете.
            </Banner>
          )}
          <div className="table-wrap cards-sm" aria-busy={q.status === "loading"}>
            <table className="t t-cards cl-table">
              <caption className="sr-only">Клиенты Echo AI</caption>
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Владелец</th>
                  <th>Этап</th>
                  <th>Подключено</th>
                  <th>Тариф и оплата</th>
                  <th>Активность</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((c) => (
                  <Row key={c.id} c={c} payments={payments} tariffs={tariffs} mine={me?.projects?.some((p) => p.id === c.id && p.role === "owner") ?? false} />
                ))}
              </tbody>
            </table>
          </div>
          <div className="row">
            <button className="btn" disabled={page === 0} onClick={() => patch({ page: page > 1 ? String(page - 1) : null }, true)}>
              Назад
            </button>
            <button className="btn" disabled={(page + 1) * PAGE >= data.matched} onClick={() => patch({ page: String(page + 1) }, true)}>
              Дальше
            </button>
          </div>
        </>
      )}
    </div>
  );
}

/** mine: сайт ведет сам сотрудник. Группу для отчета подключает только владелец сайта, чужому сервер откажет. */
function Row({ c, payments, tariffs, mine }: { c: AdminClient; mine: boolean; payments: ReturnType<typeof useClientPayments>; tariffs: ReturnType<typeof useTariffs> }) {
  const [group, setGroup] = useState(false);
  const domain = domainOf(c.site_url);
  const o = c.owner;
  const ownerState = ownerStateOf(c);
  // показываем подтвержденную почту, иначе адрес из Яндекс ID с пометкой; «ждет кода» и «нет» словами, без адреса
  const shown = o?.email ?? (ownerState === "yandex_only" ? o?.yandex_email ?? null : null);
  const state = OWNER_STATE[ownerState];
  return <>
    <tr>
      <td className="card-title" data-label="Клиент">
        <span className="stack cl-tight">
          {/* Крупно сайт: имя проекта часто повторяет почту или адрес */}
          <Link to={`/admin/clients/${c.id}`} className="cl-name">{domain ?? c.name}</Link>
          {c.domain_move ? <Badge tone="warn">{c.domain_move === "pending" ? "Ожидает выдачи" : "Переход отменен"}</Badge>
            : domain === null ? <span className="small muted">сайт не указан</span>
            : domainOf(c.name) !== domain && <span className="small muted">{c.name}</span>}
          <SiteTags test={c.test} internal={c.internal} lead={!mine && c.owner?.is_staff ? c.owner.name ?? c.owner.email?.split("@")[0] ?? "коллега" : undefined} />
          {(c.duplicates?.length ?? 0) > 0 && (
            <Link to={`/admin/clients/${c.id}#dups`} className="xs cl-dup" title="Тот же сайт есть у другого клиента. Сравнение и как решить: в карточке.">
              <Badge tone="warn">Возможный дубль</Badge>
            </Link>
          )}
        </span>
      </td>
      <td data-label="Владелец">
        <span className="stack cl-tight cl-owner">
          {o?.name && <span>{o.name}</span>}
          {shown ? (
            <span className="cl-email" title={ownerState === "yandex_only" ? `${shown} (из Яндекс ID, кодом не подтвержден)` : shown}>{shown}</span>
          ) : (
            <span className="muted" title={state.hint}>{state.label}</span>
          )}
          {ownerState === "yandex_only" && <span className="xs muted">из Яндекс ID</span>}
          <span className="xs muted">
            {o ? `Вход: ${loginText(o.login_methods)}` : "Людей в кабинете нет"}
            {o?.is_staff ? " · сотрудник Echo AI" : ""}
          </span>
        </span>
      </td>
      <td data-label="Этап">
        <span className="stack cl-tight">
          <StageBadge stage={c.stage} ready={c.ready} />
          {c.problem && <Badge tone="crit">Нужно внимание</Badge>}
          {c.site_off && <Badge tone="warn">Сайт отключен клиентом</Badge>}
          {c.publishing_paused && <Badge tone="warn">Публикации на паузе</Badge>}
        </span>
      </td>
      <td data-label="Подключено">
        <span className="stack cl-tight">
          <Sources c={c} />
          <span className="xs"><span className="muted">Публикация: </span><PublishBadge state={c.publish} noSite={!c.site_url} /></span>
          {mine && c.site_url && <button type="button" className="btn ghost sm cl-group" aria-expanded={group} aria-label={`Группа Telegram для отчета ${domain ?? c.name}`} onClick={() => setGroup((x) => !x)}>Группа для отчета</button>}
        </span>
      </td>
      <td data-label="Тариф и оплата"><PlanCell c={c} payments={payments} tariffs={tariffs} /></td>
      <td data-label="Активность">
        <span className="stack cl-tight">
          <span>{activityText(c.last_activity_at, c.owner?.last_login_at ?? c.last_login_at)}</span>
          <span className="xs muted">Вход: {whenText(c.owner?.last_login_at ?? c.last_login_at) ?? "Еще не входил"}</span>
          <span className="xs muted">Регистрация: {whenText(c.owner?.registered_at ?? c.created_at) ?? fmtDate(c.created_at)}</span>
        </span>
      </td>
    </tr>
    {group && c.site_url && <tr className="cl-group-row"><td colSpan={6}><SiteReport projectId={c.id} host={c.site_url} owner groupsOnly onClose={() => setGroup(false)} /></td></tr>}
  </>;
}
