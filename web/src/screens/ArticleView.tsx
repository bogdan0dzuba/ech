import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { ArticleDecision, ArticleDetail } from "../api/types";
import { ApiRequestError } from "../api/types";
import { errorText } from "../errors";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, toast, useAsync } from "../ui/kit";
import { ARTICLE_STATUS } from "../ui/status";

function Body({ a }: { a: ArticleDetail }) {
  return (
    <div className="article">
      {a.blocks.map((b, i) => {
        // Текст показывается как текст: разметки из статьи в страницу не попадает.
        if (b.type === "h2") return <h2 key={i}>{b.text}</h2>;
        if (b.type === "h3") return <h3 key={i}>{b.text}</h3>;
        if (b.type === "table") {
          const head = b.header ? b.rows[0] : null;
          const rest = b.header ? b.rows.slice(1) : b.rows;
          return (
            <div key={i} className="table-wrap" style={{ overflowX: "auto" }}>
              <table className="table">
                {head && (
                  <thead>
                    <tr>{head.map((c, j) => <th key={j} scope="col">{c}</th>)}</tr>
                  </thead>
                )}
                <tbody>
                  {rest.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}
                </tbody>
              </table>
            </div>
          );
        }
        if (b.type === "ul") return <ul key={i}>{(Array.isArray(b.text) ? b.text : [b.text]).map((t, j) => <li key={j}>{t}</li>)}</ul>;
        return <p key={i}>{b.text}</p>;
      })}
    </div>
  );
}

function Decision({ a, onDone, onStale }: { a: ArticleDetail; onDone: (a: ArticleDetail) => void; onStale: (message: string) => void }) {
  const api = useApi();
  const [mode, setMode] = useState<"idle" | "revision" | "reject">("idle");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);

  async function send(d: ArticleDecision, done: string) {
    setBusy(true);
    setError(null);
    try {
      // Решение привязано к версии, которую читал клиент: если текст успел измениться, сервер откажет.
      const next = await api.decideArticle(a.id, a.content_sha256 ? { ...d, content_sha256: a.content_sha256 } : d);
      toast(done);
      onDone(next);
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "stale_version") {
        onStale("Текст изменился, откройте новую версию. Мы загрузили ее: прочитайте и утвердите заново.");
      } else if (e instanceof ApiRequestError && (e.code === "not_decidable" || e.code === "not_in_review")) {
        onStale("Статья уже не ждет решения. Мы обновили данные.");
      } else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const need = comment.trim().length === 0;
  return (
    <section className="card decision" aria-labelledby="dec-h">
      <h2 id="dec-h" style={{ fontSize: 16 }}>Ваше решение</h2>
      {error && <Banner kind="crit">{error}</Banner>}
      {mode === "idle" && (
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={() => void send({ decision: "approve" }, "Статья утверждена")}>
            Утвердить
          </button>
          <button className="btn" disabled={busy} onClick={() => setMode("revision")}>
            Попросить правки
          </button>
          <button className="btn danger" disabled={busy} onClick={() => setMode("reject")}>
            Отклонить
          </button>
        </div>
      )}
      {mode !== "idle" && (
        <div className="stack">
          <div className="field">
            <label htmlFor="dec-comment">{mode === "revision" ? "Что исправить" : "Почему отклоняете"}</label>
            <textarea id="dec-comment" className={`input ${touched && need ? "invalid" : ""}`} rows={4} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} />
            {touched && need && <span className="error-text" role="alert">Напишите комментарий: без него мы не поймем, что менять.</span>}
          </div>
          <div className="row">
            <button
              className={mode === "reject" ? "btn danger" : "btn primary"}
              disabled={busy}
              onClick={() => {
                setTouched(true);
                if (need) return;
                void send(mode === "revision" ? { decision: "request_revision", comment: comment.trim() } : { decision: "reject", comment: comment.trim() }, mode === "revision" ? "Правки отправлены" : "Статья отклонена");
              }}
            >
              {mode === "revision" ? "Отправить правки" : "Отклонить статью"}
            </button>
            <button className="btn ghost" disabled={busy} onClick={() => { setMode("idle"); setTouched(false); }}>
              Отмена
            </button>
          </div>
        </div>
      )}
      <p className="hint">Утвержденная статья уходит в расписание публикации. Позиции в поиске и рост трафика мы не обещаем.</p>
    </section>
  );
}

export default function ArticleView() {
  const { id = "" } = useParams();
  const api = useApi();
  const q = useAsync(() => api.getArticle(id), [api, id]);
  const [override, setOverride] = useState<ArticleDetail | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Решение относится к одной статье: при смене адреса показываем свежие данные новой статьи.
  const shown = override && override.id === id ? override : null;

  if (q.status === "loading") return (<><PageHead title="Статья" /><LoadingBlock rows={6} label="Загружаем статью" /></>);
  if (q.status === "error") {
    const notFound = q.error instanceof ApiRequestError && q.error.status === 404;
    return (
      <>
        <PageHead title="Статья" />
        <ErrorState title={notFound ? "Такой статьи нет" : "Не удалось загрузить статью"} hint={notFound ? "Возможно, ссылка устарела." : errorText(q.error)} onRetry={notFound ? undefined : q.retry} />
        <Link to="/articles">К списку статей</Link>
      </>
    );
  }
  const a = shown ?? q.data;
  const st = ARTICLE_STATUS[a.status];
  return (
    <>
      <PageHead title={a.title} sub={<span className="row" style={{ gap: 8 }}><Badge tone={st.tone}>{st.label}</Badge><span className="small">{a.publish_at ? `Дата: ${fmtDate(a.publish_at)}` : `Обновлена: ${fmtDate(a.updated_at)}`}</span></span>}>
        <Link className="btn sm" to="/articles">К списку</Link>
      </PageHead>
      {notice && <Banner kind="warn">{notice}</Banner>}
      {a.client_comment && <Banner kind="info"><b>Ваш комментарий:</b> {a.client_comment}</Banner>}
      <section className="card">
        <p className="small muted" style={{ marginBottom: 12 }}>Описание для поиска: {a.meta_description || "нет данных"}</p>
        <Body a={a} />
      </section>
      {a.status === "in_review" && <Decision a={a} onDone={(n) => { setNotice(null); setOverride(n); }} onStale={(m) => { setNotice(m); setOverride(null); q.retry(); }} />}
    </>
  );
}
