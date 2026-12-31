import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { PageEditItem, PageEditPage, PageEditState } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { PAGE_EDIT_STATUS, pageEditBlocked, pageEditBusy, pageEditError, pageEditReason } from "../pageEdit";
import { clientDecides, decides, isOwner } from "../roles";
import { Badge, ErrorState, fmtDate, plural, useAsync } from "../ui/kit";
import { PageEditConsent, PageEditOffer } from "./PageEditConsent";
import { LinkForm, LinkPreview } from "./PageLink";
import { LinkBatch, type LinkBatchRequest } from "./PageLinkBatch";
import { SiteReachNote } from "./SiteReachNote";

const POLL_MS = 5000;
const POLL_MAX = 36; // три минуты: дальше состояние покажет кнопка «Проверить» или новый заход
const FIRST = 5;

/** Страница, которую просят открыть в форме (кнопки очереди «Переписать заголовок» и «Поставить ссылки»). n растет с каждым нажатием. */
export type EditRequest = { url: string; what: "title" | "link"; n: number };
/** Номер последнего выполненного нажатия: форма, открытая заново, прежнее не повторяет. */
export type Served = { current: number };
type Act = "approve" | "reject" | "rollback" | "check";

function Change({ label, before, after }: { label: string; before: string | null; after: string | null }) {
  if (before === after) return null;
  return (
    <div className="grid-2 small">
      <div style={{ minWidth: 0, overflowWrap: "anywhere" }}><div className="muted">{label}, было</div>{before}</div>
      <div style={{ minWidth: 0, overflowWrap: "anywhere" }}><div className="muted">станет</div><b>{after}</b></div>
    </div>
  );
}

function EditCard({ item, owner, enabled, stopped, canReturn, busy, act }: { item: PageEditItem; owner: boolean; enabled: boolean; stopped: boolean; canReturn: boolean; busy: boolean; act: (kind: Act, e: PageEditItem) => void }) {
  const status = PAGE_EDIT_STATUS[item.status];
  const reason = pageEditReason(item);
  return (
    <li className="card stack" data-edit={item.id} data-status={item.status}>
      <div className="row" style={{ gap: 8, justifyContent: "space-between" }}>
        <a href={item.url} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: "anywhere" }}>{item.url}</a>
        <Badge tone={status.tone}>{status.label}</Badge>
      </div>
      {item.kind === "rollback" && <p className="small muted">{item.link ? "Убираем ссылку" : "Возврат прежнего текста"}</p>}
      {item.auto && <p className="small muted">{item.kind === "rollback" ? "Возврат сделан без отдельного согласия, по разрешению владельца." : "Правка сделана без отдельного согласия, по разрешению владельца."}</p>}
      {item.link && <LinkPreview link={item.link} />}
      <Change label={item.search_title ? "Заголовок для поиска (на самой странице прежний)" : "Заголовок"} before={item.before_title} after={item.after_title} />
      {item.other_titles.map((o) => <Change key={o.before + o.after} label="Заголовок для поиска" before={o.before} after={o.after} />)}
      <Change label="Описание" before={item.before_description} after={item.after_description} />
      {reason && <p className="small" data-role="reason">{reason}</p>}
      {item.status === "proposed" && <p className="small muted">Пока ничего не менялось. Согласовать можно до {fmtDate(item.expires_at)}.{!enabled && " Правка страниц выключена."}</p>}
      <div className="row" style={{ gap: 8 }}>
        {owner && item.can_approve && enabled && !stopped && <button type="button" className="btn primary" disabled={busy} onClick={() => act("approve", item)}>Согласовать и внести на сайт</button>}
        {owner && item.can_reject && <button type="button" className="btn" disabled={busy} onClick={() => act("reject", item)}>{item.status === "queued" ? "Убрать из очереди" : "Отклонить"}</button>}
        {owner && item.can_check && <button type="button" className="btn sm" disabled={busy} onClick={() => act("check", item)}>Проверить</button>}
        {canReturn && item.can_rollback && <button type="button" className="btn sm" disabled={busy} onClick={() => act("rollback", item)}>{item.link ? "Убрать ссылку" : "Вернуть прежний текст"}</button>}
        {item.pr_url && <a className="small" href={item.pr_url} target="_blank" rel="noopener noreferrer">Запрос на GitHub</a>}
      </div>
    </li>
  );
}

