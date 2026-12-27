import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { useMe, useSessionOptional } from "../auth/session";
import { canSetPlan, hasSection } from "../roles";
import { Banner, ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import AccountNotChosen from "./AccountNotChosen";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { fmtDay, fmtMoney, paymentErrorText, plusMonthsMinusDay } from "./paymentsModel";
import type { ReceiptAssigned, ReceiptClient, ReceiptItem, ReceiptLinked, ReceiptOverlap, ReceiptQueue, ReceiptsWaiting } from "./receiptTypes";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";
import { clientLabel, readableSite } from "../domain";

// «Поступления без клиента» (Issue #1671): менеджер говорит, чей это платеж и какой период оплачен. Отменяет только владелец.

export const RECEIPTS_PATH = "/admin/finance/receipts";
const MAX_MONTHS = 36;
/** Сколько поступлений стоит над списком оплат, остальные на своем экране. */
const BRIEF = 3;
const span = (p: { period_from: string; period_to: string }) => `${fmtDay(p.period_from)} – ${fmtDay(p.period_to)}`;
const site = (url: string | null) => readableSite(url) ?? "без сайта";

function errorText(e: unknown): string {
  if (isReauth(e)) return REAUTH_TEXT;
  if (e instanceof ApiRequestError) {
    if (e.code === "account_not_chosen") return "Владелец сменил выбор счета. Обновите страницу.";
    if (e.code === "section_closed") return "Раздел «Поступления» вам не открыт. Его открывает суперадмин в «Команде».";
  }
  return paymentErrorText(e);
}

/** Очередь на экране устарела: повторять ту же отправку бесполезно, нужен свежий список. */
function staleText(e: unknown): string | null {
  if (!(e instanceof ApiRequestError)) return null;
  if (e.code === "receipt_not_open") return "Этот платеж уже привязан или размечен, второй раз отмечать его не нужно. Список обновлен.";
  if (e.code === "client_not_found") return "Этого клиента больше нельзя выбрать. Список обновлен.";
  if (e.code === "receipt_not_linked") return "Эту привязку уже отменили или заменили. Ничего не изменено, список обновлен.";
  return null;
}

/** Отказ, после которого форма остается: клиент выбран верно, устарели только его тариф или оплаты. */
function changedText(e: unknown): string | null {
  if (!(e instanceof ApiRequestError)) return null;
  if (e.code === "terms_changed") return "Тариф клиента изменился. Платеж не привязан. Проверьте период и отправьте еще раз.";
  if (e.code === "payment_changed") return "Записи об оплате, с которой вы связывали платеж, больше нет или ее изменили. Платеж не привязан. Проверьте период и отправьте еще раз.";
  return null;
}

/** loading: свежей очереди еще нет, период в форме мог устареть.
 * refused: отказ, после которого форма осталась. Он живет снаружи: ответ мог прийти, когда открыли другой платеж. */
interface FormProps { item: ReceiptItem; queue: ReceiptQueue; loading: boolean; onDone: (r: ReceiptAssigned) => void; onStale: (text: string) => void; refused: string | null; onRefused: (text: string | null) => void; onCancel: () => void }

function AssignForm({ item, queue, loading, onDone, onStale, refused, onRefused, onCancel }: FormProps) {
  const api = useApi(), session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const addsClients = !!me && hasSection(me, "clients");
  const start = queue.clients.find((c) => c.id === item.suggestion?.client_id);
  const period = (from: string) => ({ from, to: plusMonthsMinusDay(from, 1) ?? from });
  const [clientId, setClientId] = useState(start?.id ?? "");
  const [dates, setDates] = useState(period(start?.next_from ?? queue.today));
  const [months, setMonths] = useState("1");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [overlaps, setOverlaps] = useState<ReceiptOverlap[]>([]);
  const [entered, setEntered] = useState<"none" | "found" | "confirmed">("none");
  const [similar, setSimilar] = useState<"none" | "found" | "confirmed">("none");
  const [typed, setTyped] = useState(false); // начало периода или число месяцев ввели руками
  /** Отказ, после которого ждем свежую очередь: до нее отправка выключена (loading). */
  const [stuck, setStuck] = useState<{ queue: ReceiptQueue; terms?: string } | null>(null);
  const client = queue.clients.find((c) => c.id === clientId);
  const now = useRef({ queue, terms: client?.terms }); // пока ответ шел, очередь могли перечитать
  useEffect(() => { now.current = { queue, terms: client?.terms }; });
  const reset = () => { setError(null); setOverlaps([]); setEntered("none"); setSimilar("none"); };
  const pick = (id: string) => {
    reset();
    setTyped(false);
    setClientId(id);
    setMonths("1");
    setDates(period(queue.clients.find((c) => c.id === id)?.next_from ?? queue.today));
  };
  // пока форма открыта, сменили тариф или отметили другую оплату: прежний период уже не тот
  const basis = (c?: ReceiptClient) => c && `${c.terms} ${c.next_from}`;
  const [based, setBased] = useState(basis(client));
  const [moved, setMoved] = useState(false);
  const fresh = stuck !== null && queue !== stuck.queue;
  if (fresh) setStuck(null);
  if (client && fresh && typed && client.terms === stuck.terms) {
    // условия те же, ушла только запись об оплате: введенное руками остается
    if (basis(client) !== based) setBased(basis(client));
    setMoved(false);
    // до первой статьи вводят только месяцы: дату начала на экране не видно, ее берем свежую
    if (client.awaits_first_article) setDates(period(client.next_from));
  } else if (client && basis(client) !== based) {
    setBased(basis(client));
    setMoved(true);
    pick(client.id);
  }
  const choose = (id: string) => {
    setBased(basis(queue.clients.find((c) => c.id === id)));
    setMoved(false);
    onRefused(null);
    pick(id);
  };
  const setPeriod = (next: Partial<typeof dates>) => { reset(); if (next.from !== undefined) setTyped(true); setDates({ ...dates, ...next }); };
  const count = /^\d{1,2}$/.test(months) ? Number(months) : 0;
  const waits = client?.awaits_first_article === true;
  const from = dates.from;
  const to = !waits ? dates.to : count > 0 && count <= MAX_MONTHS ? plusMonthsMinusDay(from, count) ?? "" : "";
  const bad = !from || !to || to < from;
  const full = bad ? undefined : Array.from({ length: MAX_MONTHS }, (_, i) => i + 1).find((n) => plusMonthsMinusDay(from, n) === to);
  const expected = client?.price_minor && full && item.currency === "RUB" ? client.price_minor * full : null;
  const same = overlaps.filter((o) => o.same_money);
  const others = overlaps.filter((o) => !o.same_money);
  const blocked = overlaps.length > 0 && entered === "none";

  async function submit(as: { period_from: string; period_to: string; payment_id?: string }) {
    setBusy(true);
    setError(null);
    onRefused(null);
    try {
      onDone(await api.assignReceipt(item.id, { client_id: clientId, terms: client?.terms ?? "", ...as, ...(entered === "confirmed" ? { confirm_other_payment: true } : {}), ...(similar === "confirmed" ? { confirm_other_project: true } : {}) }));
    } catch (e) {
      const stale = staleText(e);
      if (stale) return onStale(stale);
      const changed = changedText(e);
      if (changed) {
        reset();
        setStuck(now.current);
        setBusy(false);
        return onRefused(changed);
      }
      const code = e instanceof ApiRequestError ? e.code : "";
      const taken = e instanceof ApiRequestError ? e.data.overlaps ?? [] : [];
      if (code === "similar_project_payment") setSimilar("found");
      else if ((code === "period_overlap" || code === "same_money_entered") && taken.length > 0) {
        setOverlaps(taken);
        setEntered(code === "same_money_entered" ? "found" : "none");
      } else setError(errorText(e));
      setBusy(false);
    }
  }

  return (
    <form className="stack fin-receipt-form" aria-label={`Чей это платеж: ${item.payer || "без имени"}`} onSubmit={(e) => { e.preventDefault(); void submit({ period_from: from, period_to: to }); }}>
      <div className="field">
        <label htmlFor="rc-client">Клиент</label>
        <select id="rc-client" className="input" value={clientId} disabled={busy} onChange={(e) => choose(e.target.value)}>
          <option value="">Выберите клиента</option>
          {queue.clients.map((c) => <option key={c.id} value={c.id}>{clientLabel(c.name, c.site_url, "без сайта")}</option>)}
        </select>
        <span className="hint">
          {clientId && !client ? "Этого клиента больше нельзя выбрать. Укажите другого." : !start ? "Однозначного совпадения нет. Выберите клиента." : clientId !== start.id ? "Клиент выбран вручную. Проверьте период."
            : item.suggestion?.by === "site" ? `Адрес ${site(start.site_url)} указан в назначении платежа.` : `Этот плательщик уже платил за «${start.name}».`}
        </span>
        {addsClients && !clientId && <span className="small muted">Клиента нет в списке? {canSetPlan(me!) ? <Link to={`/admin/clients?add=1&receipt=${encodeURIComponent(item.id)}`}>Добавьте клиента с этой оплатой</Link> : <><Link to="/admin/clients?add=1">Добавьте клиента</Link> и вернитесь: платеж подождет здесь.</>}</span>}
      </div>
      {client && (waits ? (
        <div className="field">
          <label htmlFor="rc-months">Оплачено месяцев</label>
          <input id="rc-months" className="input" inputMode="numeric" value={months} maxLength={2} disabled={busy} onChange={(e) => { reset(); setTyped(true); setMonths(e.target.value.trim()); }} />
          <span className="hint">Срок начнется с первой опубликованной статьи. Предоплата его не запускает.</span>
          {bad && <span className="xs crit">Число месяцев от 1 до {MAX_MONTHS}.</span>}
        </div>
      ) : (
        <>
          <div className="fin-receipt-dates">
            <div className="field"><label htmlFor="rc-from">Оплачено с</label><input id="rc-from" className="input" type="date" value={dates.from} disabled={busy} onChange={(e) => setPeriod({ from: e.target.value })} /></div>
            <div className="field"><label htmlFor="rc-to">По</label><input id="rc-to" className="input" type="date" value={dates.to} disabled={busy} onChange={(e) => setPeriod({ to: e.target.value })} /></div>
          </div>
          <span className="row">
            <span className="xs muted">Период на</span>
            {[1, 3, 6, 12].map((n) => <button key={n} type="button" className="btn sm" disabled={busy || !from} onClick={() => setPeriod({ to: plusMonthsMinusDay(from, n) ?? dates.to })}>{n} мес.</button>)}
          </span>
          {bad && <span className="xs crit">Укажите обе даты, «по» не раньше «с».</span>}
        </>
      ))}
      {refused && <div role="status"><Banner kind="warn">{refused}</Banner></div>}
      {moved && <div role="status"><Banner kind="info">Тариф или оплаты клиента изменились, период предложен заново. Проверьте его.</Banner></div>}
      {expected !== null && expected !== item.amount_minor && (
        <Banner kind="warn">По тарифу за этот период {fmtMoney(expected, "RUB")}, а пришло {fmtMoney(item.amount_minor, item.currency)}. Проверьте период.</Banner>
      )}
      {same.map((o, i) => (
        <Banner key={i} kind="warn">
          Такую же сумму уже внесли вручную за {span(o)}. {/* без номера записи сервер завел бы новую оплату взамен аннулированной */}
          {o.payment_id && <button type="button" className="btn sm" disabled={busy || loading} onClick={() => void submit({ period_from: o.period_from, period_to: o.period_to, payment_id: o.payment_id })}>Это та же оплата, связать</button>}
        </Banner>
      ))}
      {blocked && others.length > 0 && (
        <Banner kind="warn">
          Уже оплачено: {others.map(span).join("; ")}. {!waits ? "Укажите другой период." : <button type="button" className="btn sm" onClick={() => onStale("Список обновлен. Укажите клиента еще раз.")}>Обновить список</button>}
        </Banner>
      )}
      {entered !== "none" && (
        <label className="row"><input type="checkbox" checked={entered === "confirmed"} disabled={busy} onChange={(e) => setEntered(e.target.checked ? "confirmed" : "found")} /> Это другой платеж, отметить отдельно</label>
      )}
      {similar !== "none" && (
        <Banner kind="warn">
          На другом сайте этого владельца уже отмечена такая сумма в тот же день.
          <label className="row"><input type="checkbox" checked={similar === "confirmed"} disabled={busy} onChange={(e) => setSimilar(e.target.checked ? "confirmed" : "found")} /> Это отдельный платеж</label>
        </Banner>
      )}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button type="submit" className="btn primary" disabled={busy || loading || !client || bad || similar === "found" || entered === "found" || blocked}>{busy ? "Сохраняем…" : "Привязать и отметить оплату"}</button>
        <button type="button" className="btn ghost" disabled={busy} onClick={onCancel}>Отмена</button>
      </span>
      <span className="xs muted">Отменить привязку может только владелец.</span>
    </form>
  );
}

const MORE = 100;
/** Больше сервер за раз не отдает. */
const MAX_LINKED = 1000;

function Recent({ first, more, onUndone }: { first: ReceiptLinked[]; more: boolean; onUndone: (text: string) => void }) {
  const api = useApi();
  const [long, setLong] = useState<{ items: ReceiptLinked[]; more: boolean } | null>(null);
  const shown = useRef(first);
  useEffect(() => { shown.current = first; setLong(null); }, [first]); // очередь перечитали: длинный список устарел
  const rows = long?.items ?? first;
  const [asked, setAsked] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (rows.length === 0) return null;
  async function run(call: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await call();
    } catch (e) {
      const stale = staleText(e);
      if (stale) onUndone(stale);
      else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const undo = (r: ReceiptLinked) => run(async () => {
    await api.undoReceipt(r.id, r.payment_id);
    onUndone("Привязка отменена, платеж вернулся в очередь.");
  });
  const load = () => run(async () => {
    const got = await api.getLinkedReceipts(Math.min(rows.length + MORE, MAX_LINKED));
    if (shown.current === first) setLong(got);
  });
  return (
    <section className="card">
      <div className="panel-title"><h2>Уже привязаны</h2><span className="small muted">Последние {rows.length}</span></div>
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <ul className="list fin-link-list">
        {rows.map((r) => (
          <li key={r.payment_id} className="fin-link">
            <span className="fin-more-text"><b>{r.client_name}, {fmtMoney(r.amount_minor, r.currency)}</b><span className="small muted">Пришло {fmtDay(r.day)}, оплачено {span(r)}</span></span>
            {asked === r.payment_id ? (
              <span className="row">
                <span className="small">Отметка об оплате снимется, даже если ее внесли вручную. Платеж вернется в очередь.</span>
                <button type="button" className="btn danger sm" disabled={busy} onClick={() => void undo(r)}>Отменить привязку</button>
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setAsked(null)}>Оставить</button>
              </span>
            ) : <button type="button" className="btn sm" aria-label={`Отменить привязку: ${r.client_name}, ${fmtDay(r.day)}`} onClick={() => { setError(null); setAsked(r.payment_id); }}>Отменить привязку</button>}
          </li>
        ))}
      </ul>
      {(long?.more ?? more) && rows.length < MAX_LINKED && <div><button type="button" className="btn sm" disabled={busy} onClick={() => void load()}>Показать еще</button></div>}
    </section>
  );
}

/** brief: карточка над списком «Оплат». onChanged: оплата отмечена, список под карточкой пора перечитать.
 * version: сменился, значит, у клиента поменяли тариф, а с ним цену и период в форме. */
export default function Receipts({ brief = false, version = 0, onChanged }: { brief?: boolean; version?: number; onChanged?: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getReceipts(), [api, version]);
  const [last, setLast] = useState<ReceiptQueue | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => { if (q.status === "ready") setLast(q.data); }, [q]);
  const d = q.status === "ready" ? q.data : last;
  const [refusal, setRefusal] = useState<{ item: ReceiptItem; text: string } | null>(null);
  /** Отказ показал, что эта очередь устарела: по ней не отправлять, даже если перечитать не вышло. */
  const [outdated, setOutdated] = useState<ReceiptQueue | null>(null);
  const current = useRef(d);
  useEffect(() => { current.current = d; });
  const reread = () => { q.reload(); onChanged?.(); };
  const refuse = (item: ReceiptItem, text: string | null) => {
    if (text === null) return setRefusal((now) => (now?.item.id === item.id ? null : now));
    setRefusal({ item, text });
    setOutdated(current.current);
    reread();
  };
  // id: форма какого платежа ответила. Пока ответ шел, могли начать другой: его форма остается
  const refresh = (text: string, id?: string) => {
    setOpen((now) => (id === undefined || now === id ? null : now));
    setNotice(text);
    setRefusal((now) => (id === undefined || now?.item.id === id ? null : now)); // отказ по другому платежу остается
    reread();
  };
  const gone = open !== null && !d?.items.some((x) => x.id === open);
  const elsewhere = refusal && (gone || open !== refusal.item.id) && (
    <div role="status"><Banner kind="warn">{refusal.item.payer || "Без имени"}, {fmtMoney(refusal.item.amount_minor, refusal.item.currency)}. {refusal.text}</Banner></div>
  );
  if (q.status === "error") {
    if (q.error instanceof ApiRequestError && q.error.code === "account_not_chosen")
      return <AccountNotChosen>Поступления показываем только по одному счету.</AccountNotChosen>;
    if (brief && (isAdminOnly(q.error) || isSectionClosed(q.error))) return null; // об этом говорит список под карточкой
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    if (!open || !last) return (
      <div className="stack-lg">
        {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
        {elsewhere}
        <ErrorState title="Не удалось загрузить поступления" hint="Проверьте связь и повторите." onRetry={q.retry} />
      </div>
    );
  }
  if (!d) return <LoadingBlock rows={brief ? 1 : 3} label="Загружаем поступления" />;
  // Начатая форма остается на месте: и когда строка ушла из первых, и когда список не перечитался (очередь перечитывают и без спроса, после смены тарифа)
  const items = brief ? d.items.filter((x, i) => i < BRIEF || x.id === open) : d.items;
  return (
    <div className="stack-lg">
      {!brief && <PageHead title="Поступления без клиента" />}
      {notice && <div role="status"><Banner kind="info">{notice}</Banner></div>}
      {elsewhere}
      {q.status === "error" && <ErrorState title="Не удалось обновить поступления" hint="Начатое на месте. Список может быть старым." onRetry={q.retry} />}
      {gone && <div role="status"><Banner kind="info">Платежа, который вы открыли, в списке больше нет: его привязали, разметили или вытеснили новые.</Banner></div>}
      <section className="card">
        <div className="panel-title"><h2>{brief ? "Поступления" : "Чей это платеж?"}</h2>{brief ? <Link className="small" to={RECEIPTS_PATH}>{d.total > items.length ? `Все без клиента: ${d.total}` : "Все поступления"}</Link> : <span className="small muted">Счет {d.account}</span>}</div>
        {d.read_failed && <Banner kind="warn">Последнее чтение выписки не удалось: новых поступлений здесь может не быть.</Banner>}
        {d.items.length === 0 ? <p className="muted">{d.read_at ? "Все поступления привязаны к клиентам." : "Выписка по счету еще не прочитана. Поступления появятся после первого чтения."}</p> : (
          <ul className="list fin-link-list">
            {items.map((x) => (
              <li key={x.id} className="fin-link">
                <span className="fin-more-text"><b>{x.payer || "Плательщик не указан"}, {fmtMoney(x.amount_minor, x.currency)}</b><span className="small muted">{fmtDay(x.day)}{x.purpose && `, ${x.purpose}`}</span></span>
                {open !== x.id && <button type="button" className="btn sm" aria-label={`Указать клиента: ${x.payer || "без имени"}, ${fmtDay(x.day)}`} onClick={() => { setNotice(null); setRefusal(null); setOpen(x.id); }}>Указать клиента</button>}
                {open === x.id && <AssignForm item={x} queue={d} loading={q.status === "loading" || d === outdated} onCancel={() => { setRefusal(null); setOpen(null); }} onStale={(text) => refresh(text, x.id)} refused={refusal?.item.id === x.id ? refusal.text : null} onRefused={(text) => refuse(x, text)} onDone={(r) => refresh(`Оплата отмечена: ${r.client_name}, ${span(r)}.`, x.id)} />}
              </li>
            ))}
          </ul>
        )}
        {!brief && d.read_at && <p className="small muted">Выписка прочитана {fmtDateTime(d.read_at)}.</p>}
        {!brief && d.total > d.items.length && <p className="small muted">Показаны последние {d.items.length} из {d.total}.</p>}
      </section>
      {!brief && d.recent && <Recent first={d.recent} more={d.recent_more === true} onUndone={(text) => refresh(text)} />}
    </div>
  );
}

/** Сколько приходов ждут ответа, чьи они, и прочиталась ли выписка: для «Ждет решения» в «Клиентах». Нет права или еще грузится: undefined.
 * null: не загрузилось. "no_account": счет Echo AI не выбран, это не сбой (решение 1696, п. 5). */
export function useReceiptsWaiting(): ReceiptsWaiting | "no_account" | null | undefined {
  const api = useApi(), me = useMe();
  const may = hasSection(me, "receipts") || hasSection(me, "finance");
  const q = useAsync(() => (may ? api.getReceiptsWaiting() : Promise.resolve(undefined)), [api, may]);
  if (q.status === "error") return q.error instanceof ApiRequestError && q.error.code === "account_not_chosen" ? "no_account" : null;
  return q.status === "ready" ? q.data : undefined;
}
