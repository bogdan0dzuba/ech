import { useId, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { ArticleStatus, ArticleSummary } from "../api/types";
import { errorText } from "../errors";
import { articleSiteNote } from "../repoAccess";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { ScrollTabs } from "../ui/ScrollTabs";
import { articleBadge, articleDateCaption } from "../ui/status";
import "../styles/articles.css";
import ArticleCard from "./articles/ArticleCard";
import { BlogStatusLine } from "./BlogConnect";
import { PublishedList } from "./Published";

type Filter = "review" | "work" | "published" | "all";
const FILTERS: { id: Filter; label: string; match: (s: ArticleStatus) => boolean }[] = [
  { id: "review", label: "Ждут решения", match: (s) => s === "in_review" },
  { id: "work", label: "Подготовка", match: (s) => ["draft", "revision_requested", "approved", "scheduled", "awaiting_merge", "awaiting_page", "failed", "withdrawn"].includes(s) },
  { id: "published", label: "Вышедшие", match: (s) => s === "published" },
  { id: "all", label: "Все статусы", match: () => true },
];

const caption = (a: ArticleSummary) =>
  (a.status === "awaiting_merge" || a.status === "awaiting_page" || a.site_state?.kind === "published_note" ? articleSiteNote(a.site_state) : null) ??
  articleDateCaption(a.status, a.publish_at, fmtDate, a.publish_target) ??
  `Обновлена: ${fmtDate(a.updated_at)}`;

/** Статьи на согласовании и в работе. У вышедшей статьи кнопка «Результаты» открывает карточку: показы, переходы, цели,
 * история и рекомендации, не перегружая список (Issue 865). */
export default function Articles() {
  const api = useApi();
  const q = useAsync(() => api.listArticles(), [api]);
  const [params] = useSearchParams();
  const [filter, setFilter] = useState<Filter>("review");
  const [section, setSection] = useState<"work" | "published">(() => params.get("section") === "published" ? "published" : "work");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const uid = useId();

  if (q.status === "loading") return (<><PageHead title="Статьи на согласовании и в работе" /><LoadingBlock rows={5} label="Загружаем статьи" /></>);
  if (q.status === "error") return (<><PageHead title="Статьи на согласовании и в работе" /><ErrorState title="Не удалось загрузить статьи" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const items = q.data;
  const f = FILTERS.find((x) => x.id === filter)!;
  const shown = items.filter((a) => f.match(a.status));
  const waiting = items.filter((a) => a.status === "in_review").length;
  const toggle = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  return (
    <>
      <BlogStatusLine />
      <PageHead title="Статьи на согласовании и в работе" sub={waiting > 0 ? `${plural(waiting, "статья ждет", "статьи ждут", "статей ждут")} вашего решения. Без вашего согласия ничего не публикуется.` : "Вы утверждаете статью, потом она выходит по расписанию."} />
      <ScrollTabs label="Раздел статей" idPrefix="articles-section" value={section} onChange={setSection} items={[{ id: "work", label: "В работе" }, { id: "published", label: "Опубликованы" }]} />
      {section === "published" ? <PublishedList /> : <>
      <p className="small"><Link to="/strategy">Открыть план месяца</Link></p>
      <label>Статус статьи <select value={filter} onChange={(e) => setFilter(e.target.value as Filter)}>
        {FILTERS.map((x) => <option key={x.id} value={x.id}>{x.label} ({items.filter((a) => x.match(a.status)).length})</option>)}
      </select></label>
      {shown.length === 0 ? (
        <EmptyState title={items.length === 0 ? "Статей пока нет" : "В этом разделе пусто"}>
          {items.length === 0 ? "Как только появится первая статья на утверждение, она будет здесь." : "Выберите другой раздел."}
        </EmptyState>
      ) : (
        <section className="alist" aria-label="Статьи">
          <ul className="arows">
            {shown.map((a) => {
              const st = articleBadge(a.status, a.publish_target);
              const isOpen = open.has(a.id);
              return (
                <li key={a.id} className="arow" data-open={isOpen}>
                  <div className="wrow">
                    <Link className="wrow-link" to={`/articles/${a.id}`}>
                      <span className="wrow-main">
                        <span className="arow-title">{a.title}</span>
                        <span className="small muted">{caption(a)}</span>
                      </span>
                      <Badge tone={st.tone}>{st.label}</Badge>
                    </Link>
                    {a.status === "published" && (
                      <button type="button" className="btn ghost sm" aria-expanded={isOpen} aria-controls={`${uid}-${a.id}`} aria-label={`${isOpen ? "Свернуть результаты" : "Результаты"} статьи «${a.title}»`} onClick={() => toggle(a.id)}>
                        {isOpen ? "Свернуть" : "Результаты"} <span className="chev" aria-hidden="true">{"\u25BE"}</span>
                      </button>
                    )}
                  </div>
                  {isOpen && (
                    <div className="arow-detail" id={`${uid}-${a.id}`}>
                      <ArticleCard articleId={a.id} />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      </>}
    </>
  );
}
