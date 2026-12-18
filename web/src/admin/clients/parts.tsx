import type { AdminClient, ClientSourceKey, ClientSourceState, ClientStage, FinClient } from "../../api/types";
import { Badge, fmtDate } from "../../ui/kit";
import { stateText } from "../payments";
import type { PaymentsView } from "./useClientPayments";
import { publishLabel, READY_LABEL, SOURCE, STAGE, STATE } from "./view";

/** Этап подключения аналитики плашкой. Цвет по смыслу: подключена зеленый, остальное нейтральное; клиент с проблемой помечается отдельно. */
export function StageBadge({ stage, ready = false }: { stage: ClientStage; ready?: boolean }) {
  // «Готов к работе» (поручение 18.12, п. 4) итог двух готовностей: аналитика подключена и публикация работает (решение 926)
  if (ready) return <Badge tone="ok">{READY_LABEL}</Badge>;
  return (
    <Badge tone={stage === "analytics_connected" ? "accent" : undefined} plain={stage === "registered" || stage === "site_added"}>
      {STAGE[stage].label}
    </Badge>
  );
}

/** Один источник чипом: значок, короткое имя, полное состояние в подписи для чтения с экрана и подсказке. */
export function SourceChip({ source, state }: { source: ClientSourceKey; state: ClientSourceState }) {
  const s = STATE[state];
  const full = `${SOURCE[source].label}: ${s.label}`;
  return (
    <span className={`cl-chip ${s.tone ?? "plain"}`} title={full} aria-label={full} role="img">
      <span aria-hidden="true">{s.mark}</span>
      <span aria-hidden="true">{SOURCE[source].short}</span>
    </span>
  );
}

export function Sources({ c }: { c: Pick<AdminClient, "sources"> }) {
  return (
    <span className="cl-chips" role="group" aria-label="Источники данных">
      {(Object.keys(SOURCE) as ClientSourceKey[]).map((k) => (
        <SourceChip key={k} source={k} state={c.sources[k]} />
      ))}
    </span>
  );
}

export function PublishBadge({ state, noSite = false }: { state: string | null; noSite?: boolean }) {
  const p = noSite ? { label: "Нет сайта", tone: undefined } : publishLabel(state);
  return <Badge tone={p.tone} plain={!p.tone}>{p.label}</Badge>;
}

/** Тариф и оплата одной ячейкой. Оплата только у админа с разделом «ДДС и финансы»; нет раздела и нет данных называются по-разному. */
export function PlanCell({ c, payments }: { c: Pick<AdminClient, "id" | "plan">; payments: PaymentsView }) {
  const fin: FinClient | undefined = payments.status === "ready" ? payments.byId[c.id] : undefined;
  const pay = fin ? stateText(fin.payment) : null;
  return (
    <span className="stack cl-tight">
      <span>{c.plan ? c.plan.title : <span className="muted">Тариф не назначен</span>}</span>
      {c.plan?.ends_on && (
        <span className="xs muted">
          {c.plan.kind === "trial" ? "Пробный, " : c.plan.kind === "free" ? "Бесплатно, " : ""}до {fmtDate(c.plan.ends_on)}
          {c.plan.days_left !== undefined && (c.plan.days_left > 0 ? `, осталось ${c.plan.days_left} дн.` : ", срок прошел")}
        </span>
      )}
      {payments.status === "off" && <span className="xs muted">Оплата: нужен раздел «ДДС и финансы»</span>}
      {payments.status === "loading" && <span className="xs muted">Оплата загружается</span>}
      {payments.status === "error" && <span className="xs muted">Оплата не загрузилась</span>}
      {payments.status === "ready" && (pay ? <Badge tone={pay.tone} plain={!pay.tone}>{pay.label}</Badge> : <span className="xs muted">Оплата: нет данных</span>)}
    </span>
  );
}
