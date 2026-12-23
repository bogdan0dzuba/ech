import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { HomeResults, PublishConnection } from "../../api/types";
import { Section } from "../../ui/Hint";
import { BlockError, useBlock } from "./block";
import { approveFact, doneFact, nextFact, nowFact, planFact, resultFact, stopReason, type PackageFact } from "./packageNowModel";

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
export function PackageNow({ results, resultsFailed, resultsLoading, waiting, edits, periodLabel, siteOff, connection, support, canDecide }: { results: HomeResults | undefined; resultsFailed: boolean; resultsLoading: boolean; waiting: number | null | "loading"; edits: number | null; periodLabel: string; siteOff: boolean; connection: Pick<PublishConnection, "state" | "publisher"> | null | "loading" | undefined; support: boolean; canDecide: boolean }) {
  const api = useApi();
  const q = useBlock(() => api.getPackage(), [api]);
  // пауза выпуска: маршрут закрыт в режиме поддержки (там паузу не запрашиваем и о ней не судим)
  const pub = useBlock(() => api.getPublishing(), [api], !support);
  const v = q.status === "ready" ? q.data : null;
  const planned = results && !resultsFailed ? results.planned : null;
  const facts: PackageFact[] = [];
  if (v) {
    facts.push(planFact(v));
    const d = doneFact(v);
    // сайт отключен: сейчас ничего не делаем и начало работы не обещаем
    if (d) facts.push(siteOff && !d.progress ? { ...d, note: undefined } : d);
    const n = siteOff ? null : nowFact(v);
    if (n) facts.push(n);
  }
  // пока ответы идут, строки без данных не мигают «нет данных»
  if (q.status !== "loading" && waiting !== "loading" && !resultsLoading) facts.push(approveFact(waiting, edits, canDecide && !siteOff));
  // остановка выпуска из данных Главной, а не из `reasons` пакета: их сервер заполняет только при отставании от графика
  const stop = stopReason({ siteOff, paused: pub.status === "ready" ? pub.data.paused : undefined, connection: connection === "loading" ? undefined : connection ?? undefined, reasons: v?.reasons });
  const unknown: string[] = [];
  if (pub.status === "error" || pub.status === "off") unknown.push("пауза выпуска");
  if (connection === null) unknown.push("подключение публикации");
  if (q.status !== "loading" && pub.status !== "loading" && connection !== "loading" && (results || resultsFailed)) facts.push(nextFact(planned, results?.today ?? "", stop, unknown));
  if (results || resultsFailed) facts.push(resultFact(results, periodLabel, siteOff));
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
