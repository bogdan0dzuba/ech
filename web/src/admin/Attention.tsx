import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AdminAttention, AdminAttentionArticle, AdminAttentionPublication, AdminBlogFile, AdminQueueItem, AttentionOutcome, BlogFileOutcome } from "../api/types";
import { useMe } from "../auth/session";
import { Badge, Banner, fmtDate, useAsync } from "../ui/kit";
import {
  ARTICLE_STATUS,
  attentionErrorText,
  BLOG_FILE_KIND,
  BLOG_FILES_NOTE,
  blogFileErrorText,
  CONFIRM_BLOG_APPROVE,
  CONFIRM_BLOG_DELETE,
  CONFIRM_BLOG_REJECT,
  NO_HISTORY_NOTE,
  CHANNEL_LABEL,
  CONFIRM_NOT_PUBLISHED,
  CONFIRM_RETRY,
  PII_NOTE,
  publicationStatusView,
  safeHttpsUrl,
} from "./attentionModel";
import { useHashFold } from "./hashFold";
import { saveBlob } from "./ledgerModel";
import { ActionError } from "./Totp";

const QUEUE_WHO: Record<AdminQueueItem["who"], string> = { client: "Клиент", team: "Мы", system: "Сервер" };

/** Возраст пункта очереди: часы до двух суток, дальше дни. */
export const queueAge = (hours: number): string => (hours < 1 ? "меньше часа" : hours < 48 ? `${hours} ч` : `${Math.floor(hours / 24)} дн.`);