function Form({ state, request, served, onDone }: { state: PageEditState; request: EditRequest | null; served: Served; onDone: (s: PageEditState) => void }) {
  const api = useApi();
  const [url, setUrl] = useState("");
  const [page, setPage] = useState<PageEditPage | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const box = useRef<HTMLFormElement>(null);

  const open = useCallback(async (address: string) => {
    setBusy(true); setProblem(null); setPage(null);
    try {
      const got = await api.readPageForEdit(address.trim());
      setPage(got); setTitle(got.title); setDescription(got.description ?? "");
    } catch (e) { setProblem(pageEditError(e)); } finally { setBusy(false); }
  }, [api]);

  useEffect(() => {
    if (request?.what !== "title" || request.n <= served.current) return;
    served.current = request.n;
    setUrl(request.url);
    box.current?.scrollIntoView?.({ block: "center" });
    void open(request.url);
  }, [request, served, open]);

  const sameTitle = page !== null && title.trim() === page.title.trim();
  const sameText = page !== null && (!page.description_editable || description.trim() === (page.description ?? "").trim());
  const send = async () => {
    if (!page) return;
    setBusy(true); setProblem(null);
    try {
      // нетронутое поле не отправляем: прежний текст с кавычками или длинный не должен мешать правке соседнего
      onDone(await api.proposePageEdit({ url: page.url, title: sameTitle ? null : title, description: sameText ? null : description, file_sha: page.file_sha }));
      setPage(null); setUrl("");
    } catch (e) { setProblem(pageEditError(e)); } finally { setBusy(false); }
  };
  return (
    <form ref={box} className="card stack" aria-label="Новая правка" onSubmit={(e) => { e.preventDefault(); void (page ? send() : open(url)); }}>
      <label className="stack small">Адрес страницы<input className="input" type="url" placeholder={state.url_pattern?.replace("{slug}", "...") ?? ""} value={url} disabled={busy} onChange={(e) => { setUrl(e.target.value); setPage(null); }} /></label>
      {!page && <div><button type="submit" className="btn" disabled={busy || !url.trim()}>{busy ? "Читаем страницу" : "Открыть страницу"}</button></div>}
      {page && (
        <>
          <label className="stack small">Заголовок, до {state.limits.title_max} знаков<textarea className="input" rows={2} maxLength={Math.max(state.limits.title_max, page.title.length)} value={title} disabled={busy} onChange={(e) => setTitle(e.target.value)} /></label>
          {page.search_title && <p className="small muted">Это заголовок для поиска. На самой странице заголовок статьи другой, он останется прежним.</p>}
          {page.other_titles.map((t) => <p key={t} className="small muted" style={{ overflowWrap: "anywhere" }}>Новый заголовок заменит и заголовок для поиска, сейчас он такой: {t}</p>)}
          {page.description_editable
            ? <label className="stack small">Описание, до {state.limits.description_max} знаков<textarea className="input" rows={3} maxLength={Math.max(state.limits.description_max, page.description?.length ?? 0)} value={description} disabled={busy} onChange={(e) => setDescription(e.target.value)} /></label>
            : <p className="small muted">{page.description === null ? "Описания в файле нет, и поле для него в формате статей не задано, поэтому меняем только заголовок." : "Описание на странице берется не из файла, поэтому меняем только заголовок."}</p>}
          {page.description === null && page.description_editable && <p className="small muted">Описания в файле нет: если заполнить поле, мы его добавим.</p>}
          <div className="row" style={{ gap: 8 }}><button type="submit" className="btn primary" disabled={busy || (sameTitle && sameText) || !title.trim()}>{busy ? "Готовим" : "Показать предпросмотр"}</button><span className="small muted">На сайте пока ничего не изменится.</span></div>
        </>
      )}
      {problem && <p className="small" role="alert">{problem}</p>}
    </form>
  );
}

const PICK = 10; // страниц за одно нажатие: столько правок сайт принимает за сутки

/**
 * Страницы на местах 11-30 (Issue #2054): кнопка подбирает на них ссылки, согласие ниже общим списком.
 * Сотруднику не говорим, почему страница здесь: место в поиске это числа Google клиента (docs/PAGE-EDIT.md, раздел 4а).
 */
