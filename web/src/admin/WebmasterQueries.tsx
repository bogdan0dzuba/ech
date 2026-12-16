import { useState } from "react";
import { useApi } from "../api/context";
import { Badge, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeys";

const SHOWN = 50;

/** Популярные запросы Яндекс Вебмастера клиента (Issue #679): только просмотр сотрудником на экране «Набор тем».
 * Числа «нет данных» не превращаются в ноль; выгрузки наружу нет (решение владельца и юриста). */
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
        {v.fetched_at ? `, получено ${fmtDate(v.fetched_at)}` : ""}. Темы с такими запросами получают в стратегии отметку «есть показы в Яндексе» (или «уже на первой странице»: тогда новая статья идет на проверку). Только для просмотра: наружу (ech-content, тред на подписке) запросы не выгружаются. Не переносите текст запросов и их числа в набор тем, спрос, чаты и задания исполнителям: до решения владельца и юриста это запрещено.
      </p>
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
