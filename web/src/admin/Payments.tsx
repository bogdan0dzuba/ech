import { useState } from "react";
import { Link, Navigate, Route, Routes, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { ClientPayment, ClientStatus, FinClientCard, FinTx, PaymentInput } from "../api/types";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";
import { useSessionOptional } from "../auth/session";
import { hasSection } from "../roles";
import { isSiteName } from "../domain";
import { hostOf, TariffLine, UpgradeNote } from "./FinanceClients";
import ServicePackagePanel from "./ServicePackage";
import { financeText, fmtDay, fmtMoney, LINK_LABEL, nextPeriodFrom, overlapping, parseRubles, payBadge, paymentErrorText, plusMonthsMinusDay, STATUS_LABEL, STATUSES } from "./paymentsModel";

// Оплаты одного клиента и сверка (Issue #93, docs/ADMIN.md 4а), список в FinanceClients.tsx: раздел «ДДС и финансы». Оплаты вносятся вручную, платежей и
// списаний здесь нет. Оплата описывает период и в ДДС не входит: деньги считаются только по операциям выписок.

const errText = (e: unknown) => (isReauth(e) ? REAUTH_TEXT : paymentErrorText(e));

function Gatekeeper({ error, title, retry }: { error: unknown; title: string; retry: () => void }) {
  if (isAdminOnly(error)) return <AdminOnlyNotice />;
  if (isSectionClosed(error)) return <SectionClosedNotice />;
  return <ErrorState title={title} hint={errText(error)} onRetry={retry} />;
}

function PayBadge({ c }: { c: FinClientCard }) {
  const t = payBadge(c);
  return <>{t.tone ? <Badge tone={t.tone}>{t.label}</Badge> : <Badge plain>{t.label}</Badge>}{t.note && <span className="small muted"> {t.note}</span>}<UpgradeNote c={c} /></>;
}

interface Form {
  amount: string;
  currency: string;
  paid_on: string;
  period_from: string;
  period_to: string;
  product_label: string;
  note: string;
  tx: FinTx | null;
}
/** Период с первого неоплаченного дня договора: после первой статьи начало срока выбрал сервер, а не сотрудник. */
const emptyForm = (today: string, from: string): Form => ({ amount: "", currency: "RUB", paid_on: today, period_from: from, period_to: plusMonthsMinusDay(from, 1) ?? from, product_label: "", note: "", tx: null });
/** Форма для карточки; по поступлению из выписки сумма, валюта и дата уже известны. */
function startForm(c: FinClientCard, t: FinTx | null): Form {
  const f = emptyForm(c.today, nextPeriodFrom(c));
  return t ? { ...f, amount: `${Math.floor(t.amount_minor / 100)},${String(t.amount_minor % 100).padStart(2, "0")}`, currency: t.currency, paid_on: t.occurred_on, tx: t } : f;
}

function PaymentForm({ card, initial, onDone, onCancel }: { card: FinClientCard; initial: Form; onDone: () => void; onCancel: () => void }) {
  const api = useApi();
  const [f, setF] = useState<Form>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [similar, setSimilar] = useState<"none" | "found" | "confirmed">("none");
  const [confirmOverlap, setConfirmOverlap] = useState(false);
  const amount = parseRubles(f.amount);
  const overlaps = f.period_from && f.period_to ? overlapping(card.payments, f.period_from, f.period_to) : [];
  const periodBad = !f.period_from || !f.period_to || f.period_to < f.period_from;
  const price = card.commerce?.price_minor;
  const months = periodBad ? 0 : (Number(f.period_to.slice(0, 4)) - Number(f.period_from.slice(0, 4))) * 12
    + Number(f.period_to.slice(5, 7)) - Number(f.period_from.slice(5, 7));
  const fullMonths = [months, months + 1].find((n) => n > 0 && plusMonthsMinusDay(f.period_from, n) === f.period_to);
  const expected = typeof price === "number" && price > 0 && fullMonths && f.currency === "RUB" ? price * fullMonths : null;
  const set = (patch: Partial<Form>) => {
    setF({ ...f, ...patch });
    setConfirmOverlap(false);
    setSimilar("none");
    setError(null);
  };
  async function submit() {
    if (amount === null || periodBad) return;
    setBusy(true);
    setError(null);
    const input: PaymentInput = {
      amount_minor: amount,
      currency: f.currency.trim().toUpperCase(),
      paid_on: f.paid_on,
      period_from: f.period_from,
      period_to: f.period_to,
      product_label: f.product_label.trim() || null,
      note: f.note,
      allow_overlap: confirmOverlap,
      ...(similar === "confirmed" ? { confirm_other_project: true } : {}),
      ...(f.tx ? { fin_transaction_id: f.tx.id } : {}),
    };
    try {
      await api.addClientPayment(card.id, input);
      onDone();
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "similar_project_payment") setSimilar("found");
      else setError(errText(e));
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label="Новая оплата">
      <h3>Внести оплату</h3>
      {f.tx && (
        <Banner kind="info">
          Запись будет связана с поступлением {fmtDay(f.tx.occurred_on)} на {fmtMoney(f.tx.amount_minor, f.tx.currency)}.
        </Banner>
      )}
      <div className="kpis">
        <div className="field">
          <label htmlFor="pay-amount">Сумма, рублей</label>
          <input id="pay-amount" className={`input ${f.amount && amount === null ? "invalid" : ""}`} inputMode="decimal" autoComplete="off" value={f.amount} onChange={(e) => set({ amount: e.target.value })} placeholder="15000 или 15000,50" />
        </div>
        <div className="field">
          <label htmlFor="pay-paid-on">Дата оплаты</label>
          <input id="pay-paid-on" className="input" type="date" value={f.paid_on} onChange={(e) => set({ paid_on: e.target.value })} />
        </div>
      </div>
      {f.amount && amount === null && <span className="xs crit">Сумма: число больше нуля, не больше двух знаков после запятой.</span>}
      <div className="kpis">
        <div className="field">
          <label htmlFor="pay-from">Период с</label>
          <input id="pay-from" className="input" type="date" value={f.period_from} onChange={(e) => set({ period_from: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="pay-to">Период по</label>
          <input id="pay-to" className={`input ${periodBad ? "invalid" : ""}`} type="date" value={f.period_to} onChange={(e) => set({ period_to: e.target.value })} />
        </div>
      </div>
      <span className="row">
        <span className="xs muted">Период на</span>
        {[1, 3, 6, 12].map((n) => (
          <button key={n} type="button" className="btn sm" onClick={() => set({ period_to: plusMonthsMinusDay(f.period_from, n) ?? f.period_to })}>
            {n} мес.
          </button>
        ))}
      </span>
      {periodBad && <span className="xs crit">Дата «по» не раньше даты «с».</span>}
      <p className="small muted">
        Сверьте поступление с выпиской и проверьте соседние даты: повтор на другом сайте замечаем только при точном совпадении даты, валюты и суммы. Укажите только оплаченные дни: от них зависит доступ к работам.{card.commerce?.awaits_first_article && " Пока первая статья не вышла, даты предварительные: в день ее выхода период перенесется вместе со сроком тарифа."}
      </p>
      {amount !== null && expected !== null && amount !== expected && (
        <Banner kind="warn">
          Сумма отличается от тарифа за выбранный период. По месячной цене получается {fmtMoney(expected, "RUB")}.
          Проверьте сумму, даты и согласованную скидку. Запись можно сохранить.
        </Banner>
      )}
      <details open={f.currency !== "RUB" || undefined}>
        <summary>Валюта, продукт и заметка</summary>
        <div className="stack">
        <div className="field">
          <label htmlFor="pay-currency">Валюта</label>
          <input id="pay-currency" className="input" value={f.currency} maxLength={3} autoComplete="off" onChange={(e) => set({ currency: e.target.value })} />
        </div>
      <div className="field">
        <label htmlFor="pay-label">Продукт (необязательно)</label>
        <input id="pay-label" className="input" value={f.product_label} maxLength={200} onChange={(e) => set({ product_label: e.target.value })} />
      </div>
      <div className="field">
        <label htmlFor="pay-note">Заметка (необязательно)</label>
        <textarea id="pay-note" className="input" value={f.note} maxLength={2000} onChange={(e) => set({ note: e.target.value })} />
      </div>
        </div>
      </details>
      {similar !== "none" && (
        <Banner kind="warn">
          В другом проекте этого владельца уже отмечена такая сумма в тот же день. Сверьте обе записи с выпиской.
          <label className="row">
            <input type="checkbox" checked={similar === "confirmed"} disabled={busy}
              onChange={(e) => setSimilar(e.target.checked ? "confirmed" : "found")} /> Подтверждаю отдельное поступление
          </label>
        </Banner>
      )}
      {overlaps.length > 0 && (
        <Banner kind="warn">
          Период пересекается с оплатами: {overlaps.map((p) => `${fmtDay(p.period_from)} – ${fmtDay(p.period_to)}`).join("; ")}. Это бывает при продлении и досрочной оплате.
          <label className="row">
            <input type="checkbox" checked={confirmOverlap} onChange={(e) => setConfirmOverlap(e.target.checked)} /> Пересечение верное, внести
          </label>
        </Banner>
      )}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary" disabled={busy || similar === "found" || amount === null || periodBad || (overlaps.length > 0 && !confirmOverlap)} onClick={() => void submit()}>
          {busy ? "Сохраняем…" : "Сохранить оплату"}
        </button>
        <button className="btn ghost" disabled={busy} onClick={onCancel}>Отмена</button>
      </span>
    </div>
  );
}

function PaymentRow({ p, candidates, onChanged, onError }: { p: ClientPayment; candidates: FinTx[]; onChanged: () => void; onError: (t: string) => void }) {
  const api = useApi();
  const [voiding, setVoiding] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [txId, setTxId] = useState("");
  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try {
      await fn();
      onChanged();
    } catch (e) {
      onError(errText(e));
      setBusy(false);
    }
  }
  const linkable = !p.voided_at && (p.link === "none" || p.link === "deleted") && candidates.length > 0;
  return (
    <tr className={p.voided_at ? "muted" : undefined}>
      <td className="card-title" data-label="Оплачен период">
        <span className="nowrap">{fmtDay(p.period_from)} – {fmtDay(p.period_to)}</span>
        {p.product_label && <div className="xs muted">{p.product_label}</div>}
        {p.note && <div className="xs muted">{p.note}</div>}
      </td>
      <td data-label="Сумма">
        <span className="nowrap">{fmtMoney(p.amount_minor, p.currency)}</span>
        {p.voided_at ? (
          <div className="xs muted">Аннулирована {fmtDate(p.voided_at)}: {p.void_reason}</div>
        ) : (
          <div className={p.link === "mismatch" ? "xs crit" : "xs muted"}>{LINK_LABEL[p.link]}{p.transaction && p.link !== "none" && `: операция ${fmtMoney(p.transaction.amount_minor, p.transaction.currency)}, ${fmtDay(p.transaction.occurred_on)}`}</div>
        )}
        {p.monthly.length > 1 && (
          <details className="xs">
            <summary>По месяцам</summary>
            {p.monthly.map((m) => (
              <div key={m.from}>{fmtDay(m.from)} – {fmtDay(m.to)}: {fmtMoney(m.amount_minor, p.currency)}</div>
            ))}
          </details>
        )}
      </td>
      <td className="nowrap" data-label="Дата оплаты">{fmtDay(p.paid_on)}</td>
      <td data-label="Действия">
        {!p.voided_at && (voiding ? (
          <span className="stack">
            <label className="xs" htmlFor={`void-${p.id}`}>Причина аннулирования (обязательно)</label>
            <input id={`void-${p.id}`} className="input" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
            <span className="row">
              <button className="btn danger sm" disabled={busy || !reason.trim()} onClick={() => void run(() => api.voidClientPayment(p.id, reason))}>
                {busy ? "Аннулируем…" : "Аннулировать"}
              </button>
              <button className="btn ghost sm" disabled={busy} onClick={() => setVoiding(false)}>Отмена</button>
            </span>
          </span>
        ) : (
          <span className="stack">
            <button className="btn sm ghost" onClick={() => { setVoiding(true); setReason(""); }}>Аннулировать</button>
            {linkable && (
              <span className="row">
                <select aria-label="Операция выписки" className="input" value={txId} onChange={(e) => setTxId(e.target.value)}>
                  <option value="">Операция…</option>
                  {candidates.map((t) => (
                    <option key={t.id} value={t.id}>{fmtDay(t.occurred_on)}, {fmtMoney(t.amount_minor, t.currency)}</option>
                  ))}
                </select>
                <button className="btn sm" disabled={busy || !txId} onClick={() => void run(() => api.linkClientPayment(p.id, txId))}>Привязать</button>
              </span>
            )}
          </span>
        ))}
      </td>
    </tr>
  );
}

function Card() {
  const api = useApi();
  const { id = "" } = useParams();
  const q = useAsync(() => api.getPaymentClient(id), [api, id]);
  const [search, setSearch] = useSearchParams();
  const [form, setForm] = useState<{ tx: FinTx | null } | null>(null);
  const [tariff, setTariff] = useState(false);
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const [status, setStatus] = useState<ClientStatus | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const back = search.get("from") === "invite"
    ? <Link to={`/admin/clients?invite=${encodeURIComponent(id)}`}>← Вернуться к приглашению</Link>
    : <Link to="/admin/finance">← Все оплаты</Link>;
  if (q.status === "loading") return <div className="stack-lg">{back}<LoadingBlock rows={4} label="Загружаем карточку" /></div>;
  if (q.status === "error") return <div className="stack-lg">{back}<Gatekeeper error={q.error} title="Не удалось загрузить карточку" retry={q.retry} /></div>;
  const c = q.data;
  // «Внести оплату» из списка открывает форму сразу. После сохранения и отмены метка из адреса уходит: обновление
  // страницы не должно предлагать ту же оплату второй раз
  const close = () => {
    setForm(null);
    if (search.has("pay")) setSearch((p) => { p.delete("pay"); return p; }, { replace: true });
  };
  const shown = form ?? (search.get("pay") === "1" ? { tx: null } : null);
  // Окно тарифа и форма оплаты открыты по очереди: после смены тарифа карточка перечитывается, и форма начинает
  // с нового срока, а введенная оплата не пропадает
  const closeTariff = () => { setTariff(false); q.reload(); };
  const openForm = (tx: FinTx | null) => {
    setForm({ tx });
    if (tariff) closeTariff();
  };
  const reload = () => {
    close();
    setError(null);
    setBusy(false);
    q.reload();
  };
  async function saveStatus() {
    if (!status) return;
    setBusy(true);
    setError(null);
    try {
      await api.setClientStatus(c.id, status);
      setStatus("");
      reload();
    } catch (e) {
      setError(errText(e));
      setBusy(false);
    }
  }
  return (
    <div className="stack-lg">
      {back}
      <section className="card stack fin-client">
        <div className="panel-title">
          <h2>{hostOf(c) ?? c.name}</h2>
          {me && hasSection(me, "clients") && <Link to={`/admin/clients/${encodeURIComponent(c.id)}`}>Карточка клиента</Link>}
        </div>
        {hostOf(c) && !isSiteName(c.name, c.site_url) && <p className="muted">{c.name}</p>}
        <dl className="fin-facts">
          <div><dt>Тариф</dt><dd><TariffLine c={c} /> {!shown && <button type="button" className="btn sm ghost fin-edit" aria-expanded={tariff} onClick={() => (tariff ? closeTariff() : setTariff(true))}>{c.plan ? "Изменить" : "Назначить"}</button>}</dd></div>
          <div><dt>Оплата</dt><dd><PayBadge c={c} /></dd></div>
        </dl>
        {c.commerce?.finance_status === "unissued" && (
          <Banner kind="warn">
            {financeText(c.commerce).label}. Запись об оплате сама по себе не открывает доступ к работе на этом сайте.
          </Banner>
        )}
        {!shown && <span className="row"><button className="btn primary" onClick={() => openForm(null)}>Внести оплату</button></span>}
      </section>
      {tariff && <ServicePackagePanel clientId={c.id} name={c.name} onClose={closeTariff} onManualPay={() => openForm(null)} onPaid={closeTariff} />}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {shown && <PaymentForm key={shown.tx?.id ?? "new"} card={c} initial={startForm(c, shown.tx)} onDone={reload} onCancel={close} />}
      {c.candidates.length > 0 && (
        <div className="card stack">
          <h3>Поступления без записи оплаты</h3>
          <p className="xs muted">Операции выписки, отмеченные этим клиентом. Создайте запись оплаты (период) или привяжите к существующей.</p>
          {c.candidates.map((t) => (
            <span key={t.id} className="row">
              {fmtDay(t.occurred_on)}, {fmtMoney(t.amount_minor, t.currency)}
              <button className="btn sm" onClick={() => openForm(t)}>
                Создать запись оплаты
              </button>
            </span>
          ))}
        </div>
      )}
      <section className="card stack">
        <h2>История оплат</h2>
        {c.payments.length === 0 ? (
          <p className="muted">Оплат пока не вносили.</p>
        ) : (
          <div className="table-wrap cards-sm">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Оплачен период</th>
                  <th>Сумма</th>
                  <th>Дата оплаты</th>
                  <th><span className="sr-only">Действия</span></th>
                </tr>
              </thead>
              <tbody>
                {c.payments.map((p) => (
                  <PaymentRow key={p.id} p={p} candidates={c.candidates} onChanged={reload} onError={setError} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <details className="card fin-status">
        <summary>Статус аккаунта: {c.status ? STATUS_LABEL[c.status] : "не задан"}</summary>
        <div className="stack">
          <p className="small muted">Отметка для учета.{c.status_changed_at && ` Изменена ${fmtDate(c.status_changed_at)}.`} Последний заход клиента: {c.last_login_at ? fmtDate(c.last_login_at) : "не входил"}.</p>
          {c.status === "deleted" ? (
            <p className="small muted">Данные клиента удалены по заявке. Статус не меняется, оплаты хранятся для учета.</p>
          ) : (
            <span className="row">
              <select aria-label="Новый статус" className="input" style={{ maxWidth: 280 }} value={status} onChange={(e) => setStatus(e.target.value as ClientStatus | "")}>
                <option value="">Сменить статус…</option>
                {STATUSES.filter((s) => s !== c.status).map((s) => (
                  <option key={s} value={s}>{STATUS_LABEL[s]}</option>
                ))}
              </select>
              <button className="btn sm" disabled={busy || !status} onClick={() => void saveStatus()}>Сохранить статус</button>
            </span>
          )}
        </div>
      </details>
    </div>
  );
}

/** Очереди сверки (ADMIN.md 4а, правило 5). Оплата без выписки это не ошибка: ждет подтверждения. */
export function Reconciliation() {
  const api = useApi();
  const q = useAsync(() => api.getReconciliation(), [api]);
  const head = <PageHead title="Сверка оплат" sub="Записи оплат и поступления по выпискам: что ждет выписки, где нет периода, где суммы не совпали." />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={3} label="Загружаем сверку" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить сверку" retry={q.retry} /></div>;
  const r = q.data;
  const pay = (p: ClientPayment) => (
    <li key={p.id}>
      <Link to={`/admin/finance/payments/${encodeURIComponent(p.client_id)}`}>{p.client_name || "клиент"}</Link>: {fmtDay(p.period_from)} – {fmtDay(p.period_to)}, {fmtMoney(p.amount_minor, p.currency)}
      {p.transaction && p.link === "mismatch" && <> (в выписке {fmtMoney(p.transaction.amount_minor, p.transaction.currency)})</>}
    </li>
  );
  return (
    <div className="stack-lg">
      {head}
      <section className="card stack">
        <h3>Расхождение сумм: {r.mismatch.total}</h3>
        {r.mismatch.total === 0 ? <p className="muted">Расхождений нет.</p> : <ul>{r.mismatch.items.map(pay)}</ul>}
      </section>
      <section className="card stack">
        <h3>Поступление без периода оплаты: {r.no_period.total}</h3>
        {r.no_period.total === 0 ? (
          <p className="muted">Таких поступлений нет.</p>
        ) : (
          <ul>
            {r.no_period.items.map((t) => (
              <li key={t.id}>
                <Link to={`/admin/finance/payments/${encodeURIComponent(t.client_id)}`}>{t.client_name || "клиент"}</Link>: {fmtDay(t.occurred_on)}, {fmtMoney(t.amount_minor, t.currency)}
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="card stack">
        <h3>Ждет подтверждения выпиской: {r.waiting.total}</h3>
        <p className="xs muted">Пока выписки нет, это не ошибка.</p>
        {r.waiting.total > 0 && <ul>{r.waiting.items.map(pay)}</ul>}
      </section>
    </div>
  );
}

export default function Payments() {
  return (
    <Routes>
      <Route index element={<Navigate to="/admin/finance" replace />} />
      <Route path=":id" element={<Card />} />
    </Routes>
  );
}
