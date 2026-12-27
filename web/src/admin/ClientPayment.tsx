import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { Badge, useAsync } from "../ui/kit";
import { payBadge, paymentErrorText } from "./paymentsModel";
import Receipts from "./Receipts";
import "../styles/finance.css";

/**
 * Оплата в окне тарифа (решение __PR__): оплачено ли и какой платеж с расчетного счета от этого клиента. Привязывает та же форма и тот же
 * маршрут, что в «Поступлениях». Состояние оплаты и ввод вручную только у «ДДС и финансы».
 * version: тариф сменили, период и цена в форме уже другие. onManual: форма оплаты стоит на этой же странице.
 */
export default function ClientPayment({ clientId, version, onPaid, onManual }: { clientId: string; version: string; onPaid?: () => void; onManual?: () => void }) {
  const api = useApi(), finance = hasSection(useMe(), "finance");
  const [paid, setPaid] = useState(0);
  const q = useAsync(() => (finance ? api.getPaymentClient(clientId) : Promise.resolve(null)), [api, clientId, finance, version, paid]);
  const card = q.status === "ready" ? q.data : null;
  const state = card && payBadge(card);
  // «Поступления» без «Финансов» состояния не видят: знают только об отметке, сделанной здесь
  const settled = finance ? state?.tone === "ok" : paid > 0;
  const page = `/admin/finance/payments/${encodeURIComponent(clientId)}`;
  return (
    <section className="stack pkg-pay" aria-label="Оплата">
      <div className="row"><h3>Оплата</h3>{state && <Badge tone={state.tone} plain={!state.tone}>{state.label}</Badge>}{state?.note && <span className="small muted">{state.note}</span>}</div>
      {q.status === "error" && <p className="small crit">Оплачено ли сейчас, узнать не удалось: {paymentErrorText(q.error)} <button type="button" className="btn ghost sm" onClick={q.retry}>Повторить</button></p>}
      {card && card.candidates.length > 0 && <p className="small">Есть его платежи без оплаченного периода: {card.candidates.length}. <Link to={page}>Указать период</Link></p>}
      <Receipts only={clientId} settled={settled} version={version} onChanged={() => { setPaid((n) => n + 1); onPaid?.(); }} />
      {finance && <p className="small muted">Платежа нет в списке? {onManual ? <button type="button" className="btn ghost sm" onClick={onManual}>Внести вручную</button> : <Link to={`${page}?pay=1`}>Внести вручную</Link>}</p>}
    </section>
  );
}
