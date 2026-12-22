import { useState } from "react";
import { Link, Route, Routes, useParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { ClientPayment, ClientStatus, FinClientCard, FinTx, PaymentInput, PaymentTariff } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";
import { BusinessFigures } from "./BusinessFinance";
import { financeText, fmtDay, fmtMoney, LINK_LABEL, overlapping, parseRubles, paymentErrorText, paymentTariffText, plusMonthsMinusDay, stateText, STATUS_LABEL, STATUSES, voidTariffText } from "./paymentsModel";

// «Оплаты клиентов» (Issue #93, docs/ADMIN.md 4а): раздел «ДДС и финансы». Оплаты вносятся вручную, платежей и
// списаний здесь нет. Оплата описывает период и в ДДС не входит: деньги считаются только по операциям выписок.

const errText = (e: unknown) => (isReauth(e) ? REAUTH_TEXT : paymentErrorText(e));

function Gatekeeper({ error, title, retry }: { error: unknown; title: string; retry: () => void }) {
  if (isAdminOnly(error)) return <AdminOnlyNotice />;
  if (isSectionClosed(error)) return <SectionClosedNotice />;
  return <ErrorState title={title} hint={errText(error)} onRetry={retry} />;
}

function StateBadge({ s }: { s: Parameters<typeof stateText>[0] }) {
  const t = stateText(s);
  return t.tone ? <Badge tone={t.tone}>{t.label}</Badge> : <Badge plain>{t.label}</Badge>;
}

function StatusBadge({ status }: { status: ClientStatus | null }) {
  if (!status) return <Badge plain>Не задан</Badge>;
  return <Badge tone={status === "active" ? "ok" : status === "suspended" ? "warn" : undefined}>{STATUS_LABEL[status]}</Badge>;
}

function FinanceCell({ c }: { c: Parameters<typeof financeText>[0] }) {
  const t = financeText(c);
  return (
    <>
      {t.tone ? <Badge tone={t.tone}>{t.label}</Badge> : <Badge plain>{t.label}</Badge>}
      {c && c.price_minor !== null && c.finance_status !== "free" && <div className="xs muted">{fmtMoney(c.price_minor, "RUB")} в месяц</div>}
      {t.next && <div className="xs muted">{t.next}</div>}
      {t.beyond && <div className="xs muted">{t.beyond}</div>}
    </>
  );
}

function List() {
  const api = useApi();
  const [page, setPage] = useState(0);
  const q = useAsync(() => api.listPaymentClients(page * 100), [api, page]);
  const head = <PageHead title="Оплаты клиентов" sub="Статус аккаунта и оплаченный период. Оплаты вносятся вручную. Поступления учитываются по выпискам." />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем клиентов" /></div>;
  if (q.status === "error") return <div className="stack-lg">{head}<Gatekeeper error={q.error} title="Не удалось загрузить оплаты" retry={q.retry} /></div>;
  const d = q.data;
  return (
    <div className="stack-lg">
      {head}
      <Banner kind="admin">
        Всего проектов: {d.total}. Активных: {d.active}. Статус не задан: {d.status_unset}. С периодом оплаты на сегодня без учета договора: {d.paid_now}. Истекает в ближайшие 14 дней: {d.expiring}. Просрочено: {d.expired}. Без данных об оплате: {d.no_data}.
      </Banner>
      <p className="xs muted">В периоды оплаты входят и поступления по подготовленным или отмененным карточкам. Доступ к работе проверяется отдельно по договору и выдаче сайта.</p>
      <BusinessFigures summary={d.commerce} today={d.today} />
      {d.items.length === 0 ? (
        <EmptyState title="Нет данных">{page > 0 ? "На этой странице клиентов нет." : "Клиентов пока нет."}</EmptyState>
      ) : (
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead>
              <tr>
                <th>Клиент</th>
                <th>Статус</th>
                <th>Последний заход</th>
                <th>Оплачено с, по</th>
                <th>Состояние оплаты</th>
                <th>Последняя сумма</th>
              </tr>
            </thead>
            <tbody>
              {d.items.map((c) => (
                <tr key={c.id}>
                  <td className="card-title" data-label="Клиент">
                    <Link to={`/admin/finance/payments/${encodeURIComponent(c.id)}`}>{c.name}</Link>
                    <div className="xs muted">{c.site_url ? c.site_url.replace(/^https?:\/\//, "") : "сайт не указан"}</div>
                  </td>
                  <td data-label="Статус"><StatusBadge status={c.status} /></td>
                  <td className="nowrap" data-label="Последний заход">{c.last_login_at ? fmtDate(c.last_login_at) : "не входил"}</td>
                  <td className="nowrap" data-label="Оплачено с, по">{c.payment.period_from ? `${fmtDay(c.payment.period_from)} – ${fmtDay(c.payment.period_to)}` : "нет данных"}</td>
                  <td data-label="Состояние оплаты">
                    <StateBadge s={c.payment} />
                    <div className="xs muted">Договор:</div>
                    <FinanceCell c={c.commerce} />
                  </td>
                  <td className="nowrap" data-label="Последняя сумма">{c.payment.last ? fmtMoney(c.payment.last.amount_minor, c.payment.last.currency) : "нет данных"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="row">
        <button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>Назад</button>
        <button className="btn" disabled={(page + 1) * 100 >= d.total} onClick={() => setPage(page + 1)}>Дальше</button>
      </div>
    </div>
  );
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
const emptyForm = (today: string, months = 1): Form => ({ amount: "", currency: "RUB", paid_on: today, period_from: today, period_to: plusMonthsMinusDay(today, months) ?? today, product_label: "", note: "", tx: null });

function PaymentForm({ card, initial, onDone, onCancel }: { card: FinClientCard; initial: Form; onDone: (tariff?: PaymentTariff) => void; onCancel: () => void }) {
  const api = useApi();
  const [f, setF] = useState<Form>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [similar, setSimilar] = useState<"none" | "found" | "confirmed">("none");
  const [confirmOverlap, setConfirmOverlap] = useState(false);
  const amount = parseRubles(f.amount);
  const overlaps = f.period_from && f.period_to ? overlapping(card.payments, f.period_from, f.period_to) : [];
  const periodBad = !f.period_from || !f.period_to || f.period_to < f.period_from;
  const plan = card.only_plan;
  const price = card.commerce?.price_minor ?? plan?.price_minor;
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
      onDone((await api.addClientPayment(card.id, input)).tariff);
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "similar_project_payment") setSimilar("found");
      else setError(errText(e));
      setBusy(false);
    }
  }
  return (
    <div className="card stack" aria-label="Новая оплата">
      <h3>Внести оплату</h3>
      {plan && (
        <Banner kind="info">
          Тариф «{plan.title}» назначится сам, если оплачен весь срок ({plan.term_months} мес.){plan.price_minor ? ` и сумма ${fmtMoney(plan.price_minor * plan.term_months, "RUB")}` : ""}.
        </Banner>
      )}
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
          <label htmlFor="pay-currency">Валюта</label>
          <input id="pay-currency" className="input" value={f.currency} maxLength={3} autoComplete="off" onChange={(e) => set({ currency: e.target.value })} />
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
        Сверьте поступление с выпиской и проверьте соседние даты. Предупреждение о повторе на другом сайте учитывает только точное совпадение даты, валюты и суммы. Укажите только оплаченные дни. Доступ к работам зависит от периода оплаты. При частичной оплате проверьте дату окончания.
      </p>
      {amount !== null && expected !== null && amount !== expected && (
        <Banner kind="warn">
          Сумма отличается от тарифа за выбранный период. По месячной цене получается {fmtMoney(expected, "RUB")}.
          Проверьте сумму, даты и согласованную скидку. Запись можно сохранить.
        </Banner>
      )}
      <div className="field">
        <label htmlFor="pay-label">Продукт (необязательно)</label>
        <input id="pay-label" className="input" value={f.product_label} maxLength={200} onChange={(e) => set({ product_label: e.target.value })} />
      </div>
      <div className="field">
        <label htmlFor="pay-note">Заметка (необязательно)</label>
        <textarea id="pay-note" className="input" value={f.note} maxLength={2000} onChange={(e) => set({ note: e.target.value })} />
      </div>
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

function PaymentRow({ p, candidates, onChanged, onVoided, onError }: { p: ClientPayment; candidates: FinTx[]; onChanged: () => void; onVoided: (tariff?: PaymentTariff) => void; onError: (t: string) => void }) {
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
      <td className="nowrap">{fmtDay(p.period_from)} – {fmtDay(p.period_to)}</td>
      <td className="nowrap">
        {fmtMoney(p.amount_minor, p.currency)}
        {p.monthly.length > 1 && (
          <details className="xs">
            <summary>по месяцам (справочно)</summary>
            {p.monthly.map((m) => (
              <div key={m.from}>{fmtDay(m.from)} – {fmtDay(m.to)}: {fmtMoney(m.amount_minor, p.currency)}</div>
            ))}
          </details>
        )}
      </td>
      <td className="nowrap">{fmtDay(p.paid_on)}</td>
      <td>
        {p.product_label ?? "—"}
        {p.note && <div className="xs muted">{p.note}</div>}
      </td>
      <td>
        {p.voided_at ? (
          <span className="stack">
            <Badge plain>Аннулирована {fmtDate(p.voided_at)}</Badge>
            <span className="xs muted">{p.void_reason}</span>
          </span>
        ) : (
          <span className="stack">
            <Badge tone={p.link === "ok" ? "ok" : p.link === "mismatch" ? "crit" : undefined}>{LINK_LABEL[p.link]}</Badge>
            {p.transaction && p.link !== "none" && <span className="xs muted">операция {fmtDay(p.transaction.occurred_on)}, {fmtMoney(p.transaction.amount_minor, p.transaction.currency)}</span>}
          </span>
        )}
      </td>
      <td>
        {!p.voided_at && (voiding ? (
          <span className="stack">
            <label className="xs" htmlFor={`void-${p.id}`}>Причина аннулирования (обязательно)</label>
            <input id={`void-${p.id}`} className="input" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
            <span className="row">
              <button className="btn danger sm" disabled={busy || !reason.trim()} onClick={() => void run(async () => onVoided((await api.voidClientPayment(p.id, reason)).tariff))}>
                {busy ? "Аннулируем…" : "Аннулировать"}
              </button>
              <button className="btn ghost sm" disabled={busy} onClick={() => setVoiding(false)}>Отмена</button>
            </span>
          </span>
        ) : (
          <span className="stack">
            <button className="btn sm" onClick={() => { setVoiding(true); setReason(""); }}>Аннулировать</button>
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
  const [form, setForm] = useState<Form | null>(null);
  const [tariff, setTariff] = useState<ReturnType<typeof paymentTariffText>>(null);
  const [status, setStatus] = useState<ClientStatus | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const back = new URLSearchParams(window.location.search).get("from") === "invite"
    ? <Link to={`/admin/clients?invite=${encodeURIComponent(id)}`}>← Вернуться к приглашению</Link>
    : <Link to="/admin/finance/payments">← Все клиенты</Link>;
  if (q.status === "loading") return <div className="stack-lg">{back}<LoadingBlock rows={4} label="Загружаем карточку" /></div>;
  if (q.status === "error") return <div className="stack-lg">{back}<Gatekeeper error={q.error} title="Не удалось загрузить карточку" retry={q.retry} /></div>;
  const c = q.data;
  const reload = () => {
    setForm(null);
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
      <div>
        <h2>{c.name}</h2>
        <p className="muted">{c.site_url ? c.site_url.replace(/^https?:\/\//, "") : "сайт не указан"}</p>
      </div>
      <div className="card stack">
        <div>Статус аккаунта: <StatusBadge status={c.status} /> {c.status_changed_at && <span className="xs muted">изменен {fmtDate(c.status_changed_at)}</span>}</div>
        <div className="xs muted">Статус пока только отметка для учета: доступ клиента к кабинету он не меняет.</div>
        {c.status === "deleted" ? (
          <div className="xs muted">Данные клиента удалены по заявке. Статус не меняется, оплаты хранятся для учета.</div>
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
        <div>Последний заход: {c.last_login_at ? fmtDate(c.last_login_at) : "не входил"}</div>
        <div>Оплата: <StateBadge s={c.payment} /></div>
        {c.commerce?.finance_status === "unissued" && (
          <Banner kind="warn">
            {financeText(c.commerce).label}. Запись об оплате сама по себе не открывает доступ к работе на этом сайте.
          </Banner>
        )}
      </div>
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {tariff && !form && (
        <Banner kind={tariff.ok ? "info" : "warn"}>
          {tariff.text}
          {!tariff.ok && <> <Link to={`/admin/clients/${encodeURIComponent(c.id)}`}>Карточка клиента</Link></>}
        </Banner>
      )}
      {form ? (
        <PaymentForm card={c} initial={form} onDone={(t) => { setTariff(t ? paymentTariffText(t) : null); reload(); }} onCancel={() => setForm(null)} />
      ) : (
        <span className="row">
          <button className="btn primary" onClick={() => setForm(emptyForm(c.today, c.only_plan?.term_months))}>Внести оплату</button>
        </span>
      )}
      {c.candidates.length > 0 && (
        <div className="card stack">
          <h3>Поступления без записи оплаты</h3>
          <p className="xs muted">Операции выписки, отмеченные этим клиентом. Создайте запись оплаты (период) или привяжите к существующей.</p>
          {c.candidates.map((t) => (
            <span key={t.id} className="row">
              {fmtDay(t.occurred_on)}, {fmtMoney(t.amount_minor, t.currency)}
              <button className="btn sm" onClick={() => setForm({ ...emptyForm(c.today, c.only_plan?.term_months), amount: `${Math.floor(t.amount_minor / 100)},${String(t.amount_minor % 100).padStart(2, "0")}`, currency: t.currency, paid_on: t.occurred_on, tx: t })}>
                Создать запись оплаты
              </button>
            </span>
          ))}
        </div>
      )}
      <h3>История оплат</h3>
      {c.payments.length === 0 ? (
        <EmptyState title="Нет данных">Оплат пока не вносили. Это не «просрочено» и не ноль.</EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Период</th>
                <th>Сумма</th>
                <th>Дата оплаты</th>
                <th>Продукт, заметка</th>
                <th>Выписка</th>
                <th>Действия</th>
              </tr>
            </thead>
            <tbody>
              {c.payments.map((p) => (
                <PaymentRow key={p.id} p={p} candidates={c.candidates} onChanged={reload} onVoided={(t) => { const text = voidTariffText(t); if (text) setTariff(text); }} onError={setError} />
              ))}
            </tbody>
          </table>
        </div>
      )}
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
      <Route index element={<List />} />
      <Route path=":id" element={<Card />} />
    </Routes>
  );
}
