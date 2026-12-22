import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type LeadAttribution } from "../api/types";
import { Banner, EmptyState, ErrorState, LoadingBlock, useAsync } from "../ui/kit";
import { SectionClosedNotice } from "./AdminOnly";
import { isReauth, isAdminOnly, isSectionClosed, fmtDateTime } from "./aiKeysModel";
import { fmtDay, paymentErrorText } from "./paymentsModel";
import { REAUTH_TEXT } from "./totpModel";
import { ActionError } from "./Totp";

type Item = LeadAttribution["items"][number];
const reasons: Record<string, string> = {
  confirmed: "Подтверждена связь с оплатой", correction: "Исправлен источник",
  same_day: "Подтвержден порядок событий за один день", withdrawn: "Связь с оплатой снята",
};

function Row({ item, reload }: { item: Item; reload: () => void }) {
  const api = useApi();
  const [picked, pick] = useState(item.selected ?? "");
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const choice = item.candidates.find((c) => c.report_id === picked);
  const remove = choice && picked === item.selected;
  const reason = remove ? "withdrawn" : choice?.same_day ? "same_day" : item.selected ? "correction" : "confirmed";
  const active = item.candidates.find((c) => c.report_id === item.selected);
  async function save() {
    if (!choice || !confirm || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.assignLeadCredit({ payment_id: item.payment_id, report_id: choice.report_id, reason, expected_link: choice.link_version, expected_version: item.version });
      reload();
    } catch (e) {
      if (isSectionClosed(e) || isAdminOnly(e)) return reload();
      setError(e);
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  }
  return <section className="card stack">
    <h3>{item.name}</h3>
    <p>Первая оплата {fmtDay(item.paid_on)}. {active ? "Учтена по заявке " + active.host + " от " + fmtDateTime(active.lead_at) + "." : "Источник не подтвержден."}</p>
    <label className="field">Заявка на аудит
      <select className="input" value={picked} disabled={busy} onChange={(e) => { pick(e.target.value); setConfirm(false); setError(null); }}>
        <option value="">Выберите обращение</option>
        {item.candidates.map((c) => <option key={c.report_id} value={c.report_id}>
          {c.host} · {fmtDateTime(c.lead_at)} · {c.report_id.slice(0, 8)}
        </option>)}
      </select>
    </label>
    {choice && <>
      <label className="row">
        <input type="checkbox" checked={confirm} disabled={busy} onChange={(e) => setConfirm(e.target.checked)} />
        {remove ? "Подтверждаю снятие связи. Платеж остается в учете." :
          choice.same_day ? "Проверил время. Оплата получена после этой заявки в тот же день. Подтверждаю выбор единственного источника." :
          item.selected ? "Проверил ошибку привязки и подтверждаю замену источника." : "Проверил, что эта заявка привела к оплате."}
      </label>
      <button className="btn sm" disabled={!confirm || busy} onClick={() => void save()}>
        {busy ? "Сохраняем…" : remove ? "Снять связь" : item.selected ? "Исправить источник" : "Подтвердить источник"}
      </button>
    </>}
    {error != null && <ActionError onReauthDone={() => setError(null)} error={isReauth(error) ? REAUTH_TEXT : error instanceof ApiRequestError && error.status === 409
      ? "Состав заявок или платежей изменился. Обновите список." : paymentErrorText(error)} />}
    {item.history.length > 0 && <details>
      <summary>История выбора</summary>
      <ul>{item.history.map((e, i) => <li key={i}>{fmtDateTime(e.recorded_at)} · {e.report_id.slice(0, 8)} · {reasons[e.reason]}</li>)}</ul>
    </details>}
  </section>;
}

export default function LeadCredit() {
  const api = useApi();
  const q = useAsync(() => api.listLeadAttribution(), [api]);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем первые оплаты" />;
  if (q.status === "error") return isSectionClosed(q.error) || isAdminOnly(q.error)
    ? <SectionClosedNotice /> : <ErrorState title="Не удалось загрузить первые оплаты" onRetry={q.retry} />;
  const data = q.data;
  if (!data.enabled) return <Banner kind="info">Привязка первых оплат к заявкам пока выключена.</Banner>;
  return <div className="stack">
    <div className="row"><h2>Первые оплаты по заявкам</h2><button className="btn sm" onClick={q.retry}>Обновить</button></div>
    <p>Телефонные заявки за 28 дней, включая сегодня по Москве. Для каждого внешнего проекта учитываем только первую действующую оплату. Суммы от выбора источника не меняются.</p>
    <p>Заявок — {data.total} · Связано с проектами — {data.linked} · Подтверждено первых оплат — {data.credited}</p>
    {data.items.length ? data.items.map((item) => <Row key={item.payment_id + "-" + item.version} item={item} reload={q.retry} />)
      : <EmptyState title="Нет подходящих первых оплат">Проверьте связь заявки с сайтом и дату поступления.</EmptyState>}
  </div>;
}
