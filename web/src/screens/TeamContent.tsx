import { useEffect, useState, type ReactNode } from "react";
import { useApi } from "../api/context";
import type { Api, TeamArticleSummary } from "../api/types";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock } from "../ui/kit";
import { byDate, byTitle, channelName, channelsOf, FindAndSort, ListTools, PickRow, PlaceTag, titleHas } from "./articles/ListTools";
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

/** Дата с пояснением: вышла или только стоит в плане. У снятой и отклоненной это не обещание, поэтому просто дата. */
function publicationDate(article: TeamArticleSummary) {
  if (!article.publish_at || !Number.isFinite(Date.parse(article.publish_at))) return null;
  const word = article.status === "published" ? "Вышла" : groupOf(article) === "inactive" ? "Дата:" : "По плану";
  return `${word} ${fmtDate(article.publish_at)}`;
}

type Group = "published" | "ready" | "draft" | "failed" | "inactive" | "other";
const GROUPS: { id: Group; label: string; statuses: string[] }[] = [
  { id: "published", label: "Опубликованы", statuses: ["published"] },
  { id: "ready", label: "Ждут выхода", statuses: ["approved", "scheduled", "awaiting_merge", "awaiting_page"] },
  { id: "draft", label: "Черновики", statuses: ["draft", "in_review", "revision_requested"] },
  { id: "failed", label: "С ошибкой", statuses: ["failed"] },
  { id: "inactive", label: "Сняты и отклонены", statuses: ["withdrawn", "rejected"] },
  { id: "other", label: "Другие", statuses: [] },
];
const groupOf = (a: TeamArticleSummary): Group => GROUPS.find((g) => g.statuses.includes(a.status))?.id ?? "other";

type Sort = "new" | "old" | "title";
export interface Filters { group: Group | "all"; channel: string; query: string; sort: Sort }
export const NO_FILTERS: Filters = { group: "all", channel: "all", query: "", sort: "new" };

function Places({ article }: { article: TeamArticleSummary }) {
  const places = article.places ?? [];
  if (!places.length) return null;
  return (
    <ul className="place-tags" aria-label={`Где вышла «${article.title}»`}>
      {channelsOf(places.map((p) => p.channel)).map((c) => <li key={c}><PlaceTag channel={c} url={places.find((p) => p.channel === c)?.url ?? null} title={article.title} /></li>)}
    </ul>
  );
}

function ArticleRows({ articles, onOpen }: { articles: TeamArticleSummary[]; onOpen: (id: string) => void }) {
  return (
    <ul className="arows">
      {articles.map((article) => (
        <li key={article.id} className="arow brow">
          <div className="wrow-main">
            <button type="button" className="arow-title brow-open" onClick={() => onOpen(article.id)}>{article.title}</button>
            {publicationDate(article) && <span className="small muted">{publicationDate(article)}</span>}
          </div>
          <Places article={article} />
          <div className="brow-status"><ArticleStatus status={article.status} /></div>
        </li>
      ))}
    </ul>
  );
}

const nothingYet = <EmptyState title="Статей пока нет">Здесь появятся статьи этого сайта.</EmptyState>;

function ArticleList({ articles, filters, onFilters, onOpen }: { articles: TeamArticleSummary[]; filters: Filters; onFilters: (f: Filters) => void; onOpen: (id: string) => void }) {
  if (!articles.length) return nothingYet;
  const set = (part: Partial<Filters>) => onFilters({ ...filters, ...part });
  const channels = channelsOf(articles.flatMap((a) => (a.places ?? []).map((p) => p.channel)));
  const groups = GROUPS.filter((g) => articles.some((a) => groupOf(a) === g.id));
  // Список мог обновиться: пропавшая площадка или статус не должны прятать все статьи без видимой причины.
  const channel = channels.includes(filters.channel) ? filters.channel : "all";
  const group = groups.some((g) => g.id === filters.group) ? filters.group : "all";
  const inGroup = (a: TeamArticleSummary, g: Group | "all") => g === "all" || groupOf(a) === g;
  const inChannel = (a: TeamArticleSummary, c: string) => c === "all" || Boolean(a.places?.some((p) => p.channel === c));
  const found = articles.filter((a) => titleHas(a.title, filters.query));
  // Число на кнопке: сколько статей она покажет вместе с остальными условиями.
  const groupCount = (g: Group | "all") => found.filter((a) => inGroup(a, g) && inChannel(a, channel)).length;
  const channelCount = (c: string) => found.filter((a) => inGroup(a, group) && inChannel(a, c)).length;
  const shown = found.filter((a) => inGroup(a, group) && inChannel(a, channel))
    .sort((a, b) => (filters.sort === "title" ? byTitle(a, b) : byDate(a.publish_at, b.publish_at, filters.sort)));
  return (
    <section className="alist" aria-label="Статьи">
      <ListTools>
        <FindAndSort query={filters.query} onQuery={(query) => set({ query })} sort={filters.sort} onSort={(sort) => set({ sort })}
          sorts={[{ id: "new", label: "Сначала новые" }, { id: "old", label: "Сначала старые" }, { id: "title", label: "По названию" }]} />
        <PickRow label="Статус статьи" value={group} onChange={(g) => set({ group: g })}
          options={[{ id: "all" as const, label: "Все", count: groupCount("all") }, ...groups.map((g) => ({ id: g.id, label: g.label, count: groupCount(g.id) }))]} />
        {channels.length > 0 && <PickRow label="Площадка" value={channel} onChange={(c) => set({ channel: c })}
          options={[{ id: "all", label: "Все площадки", count: channelCount("all") }, ...channels.map((c) => ({ id: c, label: channelName(c), count: channelCount(c) }))]} />}
      </ListTools>
      {shown.length ? <ArticleRows articles={shown} onOpen={onOpen} /> : (
        <div className="alist-empty">По выбранным условиям статей нет. <button type="button" className="btn sm" onClick={() => set({ group: "all", channel: "all", query: "" })}>Показать все</button></div>
      )}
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
          <Places article={result.article} />
          <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{result.article.text}</div>
        </article>
      )}
    </section>
  );
}

export interface TeamPlace {
  view: "overview" | "articles";
  article: string | null;
}

/** Просмотр статей общего сайта без действий владельца. Открытое место и отбор хранит родитель: они переживают повторную проверку доступа. */
export function TeamContent({ data, place, onPlace, filters, onFilters, children }: {
  data: Awaited<ReturnType<Api["teamOverview"]>>;
  place: TeamPlace;
  onPlace: (place: TeamPlace) => void;
  filters: Filters;
  onFilters: (filters: Filters) => void;
  children?: ReactNode;
}) {
  const { view, article: selected } = place;
  const open = (id: string) => onPlace({ view: "articles", article: id });
  const change = (next: TeamPlace["view"]) => onPlace({ view: next, article: null });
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
            {data.articles.length ? <div className="alist"><ArticleRows articles={data.articles.slice(0, 3)} onOpen={open} /></div> : nothingYet}
          </section>
        </>
      )}
      {view === "articles" && (selected && available
        ? <ArticleDetail key={`${data.id}:${selected}`} projectId={data.id} articleId={selected} onBack={() => change("articles")} />
        : <ArticleList articles={data.articles} filters={filters} onFilters={onFilters} onOpen={open} />)}
    </div>
  );
}
