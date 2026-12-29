import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClientList, AdminClientsQuery, ClientStage, ClientsView } from "../../api/types";
import { useMe } from "../../auth/session";
import type { SiteRows } from "../../screens/useSiteRows";
import { withContact } from "../../ui/contact";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, useAsync } from "../../ui/kit";
import { Segmented } from "../../ui/Segmented";
import { AdminOnlyNotice, SectionClosedNotice } from "../AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "../aiKeysModel";
import { useClientMarks } from "./ClientMarks";
import { ClientRow } from "./ClientRow";
import { STAGE, STAGES } from "./view";

import "../../styles/clients.css";
import { isReason, REASON_TITLE } from "../engineReasons";

const PAGE = 50;
type Sort = { id: string; label: string; sort: NonNullable<AdminClientsQuery["sort"]>; dir: "asc" | "desc" };
const WAITING: Sort = { id: "waiting:asc", label: "Сначала те, кто ждет дольше", sort: "waiting", dir: "asc" };
const SORTS: Sort[] = [
  { id: "created:desc", label: "Сначала новые", sort: "created", dir: "desc" },
  { id: "created:asc", label: "Сначала старые", sort: "created", dir: "asc" },
  { id: "activity:desc", label: "Недавно были в кабинете", sort: "activity", dir: "desc" },
  { id: "name:asc", label: "По названию", sort: "name", dir: "asc" },
  { id: "domain:asc", label: "По адресу сайта", sort: "domain", dir: "asc" },
  WAITING,
  { id: "visits:desc", label: "По визитам", sort: "visits", dir: "desc" },
  { id: "plan:desc", label: "По тарифу", sort: "plan", dir: "desc" },
  { id: "lead:asc", label: "По сотруднику", sort: "lead", dir: "asc" },
  { id: "email:asc", label: "По почте", sort: "email", dir: "asc" },
  { id: "stage:asc", label: "По этапу аналитики", sort: "stage", dir: "asc" },
];

/** Обратный порядок: повторное нажатие на столбец и старые ссылки. В списке такая строка видна, только пока выбрана. */
const BACK: Sort[] = [
  { id: "domain:desc", label: "По адресу сайта, с конца", sort: "domain", dir: "desc" },
  { id: "waiting:desc", label: "Сначала те, кто ждет меньше", sort: "waiting", dir: "desc" },
  { id: "visits:asc", label: "По визитам, с меньшего", sort: "visits", dir: "asc" },
  { id: "plan:asc", label: "По тарифу, с меньшего", sort: "plan", dir: "asc" },
  { id: "lead:desc", label: "По сотруднику, с конца", sort: "lead", dir: "desc" },
  { id: "stage:desc", label: "По этапу аналитики, с конца", sort: "stage", dir: "desc" },
];
/** Поиск и отборы в адресе страницы: их сбрасывает одна кнопка. */
const FILTERS = ["q", "stage", "problem", "no_email", "dup", "reason", "sort", "page"];
/** Вкладки прежнего экрана: их адреса стоят в сообщениях Telegram и закладках. */
const TAB_OF: Record<ClientsView, string> = { all: "all", stalls: "stalls", wait: "wait", mine: "sites", tests: "tests", archive: "archive" };

/** Столбцы: нажатие сортирует, повторное меняет направление. */
const COLUMNS: { label: string; sort: Sort["sort"]; dir: Sort["dir"] }[] = [
  { label: "Клиент", sort: "domain", dir: "asc" }, { label: "Что дальше", sort: "waiting", dir: "asc" }, { label: "Визиты / 7 дн.", sort: "visits", dir: "desc" },
  { label: "Тариф", sort: "plan", dir: "desc" }, { label: "Ведет", sort: "lead", dir: "asc" },
];

/** «Развернутый» список помнит этот браузер, отдельно у каждого входа. Память закрыта: обычный «Простой». */
function useFull(user: string): [boolean, (full: boolean) => void] {
  const key = `echo.clients.full.${user}`;
  const [full, set] = useState(() => { try { return localStorage.getItem(key) === "1"; } catch { return false; } });
  return [full, (next) => {
    set(next);
    try { if (next) localStorage.setItem(key, "1"); else localStorage.removeItem(key); } catch { /* до конца визита */ }
  }];
}

