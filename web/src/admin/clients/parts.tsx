import type { AdminClient, ClientSourceKey, ClientSourceState, ClientStage, FinClient } from "../../api/types";
import { Badge } from "../../ui/kit";
import { stateText } from "../payments";
import type { PaymentsView } from "./useClientPayments";
import { publishLabel, SOURCE, STAGE, STATE } from "./view";

/** Этап подключения плашкой. Цвет по смыслу: готов зеленый, остальное нейтральное; клиент с проблемой помечается отдельно. */
export function StageBadge({ stage }: { stage: ClientStage }) {
  return (
    <Badge tone={stage === "ready" ? "ok" : stage === "analytics_connected" ? "accent" : undefined} plain={stage === "registered" || stage === "site_added"}>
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

export function PublishBadge({ state }: { state: string | null }) {
  const p = publishLabel(state);
  return <Badge tone={p.tone} plain={!p.tone}>{p.label}</Badge>;
}

/** Тариф и оплата одной ячейкой. Оплата только у админа с разделом «ДДС и финансы»; нет раздела и нет данных называются по-разному. */
export function PlanCell({ c, payments }: { c: Pick<AdminClient, "id" | "plan">; payments: PaymentsView }) {
  const fin: FinClient | undefined = payments.status === "ready" ? payments.byId[c.id] : undefined;
  const pay = fin ? stateText(fin.payment) : null;
  return (
    <span className="stack cl-tight">
      <span>{c.plan ? c.plan.title : <span className="muted">Тариф не назначен</span>}</span>
      {payments.status === "off" && <span className="xs muted">Оплата: нужен раздел «ДДС и финансы»</span>}
      {payments.status === "loading" && <span className="xs muted">Оплата загружается</span>}
      {payments.status === "error" && <span className="xs muted">Оплата не загрузилась</span>}
      {payments.status === "ready" && (pay ? <Badge tone={pay.tone} plain={!pay.tone}>{pay.label}</Badge> : <span className="xs muted">Оплата: нет данных</span>)}
    </span>
  );
}
