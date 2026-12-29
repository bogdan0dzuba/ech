import { useState, type ReactNode } from "react";
import { useApi } from "../api/context";
import type { WebmasterDetails, WmKind, WmPage } from "../api/webmasterDetails";
import { Badge, Banner, ErrorState, fmtDate, useAsync } from "../ui/kit";

const SHOWN = 10;
const WRAP = { overflowWrap: "anywhere" } as const;
const LIST = { listStyle: "none", padding: 0, margin: 0 } as const;

const SEVERITY: Record<string, { label: string; tone?: "crit" | "warn" }> = {
  FATAL: { label: "Фатальная", tone: "crit" },
  CRITICAL: { label: "Критичная", tone: "crit" },
  POSSIBLE_PROBLEM: { label: "Возможная", tone: "warn" },
  RECOMMENDATION: { label: "Рекомендация" },
};

function failure(code: string | null): string {
  if (code === "token_rejected") return "Яндекс не принял доступ: подключение Яндекса у клиента нужно обновить.";
  if (code === "forbidden") return "Яндекс не дал право читать эти данные.";
  if (code === "rate_limited" || code === "quota_exceeded") return "Яндекс ограничил число запросов.";
  if (code === "not_found") return "Яндекс не нашел сайт в Вебмастере.";
  if (code === "wm_not_loaded" || code === "wm_not_indexed") return "Яндекс еще не загрузил данные сайта.";
  return "Яндекс не ответил или ответил непонятно.";
}

/** Одна часть ответа: откуда числа и можно ли им верить. Без данных пишется «нет данных», а не пустой список. */
function Part<T>({ kind, children }: { kind: WmKind<T>; children: (data: T) => ReactNode }) {
  if (kind.status === "no_data") return <p className="small muted">Нет данных: еще не получали.</p>;
  if (!kind.data) return <p className="small muted">Нет данных. {failure(kind.error)} Последняя попытка {fmtDate(kind.attempted_at)}.</p>;
  return (
    <>
      {kind.status === "error" && <Banner kind="warn">Последнее чтение {fmtDate(kind.attempted_at)} не удалось. {failure(kind.error)} Ниже данные от {fmtDate(kind.fetched_at)}.</Banner>}
      {kind.stale_reason === "other_host" && <Banner kind="warn">Данные относятся не к нынешнему сайту в Вебмастере.</Banner>}
      {children(kind.data)}
      <p className="xs muted">
        Данные Яндекса от {fmtDate(kind.fetched_at)}{kind.stale_reason === "old" ? ", старше 7 дней" : ""}{kind.truncated ? ". Прочитано не все, что есть у Яндекса" : ""}.
      </p>
    </>
  );
}

function Rows<T>({ rows, keyOf, children }: { rows: T[]; keyOf: (row: T, i: number) => string; children: (row: T) => ReactNode }) {
  const [all, setAll] = useState(false);
  return (
    <>
      <ul className="stack" style={LIST}>{(all ? rows : rows.slice(0, SHOWN)).map((r, i) => <li key={keyOf(r, i)} style={WRAP}>{children(r)}</li>)}</ul>
      {!all && rows.length > SHOWN && <button className="btn sm" onClick={() => setAll(true)}>Показать все: {rows.length}</button>}
    </>
  );
}

const Out = ({ url }: { url: string }) => <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>;

/** Исключенные: последнее известное событие адреса «удален из поиска». */
const excluded = (rows: WmPage[]) => rows.filter((r) => r.event === "REMOVED_FROM_SEARCH");

function counted<T>(kind: WmKind<T>, n: (data: T) => number): string {
  return kind.data ? `: ${n(kind.data)}` : ": нет данных";
}

