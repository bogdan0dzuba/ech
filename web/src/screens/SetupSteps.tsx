import type { ReactNode } from "react";
import { Badge } from "../ui/kit";

export type StepTone = "ok" | "warn" | "crit";

/**
 * Заголовок шага инструкции «как в панели» (Issue #669, #670): номер, что сделать, справа состояние шага, если оно известно.
 * Состояние без данных не показываем вовсе: «нет данных» не выдается за «не сделано».
 */
export function StepHead({ n, children, state }: { n: number; children: ReactNode; state?: { label: string; tone?: StepTone } | null }) {
  return (
    <div className="step-head">
      <span className="step-num" aria-hidden="true">
        {n}
      </span>
      <b className="grow">{children}</b>
      {state && (
        <Badge tone={state.tone} plain={!state.tone}>
          {state.label}
        </Badge>
      )}
    </div>
  );
}
