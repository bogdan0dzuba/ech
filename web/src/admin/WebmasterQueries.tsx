import { useState } from "react";
import { useApi } from "../api/context";
import { Badge, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import type { WebmasterCandidates } from "../api/types";

const SHOWN = 50;

function Candidates({ c, period }: { c: WebmasterCandidates; period: string }) {
  return (
    <div className="stack" data-testid="webmaster-candidates">
      <h4>Кандидаты тем из запросов Яндекса</h4>
      {c.status === "no_data" ? (
        <p className="small">Нет данных: {c.reason_text ?? "отбор не сделан"}.</p>
      ) : c.items.length === 0 ? (
        <p className="small">
          Подходящих запросов нет: нужны запросы до {c.max_words} слов, от {c.min_shows} показов и средняя позиция{" "}
          {c.bands.map((b) => `${b.from}-${b.to}`).join(" или ")}, которых еще нет в наборе тем.
        </p>
      ) : (
        <table className="table small">
          <thead>
            <tr>
              <th>Запрос</th>
              <th>Где сайт сейчас</th>
              <th>Показы</th>
              <th>Клики</th>
              <th>Позиция</th>
            </tr>
          </thead>
          <tbody>
            {c.items.map((i) => (
              <tr key={i.query}>
                <td>
                  {i.query}
                  {i.queries > 1 ? <span className="muted"> и еще {i.queries - 1} похожих</span> : null}
                </td>
                <td>{c.bands.find((b) => b.band === i.band)?.text ?? i.band}</td>
                <td>{i.shows}</td>
                <td>{i.clicks ?? "нет данных"}</td>
                <td>{i.position}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="small muted">
        Отбор по запросам за {period}: до {c.per_band} тем на полосу, не больше {c.total}; показы похожих запросов сложены, позиция средняя по показам. Запросы, чьи темы уже в наборе или отклонены, не показываются. Только для просмотра сотрудником: по сайтам клиентов не добавляйте кандидата в набор тем ни дословно, ни своей формулировкой с тем же ключом темы, не переносите текст запросов и числа в чаты и задания исполнителям; тему берите из анкеты, страниц сайта и спроса Вордстата.
      </p>
    </div>
  );
}

/** Популярные запросы Яндекс Вебмастера клиента (Issue #679): только просмотр сотрудником на экране «Набор тем».
 * Числа «нет данных» не превращаются в ноль; автору тем уходят запросы только двух наших сайтов (queries_export.py). */
export default function WebmasterQueries({ clientId }: { clientId: string }) {
  const api = useApi();
  const q = useAsync(() => api.getClientWebmasterQueries(clientId), [api, clientId]);
  const [all, setAll] = useState(false);
  if (q.status === "loading") return <LoadingBlock rows={1} label="Загружаем запросы Яндекса" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить запросы Яндекса" hint={aiKeyErrorText(q.error)} onRetry={q.retry} />;
  const v = q.data;
  const rows = all ? v.rows : v.rows.slice(0, SHOWN);
  const period = v.period_from && v.period_to ? `${v.period_from} — ${v.period_to}` : "период не указан";
  return (
    <details className="stack" data-testid="webmaster-queries">
      <summary>
        Запросы Яндекса по сайту клиента{" "}
        {v.rows.length > 0 ? <Badge tone="ok">{v.rows.length}</Badge> : <Badge tone="warn">нет данных</Badge>}
      </summary>
      <p className="small muted">
        Популярные запросы Вебмастера: показы, клики и средняя позиция за {period}
        {v.fetched_at ? `, получено ${fmtDate(v.fetched_at)}` : ""}. Темы с такими запросами получают в стратегии отметку «есть показы в Яндексе» (или «уже на первой странице»: тогда новая статья идет на проверку). Автору тем запросы передаются сами и только по двум нашим сайтам, Лида и Echo AI. По остальным клиентам не переносите текст запросов и их числа в набор тем, спрос, чаты и задания исполнителям: передавать их может только система и только без данных клиента.
      </p>
      <Candidates c={v.candidates} period={period} />
      {v.reason_text && <p className="small">Нет данных: {v.reason_text}.</p>}
      {v.stale && <p className="small">Снимок старше 7 дней: сбор, похоже, остановлен.</p>}
      {v.dropped_pii > 0 && <p className="small muted">Не сохранено запросов, похожих на персональные данные: {v.dropped_pii}.</p>}
      {rows.length > 0 && (
        <table className="table small">
          <thead>
            <tr>
              <th>Запрос</th>
              <th>Показы</th>
              <th>Клики</th>
              <th>Позиция</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.query}>
                <td>{r.query}</td>
                <td>{r.shows}</td>
                <td>{r.clicks ?? "нет данных"}</td>
                <td>{r.position ?? "нет данных"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!all && v.rows.length > SHOWN && (
        <button className="btn ghost sm" onClick={() => setAll(true)}>
          Показать все ({v.rows.length})
        </button>
      )}
      {v.total !== null && v.total > v.rows.length && <p className="small muted">Всего запросов у Яндекса: {v.total}; сохраняем до 500 с наибольшим числом показов.</p>}
    </details>
  );
}