function Body({ d }: { d: WebmasterDetails }) {
  const parts = [d.problems, d.pages, d.links, d.history];
  if (parts.every((p) => p.status === "no_data")) {
    return <p className="small muted" role="status">Нет данных. {d.host_id ? "Яндекс Вебмастер подключен, первый сбор еще не прошел." : "Сайт в Яндекс Вебмастере у клиента не подключен."}</p>;
  }
  const last = d.history.data?.points.at(-1);
  return (
    <>
      <div className="stack">
        <h4>Проблемы сайта{counted(d.problems, (x) => x.items.filter((p) => p.state === "PRESENT").length)}</h4>
        <Part kind={d.problems}>
          {({ items, unreadable }) => (
            <>
              {items.length === 0 && unreadable === 0 && <p className="small">Яндекс не нашел проблем.</p>}
              {unreadable > 0 && <p className="small">Не разобрали записей Яндекса: {unreadable}. Проверьте их в Вебмастере.</p>}
              <Rows rows={items} keyOf={(p) => p.code}>
                {(p) => (
                  <div>
                    <p className="row">
                      <b>{p.title}</b>
                      <Badge tone={SEVERITY[p.severity ?? ""]?.tone}>{SEVERITY[p.severity ?? ""]?.label ?? "Важность не названа"}</Badge>
                      {p.state !== "PRESENT" && <Badge plain>Яндекс еще не проверил</Badge>}
                    </p>
                    <p className="small muted">{p.text}</p>
                  </div>
                )}
              </Rows>
            </>
          )}
        </Part>
      </div>
      <details>
        <summary>Страницы вне поиска{counted(d.pages, (x) => excluded(x.rows).length)}</summary>
        <div className="stack">
        <Part kind={d.pages}>
          {({ rows }) => {
            const out = excluded(rows);
            return (
              <>
                <p className="small muted">Это примеры от Яндекса, не полный список: если страницы тут нет, это не значит, что она в поиске.</p>
                {out.length === 0 ? <p className="small">Среди примеров нет исключенных страниц.</p> : (
                  <Rows rows={out} keyOf={(p) => p.url}>
                    {(p) => (
                      <div>
                        <p className="small">{p.title && <b>{p.title} </b>}<Out url={p.url} /></p>
                        <p className="small">
                          {p.reason?.title ?? "Причину Яндекс не назвал"}
                          {p.bad_http_status ? ` (ответ ${p.bad_http_status})` : ""}
                          <span className="muted">, {fmtDate(p.event_date)}</span>
                          {p.reason?.may_be_intentional && <> <Badge plain>Может быть так задумано</Badge></>}
                        </p>
                        {p.reason && <p className="small muted">{p.reason.text}</p>}
                        {p.target_url && <p className="small muted">Вместо нее: <Out url={p.target_url} /></p>}
                      </div>
                    )}
                  </Rows>
                )}
              </>
            );
          }}
        </Part>
        </div>
      </details>
      <details>
        <summary>Внешние ссылки на сайт{d.history.data ? `: ${last ? last.value : "нет данных"}` : ": нет данных"}</summary>
        <div className="stack">
        <h4>Сколько ссылок</h4>
        <Part kind={d.history}>
          {() => <p className="small">{last ? `По Яндексу на ${fmtDate(last.date)}: ${last.value}.` : "Нет данных: Яндекс не прислал числа по дням."}</p>}
        </Part>
        <h4>Откуда ссылаются</h4>
        <Part kind={d.links}>
          {({ rows, top, total_domains }) => (rows.length === 0 ? <p className="small">Яндекс не прислал примеров ссылок.</p> : (
            <>
              <p className="small" style={WRAP}>Домены в примерах ({total_domains}), наш подсчет: {top.map((t) => `${t.domain} (${t.links})`).join(", ") || "нет данных"}.</p>
              <Rows rows={rows} keyOf={(l, i) => `${l.source_url}-${l.destination_url}-${i}`}>
                {(l) => (
                  <div className="small">
                    {/* чужой адрес только текстом: его не открываем случайным нажатием */}
                    <p>{l.source_url ?? "Адрес источника не сохранен"}</p>
                    <p className="muted">на {l.destination_url}, найдена {fmtDate(l.discovery_date)}</p>
                  </div>
                )}
              </Rows>
            </>
          ))}
        </Part>
        </div>
      </details>
    </>
  );
}

/** Что Яндекс Вебмастер пишет о сайте клиента: проблемы, страницы вне поиска, внешние ссылки. Только чтение снимков. */
export default function WebmasterDetailsPanel({ clientId }: { clientId: string }) {
  const api = useApi();
  const q = useAsync(() => api.getClientWebmasterDetails(clientId), [api, clientId]);
  return (
    <section className="stack" aria-label="Что Яндекс пишет о сайте" data-role="webmaster-details">
      <h3>Что Яндекс пишет о сайте</h3>
      {q.status === "loading" && <p className="small muted" role="status">Загружаем…</p>}
      {q.status === "error" && <ErrorState title="Не удалось загрузить данные Яндекса" onRetry={q.retry} />}
      {q.status === "ready" && <Body d={q.data} />}
    </section>
  );
}
