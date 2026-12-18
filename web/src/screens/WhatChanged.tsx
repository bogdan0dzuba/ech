import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { InsightChange, Insights, MetricPeriod } from "../api/types";
import { errorText } from "../errors";
import { ErrorState, LoadingBlock, useAsync } from "../ui/kit";

type System = "all" | "yandex" | "google";

/** Сколько заметных изменений показывать строками; остальные («без заметных», «мало данных») одной строкой ниже. */
const MAX_LINES = 3;

const MARK: Record<InsightChange["trend"], { sign: string; cls: string; label: string }> = {
  up: { sign: "↑", cls: "wc-up", label: "рост" },
  down: { sign: "↓", cls: "wc-down", label: "снижение" },
  flat: { sign: "–", cls: "wc-flat", label: "без заметных изменений" },
  small_base: { sign: "–", cls: "wc-flat", label: "мало данных для процента" },
};

const notable = (c: InsightChange) => c.trend === "up" || c.trend === "down";

/** Что показать при выбранной системе: Яндекс и Google не смешиваем, «Все системы» показывает оба. */
export function forSystem(body: Insights, system: System): Insights {
  if (system === "all") return body;
  return {
    ...body,
    changes: body.changes.filter((c) => c.system === system),
    not_compared: body.not_compared.filter((m) => m.system === system),
    actions: body.actions.filter((a) => a.system === system),
  };
}

export function WhatChangedBody({ data }: { data: Insights }) {
  const lines = data.changes.filter(notable).slice(0, MAX_LINES);
  const rest = data.changes.filter((c) => !lines.includes(c));
  return (
    <div className="wc-grid">
      <div className="stack" style={{ gap: 8 }}>
        <h3 className="wc-h">Что изменилось</h3>
        {lines.length === 0 && rest.length === 0 && (
          <p className="small">Сравнивать пока нечего: за этот период нет полных чисел ни у одного источника.</p>
        )}
        {lines.length > 0 && (
          <ul className="wc-list">
            {lines.map((c) => (
              <li key={`${c.code}-${c.source}-${c.metric}`} data-trend={c.trend}>
                <span className={`wc-mark ${MARK[c.trend].cls}`} aria-label={MARK[c.trend].label}>{MARK[c.trend].sign}</span>
                <span>{c.text}</span>
              </li>
            ))}
          </ul>
        )}
        {lines.length === 0 && rest.length > 0 && <p className="small">Заметных изменений нет.</p>}
        {rest.length > 0 && (
          <details className="small muted" data-role="rest">
            <summary>Остальное без заметных изменений ({rest.length})</summary>
            <ul className="wc-list">
              {rest.map((c) => <li key={`${c.code}-${c.source}-${c.metric}`} data-trend={c.trend}><span>{c.text}</span></li>)}
            </ul>
          </details>
        )}
        {data.not_compared.length > 0 && (
          <p className="small muted" data-role="not-compared">
            Не сравнивали: {data.not_compared.map((m) => `${m.title} (${m.text})`).join("; ")}.
          </p>
        )}
        {data.context?.text && <p className="small muted" data-role="context">{data.context.text}</p>}
      </div>
      <div className="stack" style={{ gap: 8 }}>
        <h3 className="wc-h">Что делать</h3>
        {data.actions.length > 0 ? (
          <ol className="wc-list wc-actions">
            {data.actions.map((a) => (
              <li key={`${a.code}-${a.system}`} data-kind={a.kind}>
                <span className="wc-kind">{a.kind === "client" ? "Нужно от вас" : "Проверить"}</span>
                <span>{a.text}{a.link && a.link_text && <> <Link to={a.link}>{a.link_text}</Link></>}</span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="small">{data.nothing_to_do ? "Ничего делать не нужно: по собранным числам поводов нет." : "Пока нечего предложить: сначала нужны числа за полный период."}</p>
        )}
        {data.actions_more > 0 && <p className="small muted">И еще {data.actions_more}.</p>}
      </div>
    </div>
  );
}

/** Блок «Что изменилось и что делать» (docs/WHAT-CHANGED.md, решение 871): те же числа и тот же период, что плитки «Обзора». */
export function WhatChanged({ period, system }: { period: MetricPeriod; system: System }) {
  const api = useApi();
  const q = useAsync(() => api.getInsights(period), [api, period]);
  return (
    <section className="card stack wc" aria-label="Что изменилось и что делать">
      {q.status === "loading" && <LoadingBlock rows={3} label="Загружаем выводы" />}
      {q.status === "error" && <ErrorState title="Не удалось загрузить выводы" hint={errorText(q.error)} onRetry={q.retry} />}
      {q.status === "ready" && (
        <>
          <WhatChangedBody data={forSystem(q.data, system)} />
          <p className="small muted">Сравнение {q.data.caption}. Только наблюдения по числам: причины не угадываем, позиции и трафик не обещаем.</p>
        </>
      )}
    </section>
  );
}
