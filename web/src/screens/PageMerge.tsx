import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type PageMergeBatch, type PageMergeItem, type PageMergeRow, type PageMergeState } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { PAGE_MERGE_LABEL, PAGE_MERGE_STATUS, PAGE_MERGE_TERMS, PAGE_MERGE_VERSION, pageMergeBusy, pageMergeError, pageMergeReason, parseMergeRows } from "../pageMerge";
import { clientDecides, decides, isOwner } from "../roles";
import { Badge, ErrorState, fmtDate, useAsync } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtValue } from "./analyticsModel";
import { PermissionPlace } from "./PageEditConsent";
import { SiteReachNote } from "./SiteReachNote";

const PAUSE_MS = 3200; // сервер читает страницы не чаще раза в 3 секунды
const RETRIES = 4;
const POLL_MS = 15000;
const POLL_MAX = 40;
const SHOWN = 20;
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));
const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
type Missed = { url: string; why: string };

/** Список уходит на сервер частями: он читает каждую страницу и ее файл, на сайте при этом ничего не меняется. */
function Form({ state, onState }: { state: PageMergeState; onState: (s: PageMergeState) => void }) {
  const api = useApi();
  const [text, setText] = useState("");
  const [section, setSection] = useState("");
  const [at, setAt] = useState<{ done: number; total: number } | null>(null);
  const [missed, setMissed] = useState<Missed[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const alive = useAlive();
  const { rows, bad } = parseMergeRows(text);
  const one = rows.length === 1 && rows[0].target !== null && !bad.length;

  const send = async (part: PageMergeRow[]) => {
    for (let n = 0; ; n += 1) {
      try { return await api.proposePageMerge(part); } catch (e) {
        if (!(e instanceof ApiRequestError) || e.code !== "busy" || n >= RETRIES || !alive.current) throw e;
        await wait(PAUSE_MS);
      }
    }
  };
  const go = async () => {
    const all = one && section.trim() ? [{ ...rows[0], section }] : rows;
    let left = all, done = 0, idle = 0;
    setMissed(bad.map((url) => ({ url, why: "Нужны два адреса с https:// или адрес и слово «убрать»." }))); setProblem(null);
    setAt({ done, total: all.length });
    try {
      while (left.length) {
        if (left !== all) await wait(PAUSE_MS);
        if (!alive.current) return;
        const part = left.slice(0, state.limits.rows);
        const got = await send(part);
        if (!alive.current) return;
        onState(got.state);
        // busy у строки: сервер не успел ее прочитать, присылаем снова
        const later = part.filter((_, n) => got.results[n]?.error === "busy");
        idle = later.length === part.length ? idle + 1 : 0;
        if (idle > RETRIES) throw new ApiRequestError("busy", 503);
        setMissed((m) => [...m, ...got.results.filter((r) => r.error && r.error !== "busy").map((r) => ({ url: r.url, why: pageMergeReason(r.error) ?? "" }))]);
        done += part.length - later.length;
        left = [...later, ...left.slice(part.length)];
        setAt({ done, total: all.length });
      }
      setText(""); setSection("");
    } catch (e) {
      if (!alive.current) return;
      setProblem(pageMergeError(e));
      setText(left.map((r) => `${r.url}\t${r.target ?? "убрать"}`).join("\n")); // неотправленное остается в поле
    } finally { if (alive.current) setAt(null); }
  };
  return (
    <form className="card stack" aria-label="Список страниц" onSubmit={(e) => { e.preventDefault(); void go(); }}>
      <label className="stack small">Что с чем объединить, по одной странице в строке
        <textarea className="input" rows={5} value={text} disabled={at !== null} placeholder={"https://site.ru/blog/slabaya/  https://site.ru/blog/silnaya/\nhttps://site.ru/blog/lishnyaya/  убрать"} onChange={(e) => setText(e.target.value)} />
      </label>
      <p className="small muted">Сначала слабая страница, затем сильная или слово «убрать». Можно вставить два столбца из таблицы.</p>
      {one && <label className="stack small">Раздел, который переносим в сильную страницу (необязательно)<textarea className="input" rows={6} maxLength={state.limits.section_max} value={section} disabled={at !== null} placeholder={"## Подзаголовок\n\nТекст, который стоит сохранить."} onChange={(e) => setSection(e.target.value)} /></label>}
      <div className="row" style={{ gap: 8 }}><button type="submit" className="btn" disabled={at !== null || !rows.length}>{at ? "Читаем страницы" : `Проверить и добавить в список (${fmtValue(rows.length)})`}</button><span className="small muted">На сайте пока ничего не изменится.</span></div>
      {at && <p className="small" role="status">Прочитано {fmtValue(at.done)} из {fmtValue(at.total)}. Не закрывайте страницу.</p>}
      {problem && <p className="small" role="alert">Остановились: {problem}</p>}
      {missed.length > 0 && <details open><summary className="small">Не вошли ({fmtValue(missed.length)})</summary><ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{missed.map((m, n) => <li key={n} style={{ overflowWrap: "anywhere" }}>{path(m.url)}: {m.why}</li>)}</ul></details>}
    </form>
  );
}

function Lost({ item }: { item: PageMergeItem }) {
  const info = item.info;
  if (!info) return null;
  return (
    <p className="small muted">
      Слов: {fmtValue(info.words)}. {info.visited === true ? <b>За 28 дней на нее заходили из поиска. </b> : info.visited === false ? "За 28 дней из поиска не заходили. " : "О переходах из поиска данных нет. "}
      {info.heads.length > 0 && <>Разделы: {info.heads.join("; ")}. </>}
      {!!info.linked_from && <b>На нее ссылаются другие страницы сайта ({fmtValue(info.linked_from)}): они могут остаться и вести на 404. Лучше объедините ее с близкой по теме. </b>}
      {info.old_redirects === "yes" && <b>На нее ведут прежние переадресации сайта: их старые адреса ответят 404.</b>}
      {info.old_redirects === "unknown" && <b>Прежние переадресации сайта прочитать не удалось: проверьте, не ведут ли они на эту страницу.</b>}
    </p>
  );
}

function Row({ item, action }: { item: PageMergeItem; action: React.ReactNode }) {
  const status = PAGE_MERGE_STATUS[item.status];
  const reason = pageMergeReason(item.error);
  return (
    <li className="stack" data-merge={item.id} data-status={item.status} style={{ borderTop: "1px solid var(--line)", paddingTop: 8, gap: 4 }}>
      <div className="row" style={{ gap: 8, justifyContent: "space-between" }}>
        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}><a href={item.url} target="_blank" rel="noopener noreferrer">{item.title}</a> <span className="small muted">{path(item.url)}</span></span>
        <Badge tone={status.tone}>{status.label}</Badge>
      </div>
      <p className="small" style={{ overflowWrap: "anywhere" }}>{item.target ? <>Ведет на: <a href={item.target} target="_blank" rel="noopener noreferrer">{item.target_title || path(item.target)}</a>{item.has_section && !item.section && ", раздел переносится"}</> : <b>Убрать из поиска, без переадресации</b>}</p>
      <Lost item={item} />
      {item.section && <details open><summary className="small">Раздел, который появится на сильной странице</summary><pre className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: 0 }}>{item.section}</pre></details>}
      {reason && <p className="small" data-role="reason">{reason}</p>}
      {action}
    </li>
  );
}

