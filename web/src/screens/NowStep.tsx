import { Link } from "react-router-dom";
import type { NextStep } from "./nextStep";

/** Верх «Подключений» сотрудника: одно дело на сейчас и одна кнопка (Issue #1206, замечание 24). */
export function NowStep({ next }: { next: Extract<NextStep, { status: "ready" }> }) {
  const { step, mine, group } = next;
  return (
    <section className="card cx-now" aria-labelledby="now-h" data-next-step={next.code}>
      <div className="stack" style={{ gap: 4 }}>
        <h2 id="now-h" className="small muted">{group === "stopped" ? "Работы остановлены" : !mine ? "Сейчас от вас ничего не нужно" : step.action ? "Что сделать сейчас" : "Что мешает сейчас"}</h2>
        <p className="cx-now-text">{step.text}</p>
      </div>
      {step.action && (
        <Link className={mine ? "btn primary" : "btn"} to={step.action.to}>
          {step.action.label}
        </Link>
      )}
    </section>
  );
}
