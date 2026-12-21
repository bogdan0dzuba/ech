import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { ArticleStatus, ArticleSummary } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { isOwner } from "../roles";
import { errorText } from "../errors";
import { articleSiteNote } from "../repoAccess";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { articleDateCaption, needsDecision, releaseStatus, workBadge } from "../ui/status";
import "../styles/articles.css";
import { BlogStatusLine } from "./BlogConnect";
import { heldArticle } from "./articles/heldArticle";
import { promotionHold } from "./home/PromotionHome";

type Filter = "review" | "work" | "inactive" | "all";
const FILTERS: { id: Filter; label: string; match: (a: ArticleSummary) => boolean }[] = [
  { id: "review", label: "Ждут решения", match: needsDecision },
  { id: "work", label: "Подготовка", match: (a) => Boolean(a.auto_accept) || ["draft", "revision_requested", "approved", "scheduled", "awaiting_merge", "awaiting_page", "failed"].includes(a.status) },
  { id: "inactive", label: "Сняты и отклонены", match: (a) => a.status === "withdrawn" || a.status === "rejected" },
  { id: "all", label: "Все статусы", match: () => true },
];

const caption = (a: ArticleSummary) =>
  (a.status === "awaiting_merge" || a.status === "awaiting_page" || a.site_state?.kind === "published_note" ? articleSiteNote(a.site_state) : null) ??
  articleDateCaption(releaseStatus(a), a.publish_at, fmtDate, a.publish_target) ??
  `Обновлена: ${fmtDate(a.updated_at)}`;

const draftStatus = (s: ArticleStatus) => ["draft", "in_review", "revision_requested"].includes(s);
const draftNote = (s: ArticleStatus) => ({
  draft: "Материал еще не передан на согласование.",
  in_review: "Текст на согласовании у владельца проекта.",
  revision_requested: "По статье запрошены правки.",
} as Partial<Record<ArticleStatus, string>>)[s];

const AUTO_NOTE = "Выйдет сама после нашей проверки. До выхода ее можно вернуть на правки.";

/** Автоматическое принятие и отказ от него. Обратно режим включает команда: выключить его могла и она. */
function AutoAccept({ canDecide, onOff }: { canDecide: boolean; onOff: () => void }) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function off() {
    setBusy(true);
    setError(null);
    try {
      await api.turnOffAutoAccept();
      onOff();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }
  return (
    <section className="card stack" aria-label="Автоматическое принятие статей">
      <p className="small">Статьи выходят на сайт автоматически после нашей проверки, согласовывать каждую не нужно. До выхода статью можно открыть и вернуть на правки. Статьи о медицине, праве, финансах и безопасности ждут вашего решения.</p>
      {error && <Banner kind="crit">{error}</Banner>}
      {canDecide && (ask ? (
        <div className="row">
          <span className="small">Статьи, выход которых еще не начат, будут ждать вашего решения. Включить автоматический выход обратно сможет команда Echo AI.</span>
          <button className="btn sm" disabled={busy} onClick={() => void off()}>Да, согласовывать самому</button>
          <button className="btn ghost sm" disabled={busy} onClick={() => setAsk(false)}>Отмена</button>
        </div>
      ) : <div className="row"><button className="btn ghost sm" onClick={() => setAsk(true)}>Согласовывать статьи самому</button></div>)}
    </section>
  );
}