/** Очередь оператора (Issue #626): что сейчас стоит по клиентам, самое давнее сверху. Только чтение. */
function Queue({ items }: { items: AdminQueueItem[] }) {
  return (
    <section className="card stack" aria-labelledby="att-queue-h">
      <div className="panel-title">
        <h2 id="att-queue-h">Очередь: что стоит по клиентам</h2>
        <Badge tone="warn">{items.length}</Badge>
      </div>
      <div className="table-wrap cards">
        <table className="t t-cards">
          <thead>
            <tr>
              <th>Клиент</th>
              <th>Какой шаг стоит</th>
              <th>Кто действует</th>
              <th>Сколько</th>
            </tr>
          </thead>
          <tbody>
            {items.map((x) => (
              <tr key={x.client_id + "/" + x.step}>
                <td data-label="Клиент" className="card-title"><Link to={`/admin/clients/${encodeURIComponent(x.client_id)}`}>{x.client_name}</Link></td>
                <td data-label="Какой шаг стоит" className="wide">
                  {x.title}
                  {x.text && <div className="xs muted">{x.text}</div>}
                </td>
                <td data-label="Кто действует">{QUEUE_WHO[x.who]}</td>
                <td data-label="Сколько" className="nowrap">{queueAge(x.hours)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

type Asking = { id: string; kind: "published" | "not_published" | "retry_confirmed" | "blog_approve" | "blog_reject" };

function ExtLink({ href, children }: { href: string | null; children: string }) {
  const safe = safeHttpsUrl(href);
  if (!safe) return null;
  return (
    <a href={safe} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

/**
 * «Ждет решения» (Issue #621, решение 150): публикации, исход которых неясен или не вышел, статьи, которые клиент
 * вернул на правки или отклонил, и файлы блога, которые держит выкладка (решение 895, часть 5в). Список видит раздел «Клиенты», права проверяет сервер.
 */
export default function Attention() {
  const api = useApi();
  const me = useMe();
  const [version, setVersion] = useState(0);
  const q = useAsync(() => api.listAttention(), [api, version]);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [url, setUrl] = useState("");
  const [checked, setChecked] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // пока список перечитывается, решенная строка еще видна: второе нажатие по ней сервер отклонил бы
  const busy = saving || q.status === "loading";
  const [last, setLast] = useState<AdminAttention | null>(null);
  useEffect(() => {
    if (q.status === "ready") setLast(q.data);
  }, [q]);
  // ссылки из оповещений и со строки сайта ведут на #decisions: раздел открыт сразу
  const fold = useHashFold("decisions", last !== null);

  const isSuper = me.platform_role === "super_admin";

  async function run(fn: () => Promise<unknown>, errorText: (e: unknown) => string = attentionErrorText) {
    setSaving(true);
    setError(null);
    try {
      await fn();
      setAsking(null);
      setUrl("");
      setChecked(false);
      setVersion((v) => v + 1);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  }

  const decide = (p: AdminAttentionPublication, outcome: AttentionOutcome, confirmed = false) =>
    run(() => api.decidePublication(p.client_id, p.id, outcome, outcome === "published" && url.trim() ? url.trim() : undefined, confirmed || undefined));
  const retry = (p: AdminAttentionPublication, confirmed = false) => run(() => api.retryPublication(p.client_id, p.id, confirmed || undefined));
  const decideFile = (f: AdminBlogFile, outcome: BlogFileOutcome) =>
    run(() => api.decideBlogFile(f.id, outcome, outcome === "approve" || undefined), blogFileErrorText);
  const download = (a: AdminAttentionArticle) => run(async () => saveBlob(await api.downloadRevisions(a.client_id), `revisions-${a.client_slug || a.client_id}.md`));

  const ask = (id: string, kind: Asking["kind"], prefill = "") => {
    setAsking({ id, kind });
    setUrl(prefill);
    setChecked(false);
    setError(null);
  };

  if (q.status === "error") return <Banner kind="crit">«Ждет решения» не загрузилось: {attentionErrorText(q.error)} <button className="btn sm" onClick={() => { fold.ask(); q.retry(); }}>Повторить</button></Banner>;
  // пока список перечитывается после решения, прежний остается на экране: раздел не сворачивается под рукой
  const data = q.status === "ready" ? q.data : last;
  if (!data) return null;
  const { publications, articles, files, exhausted = [], queue = [] } = data;
  const count = publications.length + articles.length + files.length + exhausted.length + queue.length;
  // сервер прислал строки, которых эта версия кабинета не понимает: молчать нельзя, это не «решений нет»
  const partial = data.counts_incomplete && <Banner kind="warn">«Ждет решения» прочитано не полностью: могут быть строки, которых здесь не видно. <button className="btn sm" disabled={q.status !== "ready"} onClick={() => q.status === "ready" && q.retry()}>Повторить</button></Banner>;
  // по ссылке из оповещения пришли, а решать уже нечего: говорим об этом, а не молчим
  if (count === 0) return partial || (fold.asked ? <p className="card" id="decisions" role="status">Сейчас ничего не ждет решения.</p> : null);
  // список сервера обрезан пределом: точного числа нет
  const cut = [publications, articles, files, exhausted].some((rows) => rows.length >= data.limit);
  // адрес обязателен: сервер без него ответит invalid_url; адрес PR (url строки «Ждет слияния PR») не подставляется, это не страница сайта
  const urlOk = safeHttpsUrl(url.trim()) !== null;

  return (
    <details className="card cl-fold" id="decisions" ref={fold.ref} open={fold.open} onToggle={fold.onToggle}>
      <summary>
        <h2>Ждет решения</h2>
        <Badge tone="warn">{cut ? `не менее ${count}` : count}</Badge>
      </summary>
      <div className="stack">
      <p className="small muted">Здесь то, что система сама решить не может: публикатор не понял, вышла ли статья, или публикация не удалась; клиент вернул статью на правки или отказался. Проверьте площадку и отметьте результат.</p>
      {partial}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {exhausted.length > 0 && (
        <section className="card stack" aria-labelledby="att-exhausted">
          <div className="panel-title">
            <h2 id="att-exhausted">Остаток выпущен</h2>
            <Badge tone="warn">{exhausted.length}</Badge>
          </div>
          <p>Срок договора закончился, весь объем статей выпущен. Эти статьи остаются согласованными в очереди. Перед публикацией уточните условия продолжения работ.</p>
          <ul>
            {exhausted.map((a) => (
              <li key={a.client_id + "/" + a.slug}>
                <strong>{a.client_name}</strong> · {a.title} <span className="xs muted">({a.slug})</span>
              </li>
            ))}
          </ul>
          {exhausted.length === data.limit && <p className="xs muted">Показаны первые {data.limit} статей.</p>}
        </section>
      )}
      {publications.length > 0 && (
        <section className="card stack" aria-labelledby="att-pub-h">
          <div className="panel-title">
            <h2 id="att-pub-h">Публикации</h2>
            <Badge tone="warn">{publications.length}</Badge>
          </div>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Статья</th>
                  <th>Канал</th>
                  <th>Статус</th>
                  <th>С какого времени</th>
                  <th>Решение</th>
                </tr>
              </thead>
              <tbody>
                {publications.map((p) => {
                  const st = publicationStatusView(p);
                  const has = (a: AdminAttentionPublication["actions"][number]) => p.actions.includes(a);
                  const here = asking?.id === p.id ? asking : null;
                  return (
                    <tr key={p.id}>
                      <td data-label="Клиент" className="card-title">
                        {p.client_name}
                        <div className="xs">
                          <ExtLink href={p.site_url}>Открыть сайт</ExtLink>
                        </div>
                      </td>
                      <td data-label="Статья">
                        {p.title}
                        <div className="xs muted">{p.article_slug}</div>
                      </td>
                      <td data-label="Канал">{CHANNEL_LABEL[p.channel]}</td>
                      <td data-label="Статус">
                        <Badge tone={st.tone}>{st.label}</Badge>
                        {st.reason && <div className="xs muted">{st.reason}</div>}
                        <div className="xs">
                          <ExtLink href={p.url}>Открыть публикацию</ExtLink>
                        </div>
                      </td>
                      <td data-label="С какого времени" className="nowrap">{fmtDate(p.attempt_started_at ?? p.updated_at)}</td>
                      <td data-label="Решение" className="wide">
                        {!here && (
                          <span className="row">
                            {has("published") && (
                              <button className="btn sm" disabled={busy} onClick={() => ask(p.id, "published")}>
                                Вышла
                              </button>
                            )}
                            {has("not_published") && (
                              <button className="btn sm" disabled={busy} onClick={() => ask(p.id, "not_published")}>
                                Не вышла
                              </button>
                            )}
                            {has("failed") && (
                              <button className="btn sm" disabled={busy} onClick={() => void decide(p, "failed")}>
                                Не выйдет
                              </button>
                            )}
                            {has("retry") && (
                              <button className="btn sm" disabled={busy} onClick={() => void retry(p)}>
                                Повторить
                              </button>
                            )}
                            {has("retry_confirmed") && (
                              <button className="btn sm" disabled={busy} onClick={() => ask(p.id, "retry_confirmed")}>
                                Повторить
                              </button>
                            )}
                          </span>
                        )}
                        {here?.kind === "published" && (
                          <span className="stack">
                            <label className="xs" htmlFor={`att-url-${p.id}`}>Адрес вышедшей статьи (https)</label>
                            <input id={`att-url-${p.id}`} value={url} maxLength={990} onChange={(e) => setUrl(e.target.value)} />
                            {!urlOk && <span className="xs">Адрес должен начинаться с https://</span>}
                            <span className="row">
                              <button className="btn primary sm" disabled={busy || !urlOk} onClick={() => void decide(p, "published")}>
                                {busy ? "Сохраняем…" : "Отметить вышедшей"}
                              </button>
                              <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                            </span>
                          </span>
                        )}
                        {(here?.kind === "not_published" || here?.kind === "retry_confirmed") && (
                          <span className="stack">
                            <label className="xs">
                              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />{" "}
                              {here.kind === "not_published" ? CONFIRM_NOT_PUBLISHED : CONFIRM_RETRY}
                            </label>
                            <span className="row">
                              <button
                                className="btn primary sm"
                                disabled={busy || !checked}
                                onClick={() => void (here.kind === "not_published" ? decide(p, "not_published", true) : retry(p, true))}
                              >
                                {busy ? "Сохраняем…" : here.kind === "not_published" ? "Подтвердить: не вышла" : "Подтвердить повтор"}
                              </button>
                              <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                            </span>
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {articles.length > 0 && (
        <section className="card stack" aria-labelledby="att-art-h">
          <div className="panel-title">
            <h2 id="att-art-h">Правки и отказы клиентов</h2>
            <Badge tone="warn">{articles.length}</Badge>
          </div>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Статья</th>
                  <th>Статус</th>
                  <th>Комментарий клиента</th>
                  <th>Для автора</th>
                </tr>
              </thead>
              <tbody>
                {articles.map((a) => {
                  const st = ARTICLE_STATUS[a.status];
                  return (
                    <tr key={a.id}>
                      <td data-label="Клиент" className="card-title">{a.client_name}</td>
                      <td data-label="Статья">
                        {a.title}
                        <div className="xs muted">{a.slug}</div>
                      </td>
                      <td data-label="Статус">
                        <Badge tone={st.tone}>{st.label}</Badge>
                        <div className="xs muted">{fmtDate(a.updated_at)}</div>
                      </td>
                      <td data-label="Комментарий клиента" className="wide">
                        <div style={{ whiteSpace: "pre-wrap" }}>{a.comment}</div>
                        {a.comment_pii.length > 0 && (
                          <Banner kind="warn">{PII_NOTE}</Banner>
                        )}
                      </td>
                      <td data-label="Для автора">
                        {isSuper && (
                          <button className="btn sm" disabled={busy} onClick={() => void download(a)}>
                            Скачать правки для автора
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {files.length > 0 && (
        <section className="card stack" aria-labelledby="att-files-h">
          <div className="panel-title">
            <h2 id="att-files-h">Файлы блога из репозитория статей</h2>
            <Badge tone="warn">{files.length}</Badge>
          </div>
          <p className="small muted">{BLOG_FILES_NOTE}</p>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Файл</th>
                  <th>Что изменилось</th>
                  <th>С какого времени</th>
                  <th>Решение</th>
                </tr>
              </thead>
              <tbody>
                {files.map((f) => {
                  const k = BLOG_FILE_KIND[f.kind];
                  const here = asking?.id === f.id ? asking : null;
                  return (
                    <tr key={f.id}>
                      <td data-label="Клиент" className="card-title">{f.client_name}</td>
                      <td data-label="Файл">
                        <code>{f.path}</code>
                        {f.repo && <div className="xs muted">{f.repo}</div>}
                        <div className="xs">
                          {safeHttpsUrl(f.history_url) ? <ExtLink href={f.history_url}>История файла</ExtLink> : <span className="muted">{NO_HISTORY_NOTE}</span>}
                        </div>
                      </td>
                      <td data-label="Что изменилось">
                        <Badge tone={k.tone}>{k.label}</Badge>
                        <div className="xs muted">Если выпустить: {k.approve}</div>
                      </td>
                      <td data-label="С какого времени" className="nowrap">{fmtDate(f.first_seen_at)}</td>
                      <td data-label="Решение" className="wide">
                        {!here && (
                          <span className="row">
                            <button className="btn sm" disabled={busy} onClick={() => ask(f.id, "blog_approve")}>
                              Выпустить
                            </button>
                            <button className="btn sm" disabled={busy} onClick={() => ask(f.id, "blog_reject")}>
                              Не выпускать
                            </button>
                          </span>
                        )}
                        {here?.kind === "blog_approve" && (
                          <span className="stack">
                            <label className="xs">
                              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />{" "}
                              {f.kind === "delete" ? CONFIRM_BLOG_DELETE : CONFIRM_BLOG_APPROVE}
                            </label>
                            <span className="row">
                              <button className="btn primary sm" disabled={busy || !checked} onClick={() => void decideFile(f, "approve")}>
                                {busy ? "Сохраняем…" : "Подтвердить: выпустить"}
                              </button>
                              <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                            </span>
                          </span>
                        )}
                        {here?.kind === "blog_reject" && (
                          <span className="stack">
                            <span className="xs">{CONFIRM_BLOG_REJECT}</span>
                            <span className="row">
                              <button className="btn primary sm" disabled={busy} onClick={() => void decideFile(f, "reject")}>
                                {busy ? "Сохраняем…" : "Подтвердить: не выпускать"}
                              </button>
                              <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                            </span>
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {queue.length > 0 && <Queue items={queue} />}
      </div>
    </details>
  );
}
