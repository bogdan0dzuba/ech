import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLead } from "../api/types";
import { CopyButton } from "../screens/ProviderGuide";
import { Badge, Banner, LoadingBlock, toast } from "../ui/kit";
import { fmtDateTime } from "./aiKeysModel";
import LeadContact from "./LeadContact";
import { nextStatus, STATUS_LABEL } from "./leadsModel";
import { saveBlob } from "./ledgerModel";
import Proposal, { type ProposalGuard } from "./Proposal";
import {
  eventText, hasReport, hasTalks, isChecking, isExpired, isManual, isWorkable, NOTE_MAX, personName, REASONS, RESULTS,
  salesErrorText, STAGE_TONE, STEP_MAX,
} from "./salesModel";
import type { ActiveSales, SaleDetail, SaleInput, SaleNote, SaleReason, SaleResult } from "./salesTypes";
import { useLeaveGuard } from "./useLeaveGuard";

const POLL_MS = 5000;
const POLL_TIMES = 180; // 15 минут: дольше проверка на сервере не живет

interface Plan { owner: string; next: string; step: string; result: SaleResult | ""; reason: SaleReason | "" }
type Doing = "save" | "finish" | "take" | "reopen" | "note" | "erase" | "report" | "recheck" | "link";

const options = (values: Record<string, string>) =>
  Object.entries(values).map(([id, label]) => <option key={id} value={id}>{label}</option>);

/** Заявка целиком: контакт, отчет, что дальше, заметки и история. Открывается вместо списка.
 * onLead: свежие поля заявки для списка; onRejected: true, если заявка уже не та и карточку закрывает список.
 * onLate: ответ на запись пришел после ухода из карточки (e = null: запись прошла). */