/** Вышедшие статьи и их результаты доступны в разделе «Опубликованы». */
export default function Articles() {
  const api = useApi();
  const q = useAsync(() => api.listArticles(), [api]);
  const auto = useAsync(() => api.getAutoAccept().catch(() => null), [api]);
  const session = useSessionOptional();
  const [params] = useSearchParams();
  const drafts = params.get("section") === "drafts";
  const [filter, setFilter] = useState<Filter | null>(null);

  if (q.status === "loading") return (<><PageHead title={drafts ? "Черновики" : "Статьи на согласовании и в работе"} /><LoadingBlock rows={5} label="Загружаем статьи" /></>);
  if (q.status === "error") return (<><PageHead title={drafts ? "Черновики" : "Статьи на согласовании и в работе"} /><ErrorState title="Не удалось загрузить статьи" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const items = q.data.filter((a) => a.status !== "published");
  const waiting = items.filter(needsDecision).length;
  const hold = session?.state.status === "ready" ? promotionHold(session.state.me) : null;
  const canDecide = session?.state.status === "ready" && isOwner(session.state.me) && !session.state.me.support;
  const autoOn = auto.status === "ready" && auto.data?.enabled === true;
  const turnedOff = auto.status === "ready" && auto.data?.turned_off === true;
  const selected = filter ?? (waiting && !hold ? "review" : "all");
  const f = FILTERS.find((x) => x.id === selected)!;
  const shown = items.filter((a) => drafts ? draftStatus(a.status) : f.match(a));
  const sub = hold
    ? {
      scheduled: "История статей и их статусы сохранены до начала работ.",
      paused: "История статей и их статусы сохранены на время паузы.",
      setup: "Здесь можно посмотреть сохраненные материалы. Согласование пока недоступно.",
      awaiting_payment: "До подтверждения оплаты статьи доступны только для просмотра.",
      completed: "Здесь сохранена история статей. Согласование завершено.",
    }[hold]
    : waiting > 0
        ? canDecide
          ? `${plural(waiting, "статья ждет", "статьи ждут", "статей ждут")} вашего решения.${turnedOff ? " Без вашего согласия ничего не публикуется." : ""}`
          : `${plural(waiting, "статья", "статьи", "статей")} на согласовании у владельца проекта.`
        : autoOn ? "Здесь видны статьи, которые готовятся к выходу."
        : canDecide ? "Вы утверждаете статью, потом она выходит по расписанию." : "Здесь видны статьи и их статусы.";
  return (
    <>
      {!hold && <BlogStatusLine />}
      <PageHead title={drafts ? "Черновики" : "Статьи на согласовании и в работе"} sub={drafts ? "Доступные материалы до утверждения. Откройте статью, чтобы прочитать текст и увидеть ее статус." : sub} />
      {autoOn && !hold && <AutoAccept canDecide={canDecide} onOff={() => { auto.retry(); q.retry(); }} />}
      {!drafts && <label className="article-filter">Статус статьи <select className="input" value={selected} onChange={(e) => setFilter(e.target.value as Filter)}>
        {FILTERS.map((x) => <option key={x.id} value={x.id}>{hold && x.id === "review" ? "На согласовании" : x.label} ({items.filter((a) => x.match(a)).length})</option>)}
      </select></label>}
      {shown.length === 0 ? (
        <EmptyState title={drafts ? "Доступных черновиков пока нет" : items.length === 0 ? "В работе пока нет статей" : "Нет статей с таким статусом"}>
          {drafts ? "Утвержденные материалы доступны во вкладке «В работе»." : items.length === 0 ? !hold && "Как только появится первая статья, она будет здесь." : "Выберите другой статус."}
        </EmptyState>
      ) : (
        <section className="alist article-work-list" aria-label="Статьи">
          <ul className="arows">
            {shown.map((a) => {
              const saved = hold ? heldArticle(a) : null;
              const st = saved?.badge ?? (!canDecide && needsDecision(a) ? heldArticle(a).badge : workBadge(a));
              return (
                <li key={a.id} className="arow">
                  <div className="wrow">
                    <Link className="wrow-link" to={`/articles/${a.id}${drafts ? "?section=drafts" : ""}`}>
                      <span className="wrow-main">
                        <span className="arow-title">{a.title}</span>
                        <span className="small muted">{drafts ? (a.auto_accept ? AUTO_NOTE : draftNote(a.status)) : saved?.caption ?? caption(a)}</span>
                      </span>
                      <Badge tone={st.tone}>{st.label}</Badge>
                    </Link>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </>
  );
}