function NearPages({ staff, picking, onLinks }: { staff: boolean; picking: boolean; onLinks: (urls: string[]) => void }) {
  const api = useApi();
  const [asked, setAsked] = useState(0); // скольким страницам уже подбирали: следующее нажатие берет следующие
  const q = useAsync(() => api.getPageLift(), [api]);
  if (q.status === "error") return <p className="small muted">Каким страницам нужна ссылка, не загрузилось: {errorText(q.error)}</p>;
  if (q.status !== "ready" || !q.data.pages.length) return null;
  const { total, pages } = q.data;
  const next = pages.slice(asked, asked + PICK);
  return (
    <div className="card stack" data-role="near-pages">
      <p className="small"><b>{staff ? "Поможет ссылка" : "На второй и третьей странице поиска"}: {plural(total, "страница", "страницы", "страниц")}.</b> Поставим на них ссылки с близких по теме страниц этого же сайта. Примерно через шесть недель сравним места в поиске.</p>
      <details>
        <summary className="small">{total > pages.length ? `Первые ${pages.length}` : "Какие страницы"}</summary>
        <ul className="small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>{pages.map((p) => <li key={p.url} style={{ overflowWrap: "anywhere" }}><a href={p.url} target="_blank" rel="noopener noreferrer">{p.title ?? p.url}</a></li>)}</ul>
      </details>
      <div><button type="button" className="btn" disabled={picking || !next.length} onClick={() => { setAsked(asked + next.length); onLinks(next.map((p) => p.url)); }}>{picking ? "Подбираем, список ниже" : !next.length ? "Подобрали, список ниже" : `${asked ? "Подобрать следующие" : "Подобрать ссылки"} (${next.length})`}</button></div>
    </div>
  );
}

/**
 * «Правка страниц» (Issue #1359): заголовок, описание и внутренние ссылки вышедших страниц через репозиторий сайта.
 * staff: сотрудник в карточке клиента (ClientPages). Действует, только пока владелец это разрешил; разрешение включает не он.
 */
export function PageEditPanel({ request = null, batch = null, staff = false, onReady }: { staff?: boolean; request?: EditRequest | null; batch?: LinkBatchRequest | null; onReady?: (can: boolean) => void }) {
  const api = useApi();
  const q = useAsync(() => api.getPageEdit(), [api]);
  // раздел только для сайтов в репозитории: остальным он ничего не дает, поэтому и при загрузке его не видно
  if (q.status === "loading") return null;
  if (!staff && q.status === "ready" && !q.data.available && !q.data.edits.length && (q.data.reason === "no_access" || q.data.reason === "no_site")) return null;
  return (
    <section className="stack" aria-label="Правка страниц" data-role="page-edit">
      <h2 className="an-h">Правка страниц</h2>
      {q.status === "error" ? <ErrorState title="Не удалось загрузить правки страниц" hint={errorText(q.error)} onRetry={q.retry} />
        : <Body first={q.data} request={request} batch={batch} staff={staff} onReady={onReady} />}
    </section>
  );
}

