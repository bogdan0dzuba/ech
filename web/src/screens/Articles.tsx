import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { ArticleStatus } from "../api/types";
import { errorText } from "../errors";
import { articleSiteNote } from "../repoAccess";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { articleBadge, articleDateCaption } from "../ui/status";
import { BlogStatusLine } from "./BlogConnect";

type Filter = "review" | "work" | "published" | "all";
const FILTERS: { id: Filter; label: string; match: (s: ArticleStatus) => boolean }[] = [
  { id: "review", label: "Ждут решения", match: (s) => s === "in_review" },
  { id: "work", label: "В работе", match: (s) => ["draft", "revision_requested", "approved", "scheduled", "awaiting_merge", "awaiting_page", "failed", "withdrawn"].includes(s) },
  { id: "published", label: "Опубликованные", match: (s) => s === "published" },
  { id: "all", label: "Все", match: () => true },
];

export default function Articles() {
  const api = useApi();
  const q = useAsync(() => api.listArticles(), [api]);
  const [filter, setFilter] = useState<Filter>("review");

  if (q.status === "loading") return (<><PageHead title="Статьи на согласовании и в работе" /><LoadingBlock rows={5} label="Загружаем статьи" /></>);
  if (q.status === "error") return (<><PageHead title="Статьи на согласовании и в работе" /><ErrorState title="Не удалось загрузить статьи" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const items = q.data;
  const f = FILTERS.find((x) => x.id === filter)!;
  const shown = items.filter((a) => f.match(a.status));
  const waiting = items.filter((a) => a.status === "in_review").length;
  return (
    <>
      <BlogStatusLine />
      <PageHead title="Статьи на согласовании и в работе" sub={waiting > 0 ? `${plural(waiting, "статья ждет", "статьи ждут", "статей ждут")} вашего решения. Без вашего согласия ничего не публикуется.` : "Вы утверждаете статью, потом она выходит по расписанию."} />
      <div className="tabs" role="tablist" aria-label="Фильтр статей">
        {FILTERS.map((x) => {
          const n = items.filter((a) => x.match(a.status)).length;
          return (
            <button key={x.id} role="tab" aria-selected={filter === x.id} onClick={() => setFilter(x.id)}>
              {x.label} <span className="faint">{n}</span>
            </button>
          );
        })}
      </div>
      {shown.length === 0 ? (
        <EmptyState title={items.length === 0 ? "Статей пока нет" : "В этом разделе пусто"}>
          {items.length === 0 ? "Как только появится первая статья на утверждение, она будет здесь." : "Выберите другой раздел."}
        </EmptyState>
      ) : (
        <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {shown.map((a) => {
            const st = articleBadge(a.status, a.publish_target);
            return (
              <li key={a.id}>
                <Link className="list-item row-link" to={`/articles/${a.id}`}>
                  <div className="grow">
                    <div className="title">{a.title}</div>
                    <div className="small muted">
                      {(a.status === "awaiting_merge" || a.status === "awaiting_page" || a.site_state?.kind === "published_note" ? articleSiteNote(a.site_state) : null) ??
                        articleDateCaption(a.status, a.publish_at, fmtDate, a.publish_target) ??
                        `Обновлена: ${fmtDate(a.updated_at)}`}
                    </div>
                  </div>
                  <Badge tone={st.tone}>{st.label}</Badge>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}
