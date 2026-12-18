import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { HomeResults } from "../../api/types";
import { Section } from "../../ui/Hint";
import { BlockError, useBlock } from "./block";
import { approveFact, doneFact, nextFact, nowFact, planFact, resultFact, type PackageFact } from "./packageNow";

function Fact({ f }: { f: PackageFact }) {
  return (
    <div className="hm-pack-item" data-fact={f.id}>
      <dt className="hm-pack-label">{f.label}</dt>
      <dd className="hm-pack-body">
        <span className={f.muted ? "hm-pack-val hm-pack-muted" : "hm-pack-val"}>{f.value}</span>
        {f.progress && f.progress.total > 0 && (
          <span
            className="hm-pack-bar"
            role="progressbar"
            aria-label="Вышло статей из пакета"
            aria-valuemin={0}
            aria-valuemax={f.progress.total}
            aria-valuenow={f.progress.done}
            aria-valuetext={`Вышло ${f.progress.done} из ${f.progress.total}`}
          >
            <span className="hm-pack-bar-fill" style={{ width: `${Math.round((f.progress.done / f.progress.total) * 100)}%` }} />
          </span>
        )}
        {f.note && <span className="hm-pack-note">{f.note}</span>}
        {f.link && (
          <Link className="small hm-pack-link" to={f.link.to}>
            {f.link.text}
          </Link>
        )}
      </dd>
    </div>
  );
}

/**
 * «Ваш пакет и ход работы»: главный ответ Главной за 10 секунд. За что платит клиент, что вышло, что делаем сейчас,
 * что ждет его согласия, когда следующая публикация, какой результат. Данные пакета и сводки; сбой пакета не ломает
 * экран (строки сводки остаются), нет данных не ноль.
 */
export function PackageNow({ results, resultsFailed, resultsLoading, waiting, edits, periodLabel }: { results: HomeResults | undefined; resultsFailed: boolean; resultsLoading: boolean; waiting: number | null | "loading"; edits: number | null; periodLabel: string }) {
  const api = useApi();
  const q = useBlock(() => api.getPackage(), [api]);
  const v = q.status === "ready" ? q.data : null;
  const planned = results && !resultsFailed ? results.planned : null;
  const facts: PackageFact[] = [];
  if (v) {
    facts.push(planFact(v));
    const d = doneFact(v);
    if (d) facts.push(d);
    const n = nowFact(v);
    if (n) facts.push(n);
  }
  // пока ответы идут, строки без данных не мигают «нет данных»
  if (q.status !== "loading" && waiting !== "loading" && !resultsLoading) facts.push(approveFact(waiting, edits));
  if (q.status !== "loading" && (results || resultsFailed)) facts.push(nextFact(v, planned, results?.today ?? ""));
  if (results || resultsFailed) facts.push(resultFact(results, periodLabel));
  return (
    <Section title="Ваш пакет и ход работы" className="hm-pack-sec">
      {q.status === "error" && <BlockError onRetry={q.retry} what="не удалось загрузить пакет" />}
      {q.status === "loading" && !v ? (
        <p className="small muted" role="status" aria-busy="true">
          Загружаем пакет…
        </p>
      ) : (
        <dl className="hm-pack" data-testid="package-now">
          {facts.map((f) => (
            <Fact key={f.id} f={f} />
          ))}
        </dl>
      )}
    </Section>
  );
}
