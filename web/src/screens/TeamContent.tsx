import { useEffect, useState, type ReactNode } from "react";
import { useApi } from "../api/context";
import type { Api, TeamArticleSummary } from "../api/types";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock } from "../ui/kit";
import "../styles/articles.css";
import "../styles/v10-home.css";

const STATUS: Record<string, { label: string; tone?: "ok" | "warn" | "accent" | "crit" }> = {
  draft: { label: "Черновик" },
  in_review: { label: "Черновик", tone: "warn" },
  approved: { label: "Утверждена", tone: "ok" },
  scheduled: { label: "В расписании", tone: "accent" },
  awaiting_merge: { label: "Ждет слияния", tone: "accent" },
  awaiting_page: { label: "Ждет открытия страницы", tone: "accent" },
  published: { label: "Опубликована", tone: "ok" },
  revision_requested: { label: "На правках", tone: "accent" },
  rejected: { label: "Отклонена" },
  failed: { label: "Не удалось опубликовать", tone: "crit" },
  withdrawn: { label: "Снята с выпуска", tone: "warn" },
};

function ArticleStatus({ status }: { status: string }) {
  const value = Object.prototype.hasOwnProperty.call(STATUS, status) ? STATUS[status] : undefined;
  return <Badge tone={value?.tone} plain={!value?.tone}>{value?.label ?? "Другой статус"}</Badge>;
}

function publicationDate(article: TeamArticleSummary) {
  return article.publish_at && Number.isFinite(Date.parse(article.publish_at))
    ? `Дата: ${fmtDate(article.publish_at)}`
    : null;
}

function ArticleList({ articles, onOpen }: { articles: TeamArticleSummary[]; onOpen: (id: string) => void }) {
  if (!articles.length) return <EmptyState title="Статей пока нет">Здесь появятся статьи этого сайта.</EmptyState>;
  return (
    <section className="alist" aria-label="Статьи">
      <ul className="arows">
        {articles.map((article) => (
          <li key={article.id} className="arow">
            <div className="wrow">
              <button type="button" className="wrow-link btn ghost" onClick={() => onOpen(article.id)}>
                <span className="wrow-main">
                  <span className="arow-title">{article.title}</span>
                  {publicationDate(article) && <span className="small muted">{publicationDate(article)}</span>}
                </span>
                <ArticleStatus status={article.status} />
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ArticleDetail({ projectId, articleId, onBack }: { projectId: string; articleId: string; onBack: () => void }) {
  const api = useApi();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<
    { status: "loading" } | { status: "error" } | { status: "ready"; article: Awaited<ReturnType<Api["teamArticle"]>> }
  >({ status: "loading" });
  useEffect(() => {
    let active = true;
    setResult({ status: "loading" });
    api.teamArticle(projectId, articleId).then(
      (article) => { if (active) setResult({ status: "ready", article }); },
      () => { if (active) setResult({ status: "error" }); },
    );
    return () => { active = false; };
  }, [api, projectId, articleId, attempt]);
  return (
    <section className="stack">
      <div><button type="button" className="btn ghost" onClick={onBack}>К статьям</button></div>
      {result.status === "loading" && <LoadingBlock rows={4} label="Загружаем статью" />}
      {result.status === "error" && <ErrorState title="Не удалось открыть статью" onRetry={() => setAttempt((n) => n + 1)} />}
      {result.status === "ready" && (
        <article className="alist stack" style={{ padding: 18 }}>
          <div className="panel-title">
            <h2 className="arow-title">{result.article.title}</h2>
            <ArticleStatus status={result.article.status} />
          </div>
          {publicationDate(result.article) && <p className="small muted">{publicationDate(result.article)}</p>}
          <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{result.article.text}</div>
        </article>
      )}
    </section>
  );
}

function Content({ data, children }: { data: Awaited<ReturnType<Api["teamOverview"]>>; children?: ReactNode }) {
  const [view, setView] = useState<"overview" | "articles">("overview");
  const [selected, setSelected] = useState<string | null>(null);
  const open = (id: string) => { setView("articles"); setSelected(id); };
  const change = (next: "overview" | "articles") => { setView(next); setSelected(null); };
  const available = selected !== null && data.articles.some((a) => a.id === selected);
  return (
    <div className="v10-home stack">
      <nav className="row" aria-label="Разделы сайта команды">
        <button type="button" className={view === "overview" ? "btn primary" : "btn ghost"} aria-pressed={view === "overview"} onClick={() => change("overview")}>Обзор</button>
        <button type="button" className={view === "articles" ? "btn primary" : "btn ghost"} aria-pressed={view === "articles"} onClick={() => change("articles")}>Статьи</button>
      </nav>
      {view === "overview" && (
        <>
          {children}
          <section className="sec stack">
            <div className="panel-title">
              <h2>Статьи</h2>
              <button type="button" className="btn ghost sm" onClick={() => change("articles")}>Все статьи</button>
            </div>
            <ArticleList articles={data.articles.slice(0, 3)} onOpen={open} />
          </section>
        </>
      )}
      {view === "articles" && (selected && available
        ? <ArticleDetail key={`${data.id}:${selected}`} projectId={data.id} articleId={selected} onBack={() => setSelected(null)} />
        : <ArticleList articles={data.articles} onOpen={open} />)}
    </div>
  );
}

/** Просмотр статей общего сайта без действий владельца. */
export function TeamContent(props: { data: Awaited<ReturnType<Api["teamOverview"]>>; children?: ReactNode }) {
  return <Content key={props.data.id} {...props} />;
}