function Rows({ title, items, limit, action }: { title: string; items: PageMergeItem[]; limit: number; action: (i: PageMergeItem) => React.ReactNode }) {
  const [all, setAll] = useState(false);
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, limit);
  return (
    <section className="stack" aria-label={title}>
      <h3 className="small"><b>{title} ({fmtValue(items.length)})</b></h3>
      <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>{shown.map((i) => <Row key={i.id} item={i} action={action(i)} />)}</ul>
      {items.length > shown.length && <div><button type="button" className="btn sm" onClick={() => setAll(true)}>Показать все ({fmtValue(items.length)})</button></div>}
    </section>
  );
}

const BATCH_TEXT: Record<PageMergeBatch["status"], string> = {
  opening: "готовим запрос", open: "запрос открыт", merged: "слито, проверяем живой сайт", verified: "проверено на сайте",
  stale: "собираем заново", failed: "не выполнено", closed: "закрыто", diverged: "слито с чужими изменениями",
};

function Consent({ state, onState }: { state: PageMergeState; onState: (s: PageMergeState) => void }) {
  const api = useApi();
  const place = `${state.repo} ${state.site_url}`;
  const [agreed, setAgreed] = useState<string | null>(null);
  const agree = agreed === place;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const allow = async () => {
    setBusy(true); setProblem(null);
    try { onState(await api.setPageMergePermission(true, { version: PAGE_MERGE_VERSION, repo: state.repo, site_url: state.site_url })); } catch (e) { setProblem(pageMergeError(e)); setBusy(false); }
  };
  return (
    <details className="card">
      <summary className="small">Прочитать и разрешить объединение страниц</summary>
      <div className="stack" style={{ marginTop: 8 }}>
        <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{PAGE_MERGE_TERMS.map((t) => <li key={t}>{t}</li>)}</ul>
        <PermissionPlace repo={state.repo} site_url={state.site_url} />
        <label className="row small" style={{ gap: 8, flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={agree} onChange={(e) => setAgreed(e.target.checked ? place : null)} />{PAGE_MERGE_LABEL}</label>
        <div><button type="button" className="btn primary" disabled={busy || !agree} onClick={() => void allow()}>Разрешить объединение страниц</button></div>
        {problem && <p className="small" role="alert">{problem}</p>}
      </div>
    </details>
  );
}

/** Разрешение для клиента в кабинете, который ведет сотрудник: самого списка страниц он не видит (Issue #1671). */
export function PageMergeAsk({ first }: { first: PageMergeState }) {
  const api = useApi();
  const [state, setState] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const off = async () => {
    setBusy(true); setProblem(null);
    try { setState(await api.setPageMergePermission(false)); } catch (e) { setProblem(pageMergeError(e)); }
    setBusy(false);
  };
  if (!state.enabled) return <Consent state={state} onState={setState} />;
  return (
    <div className="stack" data-role="merge-permission">
      <p className="small">Объединение слабых страниц разрешено: список согласует ваш менеджер Echo AI.</p>
      <div><button type="button" className="btn sm" disabled={busy} onClick={() => void off()}>Выключить объединение страниц</button></div>
      {problem && <p className="small" role="alert">{problem}</p>}
    </div>
  );
}

/**
 * «Объединение страниц» (Issue #1359, этап 3): слабые страницы уходят с сайта с переадресацией на сильные или без нее.
 * staff: сотрудник в карточке клиента. Действует, только пока это разрешил нынешний владелец; разрешение включает не он.
 */
export function PageMergePanel({ staff = false }: { staff?: boolean }) {
  const api = useApi();
  const q = useAsync(() => api.getPageMerge(), [api]);
  if (q.status === "loading") return null;
  if (q.status === "ready" && !q.data.available && !q.data.items.length) return null; // почему нет доступа, уже сказала «Правка страниц»
  return (
    <section className="stack" aria-label="Объединение страниц" data-role="page-merge">
      <h2 className="an-h">Объединение страниц</h2>
      {q.status === "error" ? <ErrorState title="Не удалось загрузить список объединения" hint={errorText(q.error)} onRetry={q.retry} /> : <Body first={q.data} staff={staff} />}
    </section>
  );
}

function Body({ first, staff }: { first: PageMergeState; staff: boolean }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = staff || (me !== null && isOwner(me) && !me.support);
  const may = me !== null && decides(me);
  const [s, setS] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const polls = useRef(0);
  const tidy = owner && s.available && s.enabled && s.reason === null;
  const can = tidy && s.reach?.merges !== "stopped"; // сайт не снимает страницы: новых не убираем, список разобрать и вернуть можно
  const canReturn = owner && s.available && s.reason === null && (!staff || s.enabled);

  const working = s.items.some(pageMergeBusy);
  useEffect(() => {
    if (!working || busy || polls.current >= POLL_MAX) return;
    const timer = setTimeout(() => { polls.current += 1; api.getPageMerge().then(setS, () => setS((x) => ({ ...x }))); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [s, working, busy, api]);

  const run = async (fn: () => Promise<PageMergeState>) => {
    if (busy) return;
    setBusy(true); setProblem(null); polls.current = 0;
    try { setS(await fn()); } catch (e) {
      setProblem(pageMergeError(e));
      await api.getPageMerge().then(setS, () => undefined); // истекшее и уже решенное из списка уходит
    } finally { setBusy(false); }
  };
  const act = (kind: "reject" | "rollback", items: PageMergeItem[]) => run(() => api.actPageMerge(kind, items.map((i) => i.id)));
  const back = (items: PageMergeItem[]) => {
    if (window.confirm(items.length === 1 ? `Вернуть страницу ${path(items[0].url)} на сайт?` : `Вернуть на сайт страниц: ${items.length}?`)) void act("rollback", items);
  };
  const by = (...list: PageMergeItem["status"][]) => s.items.filter((i) => list.includes(i.status));
  const proposed = by("proposed"), queued = by("queued"), going = by("moving", "returning"), done = by("verified"), rest = by("failed", "stale", "closed", "expired", "rejected", "rolled_back");
  const risky = proposed.filter((i) => i.info?.visited).length;
  const returnable = (i: PageMergeItem) => canReturn && i.can_rollback && <div><button type="button" className="btn sm" disabled={busy} onClick={() => back([i])}>Вернуть страницу</button></div>;
  const blocked = pageMergeReason(s.reason);
  return (
    <>
      <p className="small">Слабая страница уходит с сайта, а ее адрес постоянно ведет на сильную. Список согласует человек один раз, дальше страницы уходят на сайт частями, каждую часть проверяем на живом сайте.</p>
      {blocked && <p className="small" role="status">{blocked}</p>}
      <SiteReachNote reach={s.reach} what="merges" />
      {s.available && !s.enabled && (staff ? <p className="small" role="status">Владелец проекта еще не разрешил объединение страниц. Клиент, который вошел в кабинет сотрудника, включает его в «Подключениях». Пока клиент не вошел, это делает сам сотрудник: «Аналитика», «Страницы и статьи», «Инструменты команды».</p> : may ? <Consent state={s} onState={setS} /> : <p className="small">{me !== null && clientDecides(me) ? "Разрешить объединение страниц может только клиент: он вошел в кабинет и увидит просьбу в «Подключениях»." : "Разрешить объединение страниц может владелец проекта."}</p>)}
      {can && <Form state={s} onState={(next) => { polls.current = 0; setS(next); }} />}
      {problem && <p className="small" role="alert">{problem}</p>}
      {s.paused && (
        <div className="card stack" data-role="merge-paused">
          <p className="small" role="status"><b>Очередь остановлена.</b> {pageMergeReason(s.paused.error)} Посмотрите страницы ниже: их можно вернуть. Если все в порядке, продолжите.</p>
          {can && <div className="row" style={{ gap: 8 }}><button type="button" className="btn primary" disabled={busy} onClick={() => run(() => api.nudgePageMerge("resume"))}>Продолжить очередь</button></div>}
        </div>
      )}
      {can && proposed.length > 0 && (
        <div className="card stack" data-role="merge-approve">
          <p className="small"><b>Ждут согласия: {fmtValue(proposed.length)}.</b> Просмотрите весь список ниже и снимите неподходящие. Согласие относится ко всем остальным, оно действует до {fmtDate(proposed.reduce((a, b) => ((a.expires_at ?? "") < (b.expires_at ?? "") ? a : b)).expires_at)}.</p>
          <p className="small muted">С переадресацией: {fmtValue(proposed.filter((i) => i.target).length)}, убрать совсем: {fmtValue(proposed.filter((i) => !i.target).length)}{risky > 0 && <>, <b>заходили из поиска: {fmtValue(risky)}</b></>}. В сутки уходит до {fmtValue(s.limits.per_day)}, первая страница каждого вида идет одна.</p>
          <div><button type="button" className="btn primary" disabled={busy} onClick={() => run(() => api.approvePageMerge(proposed.map((i) => ({ id: i.id, preview_sha: i.preview_sha }))))}>Согласовать все ({fmtValue(proposed.length)}) и внести на сайт</button></div>
        </div>
      )}
      <Rows title="Ждут согласия" items={proposed} limit={proposed.length} action={(i) => tidy && <div><button type="button" className="btn sm" disabled={busy} onClick={() => act("reject", [i])}>Убрать из списка</button></div>} />
      <Rows title="Идут на сайт" items={going} limit={SHOWN} action={returnable} />
      <Rows title="Ждут очереди" items={queued} limit={5} action={(i) => tidy && <div><button type="button" className="btn sm" disabled={busy} onClick={() => act("reject", [i])}>Убрать из очереди</button></div>} />
      {tidy && queued.length > 1 && <div><button type="button" className="btn sm" disabled={busy} onClick={() => act("reject", queued)}>Убрать из очереди все ({fmtValue(queued.length)})</button></div>}
      <Rows title="Убраны с сайта" items={done} limit={5} action={returnable} />
      <Rows title="Остальное" items={rest} limit={5} action={returnable} />
      {s.batches.length > 0 && (
        <details><summary className="small">Запросы в репозиторий сайта ({fmtValue(s.batches.length)})</summary>
          <ul className="small stack" style={{ margin: 0, paddingLeft: 18 }}>{s.batches.map((b) => {
            const mine = s.items.filter((i) => i.batch === b.id && i.can_rollback);
            return (
              <li key={b.id}>{b.created_at && `${fmtDate(b.created_at)}: `}{b.kind === "rollback" ? "вернуть" : "объединить"} {fmtValue(b.count)}, {BATCH_TEXT[b.status]}. {b.error && b.error !== b.status && pageMergeReason(b.error)}{" "}
                {b.pr_url && <a href={b.pr_url} target="_blank" rel="noopener noreferrer">Запрос на GitHub</a>}{" "}
                {canReturn && mine.length > 1 && <button type="button" className="btn sm" disabled={busy} onClick={() => back(mine)}>Вернуть страницы ({fmtValue(mine.length)})</button>}
              </li>
            );
          })}</ul>
        </details>
      )}
      <div className="row" style={{ gap: 8 }}>
        {owner && going.length > 0 && <button type="button" className="btn sm" disabled={busy} onClick={() => run(() => api.nudgePageMerge("check"))}>Проверить сейчас</button>}
        {!staff && owner && s.enabled && <><button type="button" className="btn sm" disabled={busy} onClick={() => run(() => api.setPageMergePermission(false))}>Выключить объединение страниц</button><span className="small muted">Список и очередь снимутся. Уже убранные страницы можно вернуть и после.</span></>}
      </div>
    </>
  );
}
