import type { AdminClient, ClientSourceDetail, ClientSourceKey, ClientSourceState, ClientStage, FinClient } from "../../api/types";
import { Badge, fmtDate } from "../../ui/kit";
import { fmtDateTime } from "../aiKeysModel";
import { stateText } from "../paymentsModel";
import { todayMsk } from "../ServicePackage";
import type { PaymentsView } from "./useClientPayments";
import { checkedText, publishLabel, READY_LABEL, reasonText, SOURCE, sourceAdvice, sourceLook, STAGE } from "./view";

/** Этап подключения аналитики плашкой. Цвет по смыслу: подключена зеленый, остальное нейтральное; клиент с проблемой помечается отдельно. */
export function StageBadge({ stage, ready = false }: { stage: ClientStage; ready?: boolean }) {
  // ready означает готовность аналитики и канала, без подтверждения выхода статей.
  if (ready) return <Badge tone="ok">{READY_LABEL}</Badge>;
  return (
    <Badge tone={stage === "analytics_connected" ? "accent" : undefined} plain={stage === "registered" || stage === "site_added"}>
      {STAGE[stage].label}
    </Badge>
  );
}

/** Причина, дата последней проверки и что делать. */
export function sourceLines(source: ClientSourceKey, state: ClientSourceState, d: ClientSourceDetail): { title: string; reason: string | null; checked: string; advice: string } {
  return {
    title: `${SOURCE[source].label}: ${sourceLook(source, state, d).label}`,
    reason: state === "ok" ? null : reasonText(d.reason),
    checked: checkedText(d, fmtDateTime),
    advice: sourceAdvice(source, state, d),
  };
}

export function PublishBadge({ state, noSite = false }: { state: string | null; noSite?: boolean }) {
  const p = noSite ? { label: "Нет сайта", tone: undefined } : publishLabel(state);
  return <Badge tone={p.tone} plain={!p.tone}>{p.label}</Badge>;
}

/** Тариф и оплата в карточке. Оплата только у админа с разделом «ДДС и финансы»; без раздела об оплате молчим (Issue #1206). */
export function PlanCell({ c, payments }: { c: Pick<AdminClient, "id" | "plan">; payments: PaymentsView }) {
  const fin: FinClient | undefined = payments.status === "ready" ? payments.byId[c.id] : undefined;
  const pay = fin ? stateText(fin.payment, fin.commerce) : null;
  const plan = c.plan;
  return (
    <span className="stack cl-tight">
      <span>{plan ? plan.title : <span className="muted">Тариф не назначен</span>}</span>
      {plan?.awaits_first_article ? <span className="xs muted">Срок начнется с первой статьи{plan.started_on && plan.started_on > todayMsk() ? `, не раньше ${fmtDate(plan.started_on)}` : ""}</span> : plan?.ends_on && (
        <span className="xs muted">
          {plan.kind === "trial" ? "Пробный, " : plan.kind === "free" ? "Бесплатно, " : ""}до {fmtDate(plan.ends_on)}
          {plan.days_left !== undefined && (plan.days_left > 0 ? `, осталось ${plan.days_left} дн.` : ", срок прошел")}
        </span>
      )}
      {payments.status === "loading" && <span className="xs muted">Оплата загружается</span>}
      {payments.status === "error" && <span className="xs muted">Оплата не загрузилась</span>}
      {/* тарифа нет и платежей нет: «Нет данных» рядом с «Тариф не назначен» ничего не добавляет */}
      {payments.status === "ready" && (plan || (pay && pay.tone)) && (pay ? <Badge tone={pay.tone} plain={!pay.tone}>{pay.label}</Badge> : <span className="xs muted">Оплата: нет данных</span>)}
    </span>
  );
}
