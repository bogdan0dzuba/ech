import { useState, type ReactNode } from "react";
import { useApi } from "../api/context";
import type { WebmasterDetails, WmKind, WmPage, WmProblem } from "../api/webmasterDetails";
import { decodeHost } from "../domain";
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
  if (code === "forbidden") return "Яндекс не дал читать эти данные: не подтверждены права на сайт в Вебмастере или у доступа нет нужного разрешения.";
  if (code === "rate_limited" || code === "quota_exceeded") return "Яндекс ограничил число запросов.";
  if (code === "not_found") return "Яндекс не нашел сайт в Вебмастере.";
  if (code === "wm_not_loaded") return "Яндекс еще не загрузил данные сайта.";
  if (code === "wm_not_indexed") return "Яндекс отвечает, что сайта нет в поиске: проверьте, не закрыт ли он от поиска.";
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

// Обратную косую черту браузер читает как «/» и может открыть другой сайт: такой адрес только текстом.
const Out = ({ url }: { url: string }) => (url.includes("\\") ? <>{url}</> : <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>);

/** Дата без времени и пояса: иначе у браузера восточнее Москвы она съезжает на день. */
const day = (value: string | null) => fmtDate(value?.slice(0, 10));

const Skipped = ({ n }: { n: number }) => (n > 0 ? <p className="small">Не приняли записей Яндекса: {n} (не разобрали или это не тот сайт). Проверьте их в Вебмастере.</p> : null);

/** Исключенные: последнее известное событие адреса «удален из поиска». */
const excluded = (rows: WmPage[]) => rows.filter((r) => r.event === "REMOVED_FROM_SEARCH");

/** Число в заголовке. Ноль пишется, только когда проверено все: иначе null превращается в «проверено не все». */
function counted<T>(kind: WmKind<T>, n: (data: T) => number | null): string {
  if (!kind.data) return ": нет данных";
  return `: ${n(kind.data) ?? "проверено не все"}`;
}

/** Пометка в свернутой строке: без нее старое число выглядит свежим. */
function doubts(...kinds: WmKind<unknown>[]): string {
  const all = kinds.flatMap((k) => (k.data ? [k.status === "error" && "последнее чтение не удалось", k.stale_reason === "other_host" && "другой сайт", k.stale_reason === "old" && "данные старые"] : []));
  return [...new Set(all.filter(Boolean))].map((x) => `, ${x}`).join("");
}

const present = (items: WmProblem[]) => items.filter((p) => p.state === "PRESENT");
const unchecked = (items: WmProblem[]) => items.filter((p) => p.state !== "PRESENT");
/** Все ли проверено: пустой список проблем значит «проблем нет», только если да. */
const complete = (x: { items: WmProblem[]; checked: number; unreadable: number }) => x.checked > 0 && x.unreadable === 0 && unchecked(x.items).length === 0;

function Body({ d }: { d: WebmasterDetails }) {
  const parts = [d.problems, d.pages, d.links, d.history];
  if (parts.every((p) => p.status === "no_data")) {
    return <p className="small muted" role="status">Нет данных. {d.host_id ? "Яндекс Вебмастер подключен, первый сбор еще не прошел." : "Сайт в Яндекс Вебмастере у клиента не подключен."}</p>;
  }
  const last = d.history.data?.points.at(-1);
  return (
    <>
      <div className="stack">
        <h4>Проблемы сайта{counted(d.problems, (x) => present(x.items).length || (complete(x) ? 0 : null))}</h4>
        <Part kind={d.problems}>
          {(x) => (
            <>
              {complete(x) && x.items.length === 0 && <p className="small">Яндекс не нашел проблем.</p>}
              {x.checked === 0 && x.items.length === 0 && x.unreadable === 0 && <p className="small">Яндекс еще ничего не проверил.</p>}
              <Skipped n={x.unreadable} />
              <Rows rows={present(x.items)} keyOf={(p) => p.code}>
                {(p) => (
                  <div>
                    <p className="row">
                      <b>{p.title}</b>
                      <Badge tone={SEVERITY[p.severity ?? ""]?.tone}>{SEVERITY[p.severity ?? ""]?.label ?? "Важность не названа"}</Badge>
                    </p>
                    <p className="small muted">{p.text}</p>
                  </div>
                )}
              </Rows>
              {unchecked(x.items).length > 0 && (
                // без описаний: они звучат как установленный факт, а Яндекс этого еще не знает
                <p className="small muted" style={WRAP}>Яндекс еще не проверил, есть ли это на сайте: {unchecked(x.items).map((p) => p.title).join("; ")}.</p>
              )}
            </>
          )}
        </Part>
      </div>
      <details>
        <summary>Страницы вне поиска, в примерах Яндекса{counted(d.pages, (x) => excluded(x.rows).length || (x.unreadable || d.pages.truncated ? null : 0))}{doubts(d.pages)}</summary>
        <div className="stack">
        <Part kind={d.pages}>
          {({ rows, unreadable }) => {
            const out = excluded(rows);
            return (
              <>
                <p className="small muted">Это примеры от Яндекса, не полный список: если страницы тут нет, это не значит, что она в поиске.</p>
                <Skipped n={unreadable} />
                {out.length === 0 ? (!unreadable && !d.pages.truncated && <p className="small">Среди примеров нет исключенных страниц.</p>) : (
                  <Rows rows={out} keyOf={(p) => p.url}>
                    {(p) => (
                      <div>
                        <p className="small">{p.title && <b>{p.title} </b>}<Out url={p.url} /></p>
                        <p className="small">
                          {p.reason?.title ?? "Причину Яндекс не назвал"}
                          {p.bad_http_status ? ` (ответ ${p.bad_http_status})` : ""}
                          {p.event_date && <span className="muted">, {day(p.event_date)}</span>}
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
        <summary>Внешние ссылки на сайт{d.history.data ? `: ${last ? last.value : "нет данных"}` : ": нет данных"}{doubts(d.history, d.links)}</summary>
        <div className="stack">
        <h4>Сколько ссылок</h4>
        <Part kind={d.history}>
          {({ unreadable }) => (
            <>
              <Skipped n={unreadable} />
              {last ? <p className="small">По Яндексу на {day(last.date)}: {last.value}.</p> : !unreadable && <p className="small">Нет данных: Яндекс не прислал числа по дням.</p>}
            </>
          )}
        </Part>
        <h4>Откуда ссылаются</h4>
        <Part kind={d.links}>
          {({ rows, top, total_domains, unreadable }) => (rows.length === 0 ? (unreadable ? <Skipped n={unreadable} /> : <p className="small">Яндекс не прислал примеров ссылок.</p>) : (
            <>
              <Skipped n={unreadable} />
              <p className="small" style={WRAP}>Домены в примерах ({total_domains}{total_domains > top.length ? `, показаны ${top.length}` : ""}), наш подсчет: {top.map((t) => `${decodeHost(t.domain)} (${t.links})`).join(", ") || "нет данных"}.</p>
              <Rows rows={rows} keyOf={(l, i) => `${l.source_url}-${l.destination_url}-${i}`}>
                {(l) => (
                  <div className="small">
                    {/* чужой адрес только текстом: его не открываем случайным нажатием */}
                    <p>{l.source_url ?? "Адрес источника не сохранен"}</p>
                    <p className="muted">на {l.destination_url}{l.discovery_date ? `, найдена ${day(l.discovery_date)}` : ""}</p>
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