export default function SaleCard({ lead, index, toResult, onBack, onLead, onErased, onRejected, onLate, guard }: {
  lead: AuditLead; index: ActiveSales; toResult: boolean; onBack: () => void;
  onLead: (change: Partial<AuditLead>) => void; onErased: () => void; onRejected: (e: unknown) => boolean;
  onLate: (domain: string, e: unknown, mild?: boolean) => void; guard: ProposalGuard;
}) {
  const api = useApi();
  const heading = useRef<HTMLHeadingElement>(null);
  const resultField = useRef<HTMLSelectElement>(null);
  const proposalGuard = useRef<(() => boolean) | null>(null);
  const [detail, setDetail] = useState<SaleDetail | null>(null);
  const [draft, setDraft] = useState<Partial<Plan>>({});
  const [note, setNote] = useState("");
  const [editing, setEditing] = useState<{ id: string; was: string; text: string } | null>(null);
  const [project, setProject] = useState("");
  const [asking, setAsking] = useState<string | null>(null); // «erase» или номер заметки: ждем второе нажатие
  const [offer, setOffer] = useState(false);
  const [busy, setBusy] = useState<Doing | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [stalled, setStalled] = useState(false); // отчета долго нет: дальше спрашиваем по кнопке
  const alive = useRef(true);
  const turn = useRef(0);
  const status = useRef(lead.status);
  status.current = lead.status;
  useEffect(() => {
    alive.current = true;
    heading.current?.focus();
    return () => { alive.current = false; };
  }, []);

  const talks = hasTalks(lead);
  const expired = isExpired(lead);
  const load = useCallback(async () => {
    const mine = ++turn.current;
    setLoadError(null);
    try {
      const value = await api.getSale(lead.id);
      if (!alive.current || turn.current !== mine) return;
      if (!lead.lead_at || value.lead_at !== lead.lead_at) throw new ApiRequestError("lead_changed", 409);
      setDetail(value);
      if (value.status !== status.current) onLead({ status: value.status }); // этап изменил коллега
    } catch (e) {
      if (!alive.current || turn.current !== mine) return;
      if (!onRejected(e)) setLoadError(e);
    }
  }, [api, lead.id, lead.lead_at, onLead, onRejected]);
  useEffect(() => { if (talks) void load(); }, [talks, load]);

  const ready = talks && !!detail;
  useEffect(() => { if (ready && toResult) resultField.current?.focus(); }, [ready, toResult]);

  // Проверка сайта идет: ждем отчет, не трогая остальные поля заявки и набранный текст
  const checking = isChecking(lead);
  const poll = useCallback(() => {
    void api.getSales({ q: lead.domain }).then((list) => {
      const fresh = list.enabled && list.page.items.find((x) => x.id === lead.id && x.lead_at === lead.lead_at);
      if (alive.current && fresh && !isChecking(fresh))
        onLead({ report_status: fresh.report_status, site_status: fresh.site_status, can_recheck: fresh.can_recheck, checked_at: fresh.checked_at });
    }, (e) => { if (alive.current) onRejected(e); /* доступ пропал: закрываем; нет связи: повторит следующий опрос */ });
  }, [api, lead.id, lead.lead_at, lead.domain, onLead, onRejected]);
  useEffect(() => {
    if (!checking || stalled) return;
    let left = POLL_TIMES;
    const timer = window.setInterval(() => {
      if (--left <= 0) setStalled(true);
      if (!document.hidden) poll();
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [checking, stalled, poll]);

  const who = { me: index.me, names: { ...index.names, ...detail?.names } };
  const staff = detail?.staff ?? index.staff;
  const last = detail?.events[0];
  const saved: Plan = {
    owner: last?.owner_id && staff.includes(last.owner_id) ? last.owner_id : "",
    next: last?.next_on ?? "", step: last?.step ?? "", result: "", reason: "",
  };
  const plan: Plan = { ...saved, ...draft };
  const planChanged = (Object.keys(saved) as (keyof Plan)[]).some((key) => plan[key] !== saved[key]);
  const declined = plan.result === "declined";
  const set = (change: Partial<Plan>) => setDraft((old) => ({ ...old, ...change }));

  // Заметку, которую правят, тем временем удалили: текст переносим в новую
  useEffect(() => {
    if (!editing || !detail || detail.notes.some((n) => n.id === editing.id)) return;
    if (editing.text !== editing.was) setNote((old) => (old.trim() ? `${old}\n${editing.text}` : editing.text));
    setEditing(null);
  }, [detail, editing]);

  // Набранное не теряется молча: спрашивают и карточка, и форма предложения
  const unsaved = (talks && planChanged) || !!note.trim() || (!!editing && editing.text !== editing.was);
  useLayoutEffect(() => {
    guard.current = () => proposalGuard.current?.() !== false &&
      (!unsaved || window.confirm("Несохраненный текст будет потерян. Продолжить?"));
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true; };
    if (unsaved) window.addEventListener("beforeunload", warn);
    return () => {
      guard.current = null;
      window.removeEventListener("beforeunload", warn);
    };
  }, [guard, unsaved]);
  useLeaveGuard(guard);

  /** Одно действие за раз. Заявка другая: решает список. Переговоры изменил коллега: берем свежее, набранное остается. */
  async function run<T>(doing: Doing, fn: (leadAt: string) => Promise<T>): Promise<T | null> {
    if (busy) return null;
    setBusy(doing);
    setError(null);
    try {
      if (!lead.lead_at) throw new ApiRequestError("lead_changed", 409);
      const result = await fn(lead.lead_at);
      if (alive.current) return result;
      if (doing !== "report") onLate(lead.domain, null);
      return null;
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : "";
      // Забрали раздел «Клиенты»: связать нельзя, но заявка открыта. Забрали и заявки: это скажет чтение ниже.
      const clientsClosed = doing === "link" && code === "section_closed";
      if (!alive.current) {
        if (doing !== "report") onLate(lead.domain, e, clientsClosed);
        return null;
      }
      if (!clientsClosed && onRejected(e)) return null;
      setError(e);
      if (code === "check_running") onLead({ report_status: "running", can_recheck: false });
      if (talks || code === "bad_transition") void load(); // и после обрыва связи: запись могла пройти
      return null;
    } finally {
      if (alive.current) setBusy(null);
    }
  }
  function fresh(value: SaleDetail) {
    turn.current++; // чтение, начатое до записи, уже устарело
    setDetail(value);
    onLead({ status: value.status }); // и список узнает, что его строки устарели
  }

  const revision = last?.revision ?? null;
  const planInput = (leadAt: string, closing = false): SaleInput => {
    const late = closing && plan.result !== "callback" && plan.next < index.today;
    const base = {
      expected_lead_at: leadAt, revision, owner_id: plan.owner || index.me,
      next_on: declined || late ? null : plan.next || null, step: declined ? null : plan.step.trim() || null,
    };
    return plan.result ? { ...base, kind: "contact", result: plan.result, reason: declined ? plan.reason || null : null }
      : { ...base, kind: "plan" };
  };
  async function save(e: FormEvent) {
    e.preventDefault();
    const value = await run("save", (at) => api.recordSale(lead.id, planInput(at)));
    if (!value) return;
    setDraft({});
    fresh(value);
    toast(declined ? "Отказ записан" : "Сохранено");
  }
  /** Несохраненное записываем вместе с закрытием. Прошедший срок не мешает: обработанной заявке он не нужен. */
  async function finish() {
    const value = await run("finish", async (at) => {
      if (talks && planChanged) {
        const saved = await api.recordSale(lead.id, planInput(at, true));
        if (alive.current) {
          setDraft({});
          fresh(saved);
        }
      }
      return api.setAuditLeadStatus(lead.id, "done", at);
    });
    if (value) moved(value);
  }
  function moved(value: AuditLead) {
    setDraft({});
    onLead(value);
    if (talks) void load(); // после «Взять в работу» историю загрузит сам эффект
  }
  async function take() {
    const value = await run("take", (at) => api.setAuditLeadStatus(lead.id, "in_work", at));
    if (value) moved(value);
  }
  async function short(doing: Doing, input: { kind: "reopen" | "unlink" } | { kind: "link"; project_id: string }) {
    const value = await run(doing, (at) => api.recordSale(lead.id, { ...input, expected_lead_at: at, revision }));
    if (value) {
      setProject("");
      fresh(value);
    }
  }
  async function saveNote(text: string | null, id?: string) {
    const value = await run("note", (at) => api.saveSaleNote(lead.id, at, text, id));
    if (!value) return;
    if (!id) setNote("");
    else if (editing?.id === id) setEditing(null);
    setAsking(null);
    fresh(value);
  }
  async function download() {
    const file = await run("report", (at) => api.getAuditLeadPdf(lead.id, at));
    if (!file) return;
    saveBlob(file, `echo-ai-audit-${lead.domain.replace(/[^\p{L}\p{N}.-]/gu, "_")}.pdf`);
    toast("Отчет скачивается");
  }
  async function recheck() {
    if (proposalGuard.current?.() === false) return; // новая проверка закроет форму предложения
    const value = await run("recheck", (at) => api.recheckLead(lead.id, at));
    if (!value) return;
    setOffer(false);
    setStalled(false);
    onLead(value);
  }
  async function erase() {
    if (await run("erase", (at) => api.eraseAuditLead(lead.id, { reason: "revocation" }, at))) onErased();
  }

  const step = nextStatus(lead.status);
  return (
    <div className="stack-lg">
      <button type="button" className="lead-link lead-back" onClick={onBack}>← Все заявки</button>
      <section className="card stack" aria-labelledby="sale-h">
        <div className="panel-title">
          <h1 id="sale-h" className="sale-title" ref={heading} tabIndex={-1}>{lead.domain}</h1>
          {lead.status && <Badge tone={STAGE_TONE[lead.status]}>{STATUS_LABEL[lead.status]}</Badge>}
          {lead.test && <Badge>Тест</Badge>}
        </div>
        <LeadContact key={lead.lead_at ?? ""} lead={lead} full onRejected={onRejected} />
        <span className="small faint">
          {isManual(lead) ? "Внесена вручную" : "С сайта"} {fmtDateTime(lead.lead_at)}
          {lead.page && ` · ${lead.page}`}
          {lead.claimed && " · отчет в кабинете клиента"}
          {expired ? " · срок хранения вышел, заявка скоро удалится сама" : lead.expires_at && ` · хранится до ${fmtDateTime(lead.expires_at).slice(0, 10)}`}
        </span>
        {lead.test && <span className="small faint">Номер из нулей ненастоящий: это наша проба или посетитель не захотел оставить контакт. В воронку не входит.</span>}
        {!expired && !isWorkable(lead) && <span className="small faint">Заявка по прежней форме: отчет и заметки для нее недоступны.</span>}
        {error !== null && <Banner kind="crit">{salesErrorText(error)}</Banner>}
        {!expired && step && (lead.status !== "in_work" || !isWorkable(lead)) && (
          <div>
            <button type="button" className="btn primary" disabled={!!busy} onClick={() => void (step.to === "done" ? finish() : take())}>{step.label}</button>
          </div>
        )}
        {ready && detail.status === "done" && lead.status === "done" && (
          <div className="row">
            <button type="button" className="btn" disabled={!!busy} onClick={() => void short("reopen", { kind: "reopen" })}>Вернуть в работу</button>
            {last?.result && <ResultBadge result={last.result} reason={last.reason} />}
          </div>
        )}
        {ready && lead.status === "done" && planChanged && (
          <span className="small" role="status">Набранное в «Что дальше» не записано. Нажмите «Вернуть в работу», и оно вернется на экран.</span>
        )}
        {talks && <Report lead={lead} busy={busy} onDownload={() => void download()} onRecheck={() => void recheck()} onPoll={stalled ? poll : null}
          offer={offer} onOffer={() => { if (!offer || proposalGuard.current?.() !== false) setOffer(!offer); }} />}
      </section>
      {offer && talks && <Proposal lead={lead} onRejected={onRejected} draftGuard={proposalGuard} />}

      {talks && !detail && (loadError === null
        ? <LoadingBlock rows={3} label="Загружаем историю" />
        : <Banner kind="crit">{salesErrorText(loadError)} <button type="button" className="btn sm" onClick={() => void load()}>Повторить</button></Banner>)}

      {ready && lead.status === "in_work" && (
        <section className="card stack" aria-labelledby="sale-next-h">
          <h2 id="sale-next-h">Что дальше</h2>
          <form className="stack" onSubmit={(e) => void save(e)}>
            <div className="lead-fields">
              <div className="field">
                <label htmlFor="sale-result">Результат общения</label>
                <select id="sale-result" ref={resultField} className="input" disabled={!!busy} value={plan.result}
                  onChange={(e) => set({ result: e.target.value as SaleResult | "" })}>
                  <option value="">{last?.result ? `Последний: ${RESULTS[last.result]}` : "Еще не общались"}</option>{options(RESULTS)}
                </select>
              </div>
              {declined ? (
                <div className="field">
                  <label htmlFor="sale-reason">Причина отказа</label>
                  <select id="sale-reason" className="input" required disabled={!!busy} value={plan.reason}
                    onChange={(e) => set({ reason: e.target.value as SaleReason | "" })}>
                    <option value="">Выберите</option>{options(REASONS)}
                  </select>
                </div>
              ) : <>
                <div className="field">
                  <label htmlFor="sale-next">Когда связаться</label>
                  <input id="sale-next" type="date" className="input" disabled={!!busy} required={plan.result === "callback"} min={index.today}
                    value={plan.next} onChange={(e) => set({ next: e.target.value })} />
                </div>
                <div className="field">
                  <label htmlFor="sale-owner">Ответственный</label>
                  <select id="sale-owner" className="input" disabled={!!busy} value={plan.owner} onChange={(e) => set({ owner: e.target.value })}>
                    {!saved.owner && <option value="">Без ответственного</option>}
                    {staff.map((id) => <option key={id} value={id}>{personName(who, id)}</option>)}
                  </select>
                </div>
              </>}
            </div>
            {!declined && (
              <div className="field">
                <label htmlFor="sale-step">Следующий шаг</label>
                <input id="sale-step" className="input" disabled={!!busy} maxLength={STEP_MAX} placeholder="Например, позвонить после 14:00"
                  value={plan.step} onChange={(e) => set({ step: e.target.value })} />
              </div>
            )}
            <div className="row">
              <button type="submit" className="btn primary" disabled={!!busy || !planChanged}>{declined ? "Записать отказ" : "Сохранить"}</button>
              {!declined && <button type="button" className="btn" disabled={!!busy || !(plan.result || last?.result) || (plan.result === "callback" && !plan.next)} onClick={() => void finish()}>Отметить обработанной</button>}
              {!plan.result && !last?.result && <span className="small faint">Чтобы закрыть заявку, выберите результат общения.</span>}
              {declined && <span className="small faint">Заявка перейдет в «Обработанные», заметки останутся.</span>}
            </div>
          </form>
        </section>
      )}

      {ready && (
        <section className="card stack" aria-labelledby="sale-notes-h">
          <h2 id="sale-notes-h">Заметки и история</h2>
          <form className="stack" onSubmit={(e) => { e.preventDefault(); if (note.trim()) void saveNote(note.trim()); }}>
            <div className="field">
              <label htmlFor="sale-note">Новая заметка</label>
              <textarea id="sale-note" className="input" rows={3} maxLength={NOTE_MAX} disabled={busy === "note"}
                placeholder="Что обсудили, о чем договорились" value={note} onChange={(e) => setNote(e.target.value)} />
            </div>
            <div className="row">
              <button type="submit" className="btn" disabled={!!busy || !note.trim()}>Добавить заметку</button>
              <span className="small faint">Видит только команда.</span>
            </div>
          </form>
          <ol className="sale-log">
            {history(detail).map((item) => item.note ? (
              <NoteRow key={item.note.id} note={item.note} author={personName(who, item.note.author_id, "Сотрудник")} busy={!!busy || (!!editing && editing.id !== item.note.id)}
                editing={editing?.id === item.note.id ? editing.text : null} asking={asking === item.note.id}
                onEdit={(text) => setEditing(text === null ? null : editing?.id === item.note.id ? { ...editing, text } : { id: item.note.id, was: text, text })}
                onSave={(text) => void saveNote(text, item.note.id)} onAsk={(on) => setAsking(on ? item.note.id : null)} />
            ) : (
              <li key={item.revision} className="small">
                <span className="faint">{fmtDateTime(item.at)} · {personName(who, item.actor, "Сотрудник")}</span>
                <span>{eventText(detail.events, item.place, who)}</span>
              </li>
            ))}
          </ol>
        </section>
      )}

      {ready && detail.can_link && (
        <section className="card stack" aria-labelledby="sale-client-h">
          <h2 id="sale-client-h">Клиент</h2>
          {detail.project_id ? (
            <div className="row">
              <Link className="btn" to={`/admin/clients/${encodeURIComponent(detail.project_id)}`}>
                Открыть карточку клиента
              </Link>
              <button type="button" className="btn ghost" disabled={!!busy} onClick={() => void short("link", { kind: "unlink" })}>Убрать связь</button>
            </div>
          ) : <>
            <div className="row lead-pick">
              <select className="input" aria-label="Клиент из списка" disabled={!!busy} value={project} onChange={(e) => setProject(e.target.value)}>
                <option value="">Выберите клиента</option>
                {detail.projects?.map((p) => <option key={p.id} value={p.id}>{p.domain ?? `Сайт не указан · ${p.id.slice(0, 8)}`}</option>)}
              </select>
              <button type="button" className="btn" disabled={!!busy || !project} onClick={() => void short("link", { kind: "link", project_id: project })}>Связать</button>
              <Link className="btn ghost" to={`/admin/clients?add=1&sale=${encodeURIComponent(lead.id)}`}>Добавить нового</Link>
            </div>
            <span className="small faint">Новый клиент свяжется с заявкой сам. Связь нужна для учета продаж, доступа к кабинету она человеку не дает.</span>
          </>}
        </section>
      )}

      <div className="row">
        {asking === "erase" ? <>
          <span>Удалить заявку, контакт и заметки? Вернуть их нельзя.</span>
          <button type="button" className="btn danger" autoFocus disabled={!!busy} onClick={() => void erase()}>Да, удалить</button>
          <button type="button" className="btn" disabled={!!busy} onClick={() => setAsking(null)}>Отмена</button>
        </> : <button type="button" className="btn ghost" disabled={!!busy} onClick={() => setAsking("erase")}>Удалить заявку</button>}
      </div>
    </div>
  );
}

export function ResultBadge({ result, reason }: { result: SaleResult; reason: SaleReason | null }) {
  const tone = result === "declined" ? undefined : result === "no_answer" ? "warn" : "ok";
  return <Badge plain tone={tone}>{RESULTS[result]}{reason && ` · ${REASONS[reason]}`}</Badge>;
}

function Report({ lead, busy, offer, onDownload, onRecheck, onPoll, onOffer }: {
  lead: AuditLead; busy: Doing | null; offer: boolean; onDownload: () => void; onRecheck: () => void; onPoll: (() => void) | null; onOffer: () => void;
}): ReactNode {
  if (isChecking(lead) && onPoll) return (
    <div className="row">
      <span className="small">Проверка идет дольше обычного.</span>
      <button type="button" className="btn sm" onClick={onPoll}>Обновить</button>
    </div>
  );
  if (isChecking(lead)) return <span className="small faint" role="status">Проверяем сайт. Отчет появится здесь через несколько минут.</span>;
  const again = lead.can_recheck && <button type="button" className="btn sm" disabled={!!busy} onClick={onRecheck}>Проверить еще раз</button>;
  if (hasReport(lead)) return <>
    <div className="row">
      <button type="button" className="btn" disabled={!!busy} onClick={onDownload}>{busy === "report" ? "Готовим отчет…" : "Полный отчет"}</button>
      <button type="button" className="btn" aria-expanded={offer} onClick={onOffer}>Коммерческое предложение</button>
      <span className="small faint">Проверен {fmtDateTime(lead.checked_at)}. Отправьте файл человеку сами.</span>
    </div>
    {again && <div className="row"><span className="small">В отчет не вошли страницы сайта. Новая проверка заменит этот отчет.</span>{again}</div>}
  </>;
  return (
    <div className="row">
      <span className="small">{lead.report_status === "done" ? "Сайт не открылся, отчета нет." : "Проверка сайта не прошла, отчета нет."}</span>
      {again}
    </div>
  );
}

type LogItem = { at: string; note: SaleNote } | { at: string; note?: undefined; revision: string; actor: string | null; place: number };
/** Заметки и события одной лентой, новые сверху. */
function history(detail: SaleDetail): LogItem[] {
  return [
    ...detail.notes.map((note) => ({ at: note.at, note })),
    ...detail.events.map((event, place) => ({ at: event.at, revision: event.revision, actor: event.actor_id, place })),
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

function NoteRow({ note, author, busy, editing, asking, onEdit, onSave, onAsk }: {
  note: SaleNote; author: string; busy: boolean; editing: string | null; asking: boolean;
  onEdit: (text: string | null) => void; onSave: (text: string | null) => void; onAsk: (on: boolean) => void;
}) {
  return (
    <li>
      <span className="small faint">{fmtDateTime(note.at)} · {author}{note.edited_at && " · изменена"}</span>
      {editing !== null ? (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); if (editing.trim()) onSave(editing.trim()); }}>
          <textarea className="input" aria-label="Текст заметки" autoFocus rows={3} maxLength={NOTE_MAX} disabled={busy} value={editing} onChange={(e) => onEdit(e.target.value)} />
          <div className="row">
            <button type="submit" className="btn sm" disabled={busy || !editing.trim()}>Сохранить</button>
            <button type="button" className="btn sm ghost" disabled={busy} onClick={() => onEdit(null)}>Отмена</button>
          </div>
        </form>
      ) : <>
        <p className="sale-note">{note.text ?? "Заметка не расшифровалась."}</p>
        <span className="row sale-acts">
          {asking ? <>
            <span className="small">Удалить заметку?</span>
            <button type="button" className="btn danger sm" disabled={busy} onClick={() => onSave(null)}>Да, удалить</button>
            <button type="button" className="btn sm" disabled={busy} onClick={() => onAsk(false)}>Отмена</button>
          </> : <>
            {note.text !== null && <CopyButton value={note.text} what="заметку" />}
            {note.mine && note.text !== null && <button type="button" className="btn sm ghost" disabled={busy} onClick={() => onEdit(note.text)}>Изменить</button>}
            {note.mine && <button type="button" className="btn sm ghost" disabled={busy} onClick={() => onAsk(true)}>Удалить</button>}
          </>}
        </span>
      </>}
    </li>
  );
}
