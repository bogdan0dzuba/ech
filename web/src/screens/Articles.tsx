import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { ArticleSummary, PlanChannel } from "../api/types";
import { useSessionOptional, useTeam } from "../auth/session";
import { clientDecides as clientReviews, decides, isSeat } from "../roles";
import { errorText } from "../errors";
import { articleSiteNote } from "../repoAccess";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { articleDateCaption, AUTO_ACCEPT_BADGE, needsDecision, releaseStatus, releaseStopLink, releaseStopText, workBadge } from "../ui/status";
import "../styles/articles.css";
import { BlogStatusLine } from "./BlogConnect";
import { byDate, byTitle, FindAndSort, ListTools, PickRow, titleHas, useKeptQuery } from "./articles/ListTools";
import { ApproveAll } from "./articles/ApproveAll";
import { editsDrafts } from "./articles/Announcements";
import { channelLabel } from "./articles/channelLabel";
import { heldArticle } from "./articles/heldArticle";
import { SignatureDialog } from "./articles/Signatures";
import { ArticleCard } from "./ArticleView";
import { promotionHold } from "./home/PromotionHome";

type Filter = "review" | "work" | "inactive" | "all";
const FILTERS: { id: Filter; label: string; match: (a: ArticleSummary) => boolean }[] = [
  { id: "review", label: "Ждут решения", match: needsDecision },
  { id: "work", label: "Подготовка", match: (a) => Boolean(a.auto_accept) || ["draft", "revision_requested", "approved", "scheduled", "awaiting_merge", "awaiting_page", "failed"].includes(a.status) },
  { id: "inactive", label: "Сняты и отклонены", match: (a) => a.status === "withdrawn" || a.status === "rejected" },
  { id: "all", label: "Все", match: () => true },
];

type Sort = "updated" | "date" | "title";
const SORTS: { id: Sort; label: string }[] = [
  { id: "updated", label: "Сначала измененные недавно" },
  { id: "date", label: "Сначала ближайший выход" },
  { id: "title", label: "По названию" },
];

const caption = (a: ArticleSummary) =>
  (a.status === "awaiting_merge" || a.status === "awaiting_page" || a.site_state?.kind === "published_note" ? articleSiteNote(a.site_state) : null) ??
  articleDateCaption(releaseStatus(a), a.publish_at, fmtDate, a.publish_target, a.waits_numbers, a.stopped) ??
  `Обновлена: ${fmtDate(a.updated_at)}`;

/** Площадки статьи: текст любой открывается в один клик на месте. */
function Places({ a, list, open, onOpen }: { a: ArticleSummary; list: PlanChannel[]; open: string | null; onOpen: (channel: string, button: HTMLElement) => void }) {
  if (!list.length) return null;
  return (
    <div className="places" role="group" aria-label={`Площадки: ${a.title}`}>
      {list.map((c) => (
        <button key={c.channel} type="button" className="btn sm" aria-expanded={open === c.channel} aria-controls={open === c.channel ? `open-${a.id}` : undefined} onClick={(e) => onOpen(c.channel, e.currentTarget)}>
          {channelLabel(c)}{c.channel !== "site" && c.state === "waits" && <span className="place-wait">ждет вас</span>}
        </button>
      ))}
    </div>
  );
}

