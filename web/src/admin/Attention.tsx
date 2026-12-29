import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AdminAttention, AdminAttentionArticle, AdminAttentionPublication, AdminBlogFile, AdminOldPrices, AttentionOutcome, BlogFileOutcome } from "../api/types";
import { useMe } from "../auth/session";
import { Badge, Banner, fmtDate, useAsync } from "../ui/kit";
import {
  ARTICLE_STATUS,
  attentionCount,
  attentionErrorText,
  BLOG_FILE_KIND,
  BLOG_FILES_NOTE,
  blogFileErrorText,
  blogTextUrl,
  CONFIRM_BLOG_APPROVE,
  CONFIRM_BLOG_DELETE,
  CONFIRM_BLOG_REJECT,
  NO_HISTORY_NOTE,
  CHANNEL_LABEL,
  CONFIRM_NOT_PUBLISHED,
  CONFIRM_OLD_PRICES,
  CONFIRM_RETRY,
  formatRequestText,
  OLD_PRICES_NOTE,
  oldPricesErrorText,
  PII_NOTE,
  publicationStatusView,
  safeHttpsUrl,
} from "./attentionModel";
import { useHashFold } from "./hashFold";
import { saveBlob } from "./ledgerModel";
import { ActionError } from "./Totp";

type Asking = { id: string; kind: "published" | "not_published" | "retry_confirmed" | "blog_approve" | "blog_reject" | "old_prices" };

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
 * вернул на правки или отклонил, файлы блога, которые держит выкладка (решение 895, часть 5в), и формат статей, который
 * клиент ждет от команды (Issue #1020): его подтверждают в карточке клиента. Список видит раздел «Клиенты», права проверяет сервер.
 */
export default function Attention({ onLoaded }: { onLoaded?: (data: AdminAttention | null) => void } = {}) {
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
    if (q.status !== "loading") onLoaded?.(q.status === "ready" ? q.data : null);
  }, [q, onLoaded]);
  // ссылки из оповещений и со строки сайта ведут на #decisions: раздел открыт сразу
  const fold = useHashFold("decisions", last !== null || q.status === "error");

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
  const checkPrices = (p: AdminOldPrices) => run(() => api.confirmPrices(p.client_id, p.id, p.prices), oldPricesErrorText);
  const download = (a: AdminAttentionArticle) => run(async () => saveBlob(await api.downloadRevisions(a.client_id), `revisions-${a.client_slug || a.client_id}.md`));

  const ask = (id: string, kind: Asking["kind"], prefill = "") => {
    setAsking({ id, kind });
    setUrl(prefill);
    setChecked(false);
    setError(null);
  };

  if (q.status === "error") return <div id="decisions" ref={fold.failed}><Banner kind="crit">«Ждет решения» не загрузилось: {attentionErrorText(q.error)} <button className="btn sm" onClick={() => { fold.ask(); q.retry(); }}>Повторить</button></Banner></div>;
  // пока список перечитывается после решения, прежний остается на экране: раздел не сворачивается под рукой
  const data = q.status === "ready" ? q.data : last;
  if (!data) return null;
  const { publications, articles, files, formats, exhausted = [], old_prices = [] } = data;
  const { count, cut } = attentionCount(data);
  // сервер прислал строки, которых эта версия кабинета не понимает: молчать нельзя, это не «решений нет»
  const partial = data.counts_incomplete && <Banner kind="warn">«Ждет решения» прочитано не полностью: могут быть строки, которых здесь не видно. <button className="btn sm" disabled={q.status !== "ready"} onClick={() => q.status === "ready" && q.retry()}>Повторить</button></Banner>;
  // по ссылке из оповещения пришли, а решать уже нечего: говорим об этом, а не молчим
  if (count === 0) return partial || (fold.asked ? <p className="card" id="decisions" role="status">Решать сейчас нечего.</p> : null);
  // адрес обязателен: сервер без него ответит invalid_url; адрес PR (url строки, ждущей слияния) не подставляется, это не страница сайта
  const urlOk = safeHttpsUrl(url.trim()) !== null;

  return (
    <details className="card cl-fold" id="decisions" ref={fold.ref} open={fold.open} onToggle={fold.onToggle}>
      <summary>
        <h2>Ждет решения</h2>
        <Badge tone="warn">{cut ? `не менее ${count}` : count}</Badge>
      </summary>
      <div className="stack">
      <p className="small muted">Здесь только то, что сервис не может решить сам.</p>
      {partial}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {exhausted.length > 0 && (
        <section className="card stack" aria-labelledby="att-exhausted">
          <div className="panel-title">
            <h2 id="att-exhausted">Остаток выпущен</h2>
            <Badge tone="warn">{exhausted.length}</Badge>
          </div>
          <p>Срок договора закончился, весь объем статей выпущен. Эти статьи согласованы и ждут: сначала договоритесь с клиентом о продолжении.</p>
          <ul>
            {exhausted.map((a) => (
              <li key={a.client_id + "/" + a.slug}>
                <strong>{a.client_name}</strong> · {a.title}
              </li>
            ))}
          </ul>
          {exhausted.length === data.limit && <p className="xs muted">Показаны первые {data.limit} статей.</p>}
        </section>
      )}
      {formats.length > 0 && (
        <section className="card stack" aria-labelledby="att-format-h">
          <div className="panel-title">
            <h2 id="att-format-h">Формат статей</h2>
            <Badge tone="warn">{formats.length}</Badge>
          </div>
          <p className="small muted">Клиент подключил репозиторий сайта и ждет нас. Пока формат не подтвержден, статьи на сайт не выходят.</p>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Что проверить</th>
                  <th>С какого времени</th>
                  <th>Решение</th>
                </tr>
              </thead>
              <tbody>
                {formats.map((f) => (
                  <tr key={f.client_id}>
                    <td data-label="Клиент" className="card-title">
                      {f.client_name}
                      <div className="xs">
                        <ExtLink href={f.site_url}>Открыть сайт</ExtLink>
                      </div>
                    </td>
                    <td data-label="Что проверить" className="wide">{formatRequestText(f.reasons)}</td>
                    <td data-label="С какого времени" className="nowrap">{fmtDate(f.since)}</td>
                    <td data-label="Решение">
                      <Link className="btn sm" to={`/admin/clients/${encodeURIComponent(f.client_id)}/format`}>{f.has_format ? "Проверить формат" : "Вписать формат"}</Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {publications.length > 0 && (
        <section className="card stack" aria-labelledby="att-pub-h">
          <div className="panel-title">
            <h2 id="att-pub-h">Публикации</h2>
            <Badge tone="warn">{publications.length}</Badge>
          </div>
          <p className="small muted">Откройте площадку и отметьте, вышла ли статья.</p>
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
                      </td>
                      <td data-label="Канал">{CHANNEL_LABEL[p.channel]}</td>
                      <td data-label="Статус">
                        <Badge tone={st.tone}>{st.label}</Badge>
                        {st.reason && <div className="xs muted" title={p.reason}>{st.reason}</div>}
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
      {old_prices.length > 0 && (
        <section className="card stack" aria-labelledby="att-prices-h">
          <div className="panel-title">
            <h2 id="att-prices-h">Прежние цены на сайте</h2>
            <Badge tone="warn">{old_prices.length}</Badge>
          </div>
          <p className="small muted">{OLD_PRICES_NOTE}</p>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Статья</th>
                  <th>Где названа цена</th>
                  <th>Цены в брифе сейчас</th>
                  <th>Решение</th>
                </tr>
              </thead>
              <tbody>
                {old_prices.map((p) => (
                  <tr key={p.id}>
                    <td data-label="Клиент" className="card-title">{p.client_name}</td>
                    <td data-label="Статья" className="wide">
                      {p.title}
                      <div className="xs"><ExtLink href={p.url}>Открыть страницу</ExtLink></div>
                    </td>
                    <td data-label="Где названа цена" className="wide">
                      {p.places.length ? <ul className="small">{p.places.map((t) => <li key={t}>{t}</li>)}</ul> : <span className="small muted">Место не нашли: проверьте страницу целиком.</span>}
                    </td>
                    <td data-label="Цены в брифе сейчас" className="wide">
                      {p.brief_prices.length ? <ul className="small">{p.brief_prices.map((t) => <li key={t}>{t}</li>)}</ul> : <span className="small muted">Цен в брифе больше нет.</span>}
                      {p.since && <div className="xs muted">Бриф изменен {fmtDate(p.since)}</div>}
                    </td>
                    <td data-label="Решение" className="wide">
                      {asking?.id === p.id && asking.kind === "old_prices" ? (
                        <span className="stack">
                          <label className="xs">
                            <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />{" "}
                            {CONFIRM_OLD_PRICES}
                          </label>
                          <span className="row">
                            <button className="btn primary sm" disabled={busy || !checked} onClick={() => void checkPrices(p)}>
                              {busy ? "Сохраняем…" : "Подтвердить"}
                            </button>
                            <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                          </span>
                        </span>
                      ) : (
                        <button className="btn sm" disabled={busy} onClick={() => ask(p.id, "old_prices")}>Цены верны</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {files.length > 0 && (
        <section className="card stack" aria-labelledby="att-files-h">
          <div className="panel-title">
            <h2 id="att-files-h">Статьи, добавленные не через сервис</h2>
            <Badge tone="warn">{files.length}</Badge>
          </div>
          <p className="small muted">{BLOG_FILES_NOTE}</p>
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead>
                <tr>
                  <th>Клиент</th>
                  <th>Статья</th>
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
                      <td data-label="Статья">
                        {/* у удаленной статьи текста уже нет: открываем историю */}
                        {safeHttpsUrl(f.history_url) ? <ExtLink href={f.kind === "delete" ? f.history_url : blogTextUrl(f.history_url)}>{f.kind === "delete" ? "Посмотреть, что удалили" : "Прочитать текст"}</ExtLink> : <span className="xs muted">{NO_HISTORY_NOTE}</span>}
                        <div className="xs muted">{f.path}{f.repo ? `, ${f.repo}` : ""}</div>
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
      </div>
    </details>
  );
}