/**
 * Список клиентов: все строки одинаковые, остальное отборы в нем (просьба владельца 25.12.2026). Поиск,
 * отборы и сортировка на сервере по всем клиентам и хранятся в адресе: ссылкой можно поделиться, «Назад» возвращает поиск.
 * version: сменился, список перечитывается.
 */
export default function ClientsList({ rows, version = 0 }: { rows: SiteRows; version?: number }) {
  const api = useApi();
  const me = useMe();
  const [full, setFull] = useFull(me.user.id);
  const [params, setParams] = useSearchParams();
  const urlQ = params.get("q") ?? "";
  const view = (Object.keys(TAB_OF) as ClientsView[]).find((v) => TAB_OF[v] === params.get("tab")) ?? "all";
  const stage = (STAGES as string[]).includes(params.get("stage") ?? "") ? (params.get("stage") as ClientStage) : null;
  const problem = params.get("problem") === "1";
  const noEmail = params.get("no_email") === "1";
  const dup = params.get("dup") === "1";
  // отбор из «Состояния движка»: сервер отдает его только владельцу платформы
  const asked = params.get("reason") ?? "";
  const reason = me.platform_role === "super_admin" && isReason(asked) ? asked : null;
  const waits = view === "stalls" || view === "wait";
  const reversed = BACK.filter((s) => s.id === params.get("sort"));
  const sorts = [...(waits ? [WAITING, ...SORTS.filter((s) => s !== WAITING)] : SORTS), ...reversed];
  const sort = sorts.find((s) => s.id === params.get("sort")) ?? sorts[0];
  const page = Math.max(0, Number(params.get("page") ?? 0) || 0);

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
    setParams(next, { replace: true });
  };
  useEffect(() => {
    // После Enter или сброса адрес может обновиться отдельным рендером.
    // Отменяем прежний таймер, чтобы он не вернул список поверх открытой карточки или другого отбора.
    if (typed.trim() === urlQ.trim()) return;
    const t = setTimeout(() => patch({ q: typed.trim() || null }), 350);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed, urlQ, params]);

  const query: AdminClientsQuery = { offset: page * PAGE, view, q: urlQ, stage, problem, noEmail, dup, ...(reason ? { reason } : {}), sort: sort.sort, dir: sort.dir };
  const key = JSON.stringify(query);
  // Ответ помнит свой вопрос: по нему видно, можно ли показывать прежние строки после сбоя
  const q = useAsync(() => api.listClients(query).then((data) => ({ key, data })), [api, key, version]);
  const [last, setLast] = useState<{ key: string; data: AdminClientList } | null>(null);
  const got = q.status === "ready" ? q.data : null;
  useEffect(() => { if (got) setLast(got); }, [got]);
  // Страница за концом списка (старая ссылка, «Дальше» до ответа нового отбора): строк нет, а клиенты есть. Возвращаем на первую
  const past = got?.key === key && page > 0 && got.data.items.length === 0 && got.data.matched > 0;
  useEffect(() => {
    if (past) patch({ page: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [past]);
  // Убрали строку в архив: она сразу исчезает, поэтому говорим куда и даем вернуть
  const [gone, setGone] = useState<{ id: string; name: string } | null>(null);
  const back = useClientMarks(() => { setGone(null); q.reload(); });
  // Бота добавляют в группу в Telegram: вернулись в кабинет, перечитали список
  const invited = useRef(false), reload = useRef(q.reload);
  reload.current = q.reload;
  useEffect(() => {
    const onFocus = () => { if (invited.current) reload.current(); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);

  if (q.status === "error" && isAdminOnly(q.error)) return <AdminOnlyNotice />;
  if (q.status === "error" && isSectionClosed(q.error)) return <SectionClosedNotice />;
  // Пока идет следующий ответ, прежний остается на экране: полоса отборов не мигает. После сбоя старые строки оставляем,
  // только если они отвечают на тот же вопрос
  const failed = q.status === "error";
  const data = got ? got.data : failed && last?.key !== key ? undefined : last?.data;
  // Прежний ответ пуст, а новый отбор еще грузится: «клиентов нет» было бы сказано не о том
  const waiting = !data || past || (!got && last?.key !== key && data.items.length === 0);
  const counts = (data ?? last?.data)?.counts;
  const extra = [stage !== null, problem, noEmail, dup].filter(Boolean).length;
  const filtered = urlQ !== "" || stage !== null || problem || noEmail || dup || reason !== null;
  const reset = () => {
    setTyped("");
    patch(Object.fromEntries(FILTERS.map((k) => [k, null])));
  };
  const order = (id: string) => patch({ sort: id === sorts[0].id ? null : id });
  const all = counts ? STAGES.reduce((n, k) => n + counts[k], 0) : null;
  const tab = (id: ClientsView, label: string, short = label) => ({ id, label: counts ? `${label} ${counts.views[id]}` : label, short: counts ? `${short} ${counts.views[id]}` : short });
  const check = (label: string, name: string, on: boolean, n: number | undefined) => (
    <label className="cl-check">
      <input type="checkbox" checked={on} onChange={(e) => patch({ [name]: e.target.checked ? "1" : null })} />
      <span>{label}{n === undefined ? "" : ` · ${n}`}</span>
    </label>
  );

  return (
    <div className="stack">
      <form className="site-filters" role="search" onSubmit={(e) => { e.preventDefault(); patch({ q: typed.trim() || null }); }}>
        <Segmented<ClientsView> label="Каких клиентов показать" value={view} onChange={(v) => patch({ tab: v === "all" ? null : TAB_OF[v], sort: null })} options={[
          tab("all", "Все"), tab("stalls", "Что стоит", "Стоит"), tab("wait", "Ждем клиента", "Ждем"), tab("mine", "Мои"),
          ...(view === "tests" || (me.platform_role === "super_admin" && (counts?.views.tests ?? 0) > 0) ? [tab("tests", "Тесты")] : []),
          // пока архив пуст, отбора нет
          ...(view === "archive" || (counts?.views.archive ?? 0) > 0 ? [tab("archive", "Архив")] : []),
        ]} />
        <input className="input" type="search" aria-label="Поиск по названию, домену, имени, почте и телефону" value={typed} maxLength={100} placeholder="Домен, имя, почта или телефон" onChange={(e) => setTyped(e.target.value)} />
        <select className="input cl-order" aria-label="Сортировка" value={sort.id} onChange={(e) => order(e.target.value)}>
          {sorts.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
        <details className="cl-more" open={extra > 0 || undefined}>
          <summary>Фильтры{extra > 0 && <> <Badge>{extra}</Badge></>}</summary>
          <div className="cl-filters">
            <label className="cl-sort">
              <span className="small muted">Этап аналитики</span>
              <select className="input" value={stage ?? "all"} onChange={(e) => patch({ stage: e.target.value === "all" ? null : e.target.value })}>
                <option value="all">Любой{all === null ? "" : ` · ${all}`}</option>
                {STAGES.map((k) => <option key={k} value={k}>{STAGE[k].label}{counts ? ` · ${counts[k]}` : ""}</option>)}
              </select>
            </label>
            {check("Нужно внимание", "problem", problem, counts?.problem)}
            {check("Без почты", "no_email", noEmail, counts?.no_email)}
            {(dup || (counts?.dup ?? 0) > 0) && check("Возможные дубли", "dup", dup, counts?.dup)}
          </div>
        </details>
        <Segmented<"short" | "full"> label="Вид списка" size="sm" value={full ? "full" : "short"} onChange={(v) => { rows.close(); setFull(v === "full"); }} options={[{ id: "short", label: "Простой" }, { id: "full", label: "Развернутый" }]} />
      </form>
      {waits && me.platform_role === "super_admin" && <p className="small muted">Утром в рабочий день бот присылает в Telegram, кто ждет команду, если чат подключен. <Link to="/admin/telegram-bot">Куда присылать</Link></p>}
      {filtered && <div className="row" role="status">
        {reason && <span className="small">{REASON_TITLE[reason]}. Пустые проекты сотрудников не показаны.</span>}
        {data && <span className="small muted">Найдено: {data.matched} из {data.total}</span>}
        {reason && view !== "archive" && (counts?.views.archive ?? 0) > 0 && <button type="button" className="btn sm" onClick={() => patch({ tab: TAB_OF.archive, sort: null })}>Еще в архиве: {counts!.views.archive}</button>}
        <button type="button" className="btn ghost sm" onClick={reset}>Сбросить</button>
      </div>}
      {gone && <Banner kind="info"><span role="status">{gone.name} убран в архив.</span> <button type="button" className="btn sm" disabled={back.busy} onClick={() => void back.archive(gone.id, false)}>Вернуть</button></Banner>}
      {back.error && <div className="err" role="alert">{back.error}</div>}
      {rows.error && <div className="err" role="alert">{withContact(rows.error)}</div>}
      {failed && (data
        ? <Banner kind="warn">Список не обновился: {aiKeyErrorText(q.error)} <button type="button" className="btn sm" onClick={q.retry}>Повторить</button></Banner>
        : <ErrorState title="Не удалось загрузить клиентов" hint={aiKeyErrorText(q.error)} onRetry={q.retry} />)}
      {data && data.items.some((c) => !c.summary) && <Banner kind="warn">Не удалось узнать состояние сайтов. <button type="button" className="btn sm" onClick={q.reload}>Повторить</button></Banner>}
      {waiting ? !failed && <LoadingBlock rows={4} label="Загружаем клиентов" />
        : data.items.length === 0 ? (filtered
          ? <EmptyState title="Никого не нашли" action={<button type="button" className="btn" onClick={reset}>Сбросить поиск и фильтры</button>}>Под этот поиск и фильтры клиентов нет.</EmptyState>
          : <p className="small muted" role="status">{view === "stalls" ? "По клиентам ничего не стоит." : view === "wait" ? "Ждать от клиентов нечего." : view === "tests" ? "Сайтов с меткой команды нет." : view === "mine" ? "Сайтов, которые ведете вы, пока нет." : view === "archive" ? "Архив пуст." : "Клиентов пока нет. Первый появится здесь после приглашения или регистрации."}</p>)
        : <div className="site-rows" aria-busy={q.status === "loading"}>
          <div className="cl-columns" role="group" aria-label="Сортировка по столбцу">
            {COLUMNS.map((x) => {
              const on = sort.sort === x.sort, next = on && sort.dir === x.dir ? (x.dir === "asc" ? "desc" : "asc") : x.dir;
              return <button key={x.sort} type="button" aria-pressed={on} onClick={() => order(`${x.sort}:${next}`)}>{x.label}{on && <><span aria-hidden="true"> {sort.dir === "asc" ? "↑" : "↓"}</span><span className="sr-only">, по {sort.dir === "asc" ? "возрастанию" : "убыванию"}</span></>}</button>;
            })}
          </div>
          {data.items.map((c) => <ClientRow key={c.id} c={c} rows={rows} full={full} stalls={waits} about={sort.sort === "activity" ? "activity" : sort.sort === "email" || noEmail ? "owner" : undefined} onChanged={q.reload} onArchived={(x) => { setGone(x); rows.close(); q.reload(); }} onInvite={() => { invited.current = true; }} />)}
        </div>}
      {data && (page > 0 || data.matched > PAGE) && <div className="row">
        <button type="button" className="btn" disabled={page === 0} onClick={() => patch({ page: page > 1 ? String(page - 1) : null }, true)}>Назад</button>
        <button type="button" className="btn" disabled={(page + 1) * PAGE >= data.matched} onClick={() => patch({ page: String(page + 1) }, true)}>Дальше</button>
      </div>}
    </div>
  );
}
