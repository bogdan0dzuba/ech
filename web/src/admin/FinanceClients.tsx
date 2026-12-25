import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { FinanceStatus, FinClient, FinClientList } from "../api/types";
import { Badge, EmptyState, ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { SiteTags } from "../ui/SiteTags";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { isAdminOnly, isSectionClosed } from "./aiKeysModel";
import { financeText, fmtDay, fmtRub, paymentErrorText, stateText } from "./paymentsModel";
import ServicePackagePanel from "./ServicePackage";

import "../styles/finance.css";

// Первый экран «Финансов»: кто на каком тарифе и оплачено ли. Счета, сверка и отчеты лежат на вкладке «Еще».

const PAGE = 100;

export const hostOf = (c: Pick<FinClient, "site_url">) => c.site_url?.replace(/^https?:\/\//, "").replace(/\/$/, "") || null;

/** Одна метка оплаты. Без тарифа или без ответа по договору говорит сам оплаченный период. */
export function payBadge(c: Pick<FinClient, "payment" | "commerce">): { label: string; tone?: "ok" | "warn" | "crit"; note?: string } {
  const f = c.commerce;
  if (!f || f.finance_status === "no_tariff") {
    return c.payment.state === "no_data" ? { label: f ? "Оплат нет" : "Нет данных" } : stateText(c.payment, f);
  }
  const t = financeText(f);
  // доступ к новому домену не выдан, но деньги уже пришли: оплаченный период не теряем
  if (f.finance_status === "unissued") return { ...t, note: c.payment.state === "no_data" ? undefined : stateText(c.payment, f).label };
  const due = f.finance_status === "overdue" || f.finance_status === "awaiting_payment" ? f.next_payment_on : null;
  return { label: t.label, tone: t.tone, note: t.beyond ?? (due ? `Платеж с ${fmtDay(due)}` : undefined) };
}

export function TariffLine({ c }: { c: Pick<FinClient, "plan" | "commerce"> }) {
  if (c.plan === undefined) return <span className="muted">Нет данных</span>;
  if (!c.plan) return <span className="muted">Тариф не назначен</span>;
  const { kind, title, ends_on, awaits_first_article } = c.plan;
  const price = c.commerce?.price_minor ?? null;
  const parts = [
    kind === "free" ? "бесплатно" : kind === "trial" ? "пробный" : price === null ? "цена не задана" : `${fmtRub(price)} в месяц`,
    awaits_first_article ? "срок с первой статьи" : ends_on ? `до ${fmtDay(ends_on)}` : null,
  ];
  return <span className="fin-tariff"><b>{title}</b><span className="small muted">{parts.filter(Boolean).join(", ")}</span></span>;
}

/** Сначала те, с кем надо что-то сделать. Внутри группы порядок сервера. */
const ORDER: FinanceStatus[] = ["overdue", "awaiting_payment", "expiring", "no_tariff", "unissued", "paid", "ended", "free"];
const rank = (c: FinClient) => (c.commerce ? ORDER.indexOf(c.commerce.finance_status) : ORDER.length);
/** Кому предлагаем внести оплату прямо из списка; остальным она доступна в строке клиента. */
const PAYS: FinanceStatus[] = ["overdue", "awaiting_payment", "expiring", "paid"];

function Row({ c, onChanged }: { c: FinClient; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const host = hostOf(c);
  const to = `/admin/finance/payments/${encodeURIComponent(c.id)}`;
  const pay = payBadge(c);
  const status = c.commerce?.finance_status;
  return <>
    <tr>
      <td className="card-title" data-label="Клиент">
        <Link to={to} className="fin-name">{host ?? c.name}</Link>
        {host && host !== c.name && <div className="small muted">{c.name}</div>}
        <SiteTags test={c.test} internal={c.internal} />
      </td>
      <td data-label="Тариф">
        <span className="fin-cell">
          <TariffLine c={c} />
          <button type="button" className="btn sm ghost fin-edit" aria-expanded={open} aria-label={`${c.plan ? "Изменить" : "Назначить"} тариф ${host ?? c.name}`} onClick={() => setOpen((x) => !x)}>{c.plan ? "Изменить" : "Назначить"}</button>
        </span>
      </td>
      <td data-label="Оплата">
        {pay.tone ? <Badge tone={pay.tone}>{pay.label}</Badge> : <Badge plain>{pay.label}</Badge>}
        {pay.note && <div className="small muted">{pay.note}</div>}
      </td>
      <td data-label="Действие" className="fin-act">
        {status && PAYS.includes(status)
          ? <Link className={`btn sm${status === "paid" ? "" : " primary"}`} to={`${to}?pay=1`} aria-label={`Внести оплату ${host ?? c.name}`}>Внести оплату</Link>
          : <Link className="btn sm ghost" to={to} aria-label={`История оплат ${host ?? c.name}`}>История</Link>}
      </td>
    </tr>
    {open && <tr className="fin-panel"><td colSpan={4} data-label="Тариф клиента"><ServicePackagePanel clientId={c.id} name={host ?? c.name} onClose={() => { setOpen(false); onChanged(); }} /></td></tr>}
  </>;
}

function Table({ items, label, onChanged }: { items: FinClient[]; label: string; onChanged: () => void }) {
  return (
    <div className="table-wrap cards-sm">
      <table className="t t-cards" aria-label={label}>
        <thead><tr><th>Клиент</th><th>Тариф</th><th>Оплата</th><th><span className="sr-only">Действие</span></th></tr></thead>
        <tbody>{items.map((c) => <Row key={c.id} c={c} onChanged={onChanged} />)}</tbody>
      </table>
    </div>
  );
}

function Totals({ d }: { d: FinClientList }) {
  const s = d.commerce;
  if (!s) return null;
  const b = s.business;
  const tiles: [string, string, string | null][] = [
    ["В месяц по тарифам", s.paying > 0 && s.price_missing === s.paying ? "нет данных" : fmtRub(s.mrr_minor), s.price_missing > 0 ? `Без цены: ${s.price_missing}` : null],
    ["Оплатили в этом месяце", !b ? "нет данных" : b.marked_count === 0 ? "пока нет" : b.marked_minor === null ? "нет данных" : fmtRub(b.marked_minor), null],
    ["Ждем за 30 дней", b && b.expected_missing > 0 && !s.expected_30d_minor ? "нет данных" : fmtRub(s.expected_30d_minor), b && b.expected_missing > 0 ? `Без цены: ${b.expected_missing}` : null],
  ];
  return (
    <div className="kpi-grid" role="group" aria-label="Деньги коротко">
      {tiles.map(([label, value, foot]) => (
        <div className="kpi" key={label}><span className="kpi-label">{label}</span><span className="kpi-val">{value}</span>{foot && <span className="kpi-warn">{foot}</span>}</div>
      ))}
    </div>
  );
}

export default function FinanceClients() {
  const api = useApi();
  const [page, setPage] = useState(0);
  const q = useAsync(() => api.listPaymentClients(page * PAGE), [api, page]);
  const head = <PageHead title="Оплаты" />;
  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем клиентов" /></div>;
  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    return <div className="stack-lg">{head}<ErrorState title="Не удалось загрузить оплаты" hint={paymentErrorText(q.error)} onRetry={q.retry} /></div>;
  }
  const d = q.data;
  const sorted = [...d.items].sort((a, b) => rank(a) - rank(b));
  const clients = sorted.filter((c) => !c.test && !c.internal);
  const own = sorted.filter((c) => c.test || c.internal);
  return (
    <div className="stack-lg">
      {head}
      <Totals d={d} />
      {clients.length > 0 ? <Table items={clients} label="Клиенты" onChanged={q.reload} />
        : <EmptyState title={page > 0 ? "На этой странице клиентов нет" : "Клиентов пока нет"} />}
      {own.length > 0 && (
        <details className="fin-own">
          <summary>Наши и тестовые сайты: {own.length}</summary>
          <Table items={own} label="Наши и тестовые сайты" onChanged={q.reload} />
        </details>
      )}
      {d.total > PAGE && (
        <div className="row">
          <button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>Назад</button>
          <button className="btn" disabled={(page + 1) * PAGE >= d.total} onClick={() => setPage(page + 1)}>Дальше</button>
        </div>
      )}
    </div>
  );
}