/** Автоматический выход статей: владелец проекта включает и выключает его сам. */
function AutoAccept({ on, stopped, onChange }: { on: boolean; stopped: boolean; onChange: () => void }) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function change() {
    setBusy(true);
    setError(null);
    try {
      await api.setAutoAccept(!on);
      setAsk(false);
      onChange();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  if (!ask) return <button className={`btn sm${on ? " ghost" : ""}`} onClick={() => setAsk(true)}>{on ? "Согласовывать статьи самому" : "Включить автоматический выход"}</button>;
  return (
    <div className="article-ask">
      <p className="small">{on
        ? "Статьи, выход которых еще не начат, будут ждать вашего решения. Включить автоматический выход снова можно здесь же."
        : `Статьи будут выходить на сайт сами после проверки${stopped ? ", когда уйдет причина, названная выше" : ""}, до выхода их можно вернуть на правки. Сами начнут выходить и готовые статьи, по которым вы еще не принимали решения. Статьи о медицине, праве, финансах и безопасности и старые статьи без отметки о теме по-прежнему ждут вас. Вернуть согласование можно здесь же.`}</p>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary sm" disabled={busy} onClick={() => void change()}>{on ? "Да, согласовывать самому" : "Да, включить"}</button>
        <button className="btn ghost sm" disabled={busy} onClick={() => setAsk(false)}>Отмена</button>
      </div>
    </div>
  );
}

/** Вышедшие статьи и их результаты доступны в разделе «Опубликованы». */
export default function Articles() {
  const api = useApi();
  const q = useAsync(() => api.listArticles(), [api]);
  const auto = useAsync(() => api.getAutoAccept().catch(() => null), [api]);
  const session = useSessionOptional();
  const team = useTeam();
  const [filter, setFilter] = useState<Filter | null>(null);
  const [query, setQuery] = useKeptQuery("work");
  const [sort, setSort] = useState<Sort>("updated");
  const [problem, setProblem] = useState<string | null>(null); // живет здесь: на время загрузки списка кнопка исчезает
  const [open, setOpen] = useState<{ id: string; channel: string } | null>(null);
  const [signs, setSigns] = useState(false);
  const [signed, setSigned] = useState(0); // подписи сменили: открытая статья читается заново
  const [fresh, setFresh] = useState<{ from: ArticleSummary[]; items: ArticleSummary[] } | null>(null);
  // Открыли другую статью, выше закрылась прежняя: нажатая кнопка остается на том же месте экрана.
  const held = useRef<{ button: HTMLElement; top: number } | null>(null);
  useLayoutEffect(() => {
    const h = held.current;
    held.current = null;
    const shift = h?.button.isConnected ? h.button.getBoundingClientRect().top - h.top : 0;
    if (shift) window.scrollBy(0, shift);
  }, [open]);

  if (q.status === "loading") return (<><PageHead title="Статьи до публикации" /><LoadingBlock rows={5} label="Загружаем статьи" /></>);
  if (q.status === "error") return (<><PageHead title="Статьи до публикации" /><ErrorState title="Не удалось загрузить статьи" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const listed = q.data;
  // статью изменили в открытой строке: метки обновляем, не закрывая ее и не теряя место в списке
  const refresh = () => {
    const place = new Map(listed.map((a, i) => [a.id, i]));
    api.listArticles().then((next) => setFresh({ from: listed, items: [...next].sort((a, b) => (place.get(a.id) ?? -1) - (place.get(b.id) ?? -1)) }), () => undefined);
  };
  const items = (fresh?.from === listed ? fresh.items : listed).filter((a) => a.status !== "published" || a.id === open?.id);
  const mine = items.filter(needsDecision);
  const waiting = mine.length;
  const hold = session?.state.status === "ready" ? promotionHold(session.state.me) : null;
  const canDecide = session?.state.status === "ready" && decides(session.state.me);
  const byClient = session?.state.status === "ready" && clientReviews(session.state.me);
  const autoOn = auto.status === "ready" && auto.data?.enabled === true;
  const canEnable = auto.status === "ready" && auto.data?.can_enable === true;
  const seat = session?.state.status === "ready" && isSeat(session.state.me);
  // место не готово: об этом говорит строка подключения с кнопкой, второй раз не повторяем
  const stopped = auto.status === "ready" ? auto.data?.stopped ?? null : null;
  const stopText = stopped && releaseStopText(stopped, auto.status === "ready" ? auto.data?.stopped_index : null, fmtDate);
  const stopLink = stopped && releaseStopLink(stopped, team);
  const maySign = !hold && session?.state.status === "ready" && editsDrafts(session.state.me);
  const readsOnly = session?.state.status === "ready" && !editsDrafts(session.state.me);
  const clientDecides = canEnable || (auto.status === "ready" && auto.data?.turned_off === true);
  const selected = filter ?? (waiting && !hold ? "review" : "all");
  const f = FILTERS.find((x) => x.id === selected)!;
  const found = items.filter((a) => titleHas(a.title, query));
  const shown = found.filter((a) => f.match(a) || a.id === open?.id); // решение по открытой статье не прячет ее из-под рук
  // Пустые отборы не показываем. Остался один вид статей: выбирать не из чего.
  const picks = FILTERS.filter((x) => x.id === "all" || x.id === selected || items.some(x.match))
    .map((x) => ({ id: x.id, label: hold && x.id === "review" ? "На согласовании" : x.label, count: found.filter((a) => x.match(a)).length }));
  if (sort === "title") shown.sort(byTitle);
  // Снятая и отклоненная не выйдут: они после тех, у кого выход впереди.
  const out = (a: ArticleSummary) => Number(a.status === "withdrawn" || a.status === "rejected");
  if (sort === "date") shown.sort((a, b) => out(a) - out(b) || byDate(a.publish_at, b.publish_at, "old"));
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
          ? `${plural(waiting, "статья ждет", "статьи ждут", "статей ждут")} вашего решения.${clientDecides ? " Без вашего согласия ничего не публикуется." : ""}`
          : `${plural(waiting, "статья", "статьи", "статей")} на согласовании у ${byClient ? "клиента" : "владельца проекта"}.`
        : stopped ? (stopped === "place" && !seat ? null : stopText)
        : autoOn ? "Статьи выходят на сайт сами после проверки."
        : canDecide ? "Вы утверждаете статью, потом она выходит по расписанию." : "Здесь видны статьи и их статусы.";
  return (
    <>
      {!hold && !seat && auto.status !== "loading" && <BlogStatusLine covered={stopped !== null && stopped !== "place"} />}
      <PageHead title="Статьи до публикации" />
      <section className="article-bar" aria-label="Согласование статей">
        {sub && <p data-release-stop={!hold && waiting === 0 ? stopped ?? undefined : undefined}>{sub}</p>}
        {!hold && waiting > 0 && stopped && stopped !== "place" && <p data-release-stop={stopped}>{stopText}</p>}
        {!hold && stopLink && canDecide && <Link className="btn sm" to={stopLink}>Подробнее</Link>}
        {canDecide && !hold && <>
          <ApproveAll items={mine} hidden={mine.some((a) => !shown.includes(a))} onDone={(text) => { setProblem(text); q.retry(); }} />
          {(autoOn || canEnable) && <AutoAccept on={autoOn} stopped={stopped !== null} onChange={() => { auto.retry(); q.retry(); }} />}
        </>}
        {!hold && readsOnly && items.length > 0 && <p className="small muted">Тексты, подписи и картинки меняет владелец проекта.</p>}
        {problem && <Banner kind="crit">{problem}</Banner>}
      </section>
      {(items.length > 0 || maySign) && <ListTools>
        <div className="find-signs">
          {(items.length > 1 || query) && <FindAndSort query={query} onQuery={setQuery} sort={sort} sorts={SORTS} onSort={setSort} />}
          {maySign && <button type="button" className="btn" onClick={() => setSigns(true)}>Подписи и призывы</button>}
        </div>
        {picks.length > 2 && <PickRow label="Статус статьи" value={selected} onChange={setFilter} options={picks} />}
      </ListTools>}
      {shown.length === 0 ? (
        <EmptyState title={query.trim() && items.length ? "Такой статьи нет" : items.length === 0 ? "Статей до публикации пока нет" : "Нет статей с таким статусом"}>
          {query.trim() && items.length ? "Измените запрос или выберите другой статус." : items.length === 0 ? !hold && "Новые статьи появятся здесь до выхода. Вышедшие смотрите во вкладке «Опубликованы»." : "Выберите другой статус."}
        </EmptyState>
      ) : (
        <section className="alist article-work-list" aria-label="Статьи">
          <ul className="arows">
            {shown.map((a) => {
              const saved = hold ? heldArticle(a) : null;
              const st = saved?.badge ?? (!canDecide && needsDecision(a) ? heldArticle(a).badge : workBadge(a));
              const at = open?.id === a.id ? open.channel : null;
              return (
                <li key={a.id} className="arow" data-open={at !== null}>
                  <div className="wrow">
                    <Link className="wrow-link" to={`/articles/${a.id}`}>
                      <span className="wrow-main">
                        <span className="arow-title">{a.title}</span>
                        <span className="small muted">{saved?.caption ?? caption(a)}</span>
                      </span>
                      {st !== AUTO_ACCEPT_BADGE && <Badge tone={st.tone}>{st.label}</Badge>}
                    </Link>
                    <Places a={a} open={at} list={(a.channels ?? []).filter((c) => !hold || c.channel === "site")} onOpen={(channel, button) => {
                      held.current = { button, top: button.getBoundingClientRect().top };
                      setOpen(at === channel ? null : { id: a.id, channel });
                    }} />
                  </div>
                  {at && <div className="arow-open" id={`open-${a.id}`}><ArticleCard id={a.id} channel={at} stamp={signed} embedded onChange={refresh} /></div>}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {signs && <SignatureDialog onClose={() => setSigns(false)} onSaved={() => setSigned((n) => n + 1)} />}
    </>
  );
}