function Body({ first, request, batch, staff, onReady }: { staff: boolean; first: PageEditState; request: EditRequest | null; batch: LinkBatchRequest | null; onReady?: (can: boolean) => void }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = staff || (me !== null && isOwner(me) && !me.support);
  const may = me !== null && decides(me);
  const [s, setS] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const polls = useRef(0);
  const served = useRef(0);
  const batchServed = useRef(0);
  // просьбы подобрать ссылки приходят из двух мест: из проверки ссылок (batch) и из списка почти первых страниц
  const [links, setLinks] = useState<LinkBatchRequest | null>(null);
  const [picking, setPicking] = useState(false);
  const pick = (urls: string[]) => setLinks((was) => ({ urls, n: (was?.n ?? 0) + 1 }));
  useEffect(() => { if (batch) setLinks((was) => ({ urls: batch.urls, n: (was?.n ?? 0) + 1 })); }, [batch]);

  const on = staff ? s.staff : s.enabled;
  const stopped = s.reach?.edits === "stopped"; // сайт не показывает правок: новых не предлагаем, вернуть прежнее можно
  const can = owner && s.available && on && s.reason === null && !stopped;
  useEffect(() => { onReady?.(can); }, [can, onReady]);

  const working = s.edits.some(pageEditBusy);
  useEffect(() => {
    if (!working || busy || polls.current >= POLL_MAX) return;
    const timer = setTimeout(() => { polls.current += 1; api.getPageEdit().then(setS, () => setS((x) => ({ ...x }))); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [s, working, busy, api]);

  const run = async (fn: () => Promise<PageEditState>) => {
    if (busy) return;
    setBusy(true); setProblem(null); polls.current = 0;
    try { setS(await fn()); } catch (e) { setProblem(pageEditError(e)); } finally { setBusy(false); }
  };
  const act = (kind: Act, e: PageEditItem) => run(() => (kind === "approve" ? api.approvePageEdit(e.id, e.preview_sha) : api.actPageEdit(e.id, kind)));
  // отказ по списку: перечитываем, чтобы истекшая или уже решенная ссылка из него ушла
  const approveLinks = (items: { id: string; preview_sha: string }[]) => run(async () => {
    try { return await api.approvePageLinks(items); } catch (e) {
      await api.getPageEdit().then(setS, () => undefined);
      throw e;
    }
  });
  const done = (next: PageEditState) => { polls.current = 0; setS(next); };
  const blocked = pageEditBlocked(s.reason);
  // ссылки, которые согласуют списком, видны все: согласие относится к показанному
  const shown = all ? s.edits : s.edits.filter((e, n) => n < FIRST || (e.link !== null && e.can_approve));
  return (
    <>
      <p className="small">Echo AI меняет заголовок и описание вышедших страниц и ставит в тексте ссылки на другие страницы сайта через его репозиторий. {s.auto ? "Заголовки слабых страниц меняет сам, остальные правки согласует сотрудник Echo AI или владелец проекта." : `Каждую правку согласует ${s.staff ? "сотрудник Echo AI или владелец проекта" : "владелец проекта"}.`}</p>
      {blocked && <p className="small" role="status">{blocked} {!s.available && !staff && <Link to="/connect">Открыть «Подключения»</Link>}</p>}
      <SiteReachNote reach={s.reach?.edits === "one" && !on ? { ...s.reach, edits: "ok" } : s.reach} what="edits" />
      {staff && s.available && !s.staff && (
        <p className="small" role="status" data-role="ask-client">
          {s.enabled ? "Правка страниц включена, но согласует ее только владелец проекта." : "Правка страниц у клиента выключена."} Попросите его один раз нажать «Разрешить правку страниц»: в «Подключениях» или в «Аналитике», «Страницы и статьи».
        </p>
      )}
      {!staff && s.available && !s.enabled && (may ? (
        <div className="card stack">
          {s.renew && <p className="small" role="status">Вы уже включали правку страниц, но текст разрешения дополнился. Прочитайте его и включите заново.</p>}
          <PageEditConsent state={s} onState={done} />
        </div>
      ) : <p className="small">{me !== null && clientDecides(me) ? "Разрешить правку страниц может только клиент: он вошел в кабинет и увидит просьбу в «Подключениях»." : "Разрешить правку страниц может владелец проекта."}</p>)}
      {!staff && may && s.enabled && <PageEditOffer state={s} onState={done} />}
      {can && <Form state={s} request={request} served={served} onDone={done} />}
      {can && <LinkForm state={s} request={request} served={served} onDone={done} />}
      {problem && <p className="small" role="alert">{problem}</p>}
      {can && <NearPages staff={staff} picking={picking} onLinks={pick} />}
      {can && <LinkBatch state={s} request={links} served={batchServed} busy={busy} onState={done} onApprove={approveLinks} onRun={setPicking} />}
      {shown.length > 0 && <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>{shown.map((e) => <EditCard key={e.id} item={e} owner={owner} enabled={on} stopped={stopped} canReturn={owner && (!staff || s.staff)} busy={busy} act={act} />)}</ul>}
      {s.edits.length > shown.length && <div><button type="button" className="btn sm" onClick={() => setAll(true)}>Показать все ({s.edits.length})</button></div>}
      {!staff && owner && s.enabled && (
        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn sm" disabled={busy} onClick={() => run(() => api.setPageEditPermission(false))}>Выключить правку страниц</button>
          <span className="small muted">Предложения без согласия и ссылки в очереди снимутся, вернуть прежнее можно и после.</span>
        </div>
      )}
    </>
  );
}
