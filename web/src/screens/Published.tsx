import { atLeast, hasUnnamed, UNNAMED_WHY } from "../unnamed";
import { useEffect, useId, useState } from "react";
import { useApi } from "../api/context";
import { Link } from "react-router-dom";
import { useSiteOff } from "../auth/session";
import type { ArticleVisits, ArticleWorks, PublishedItem, PublishedResultItem } from "../api/types";
import { errorText } from "../errors";
import { Hint } from "../ui/Hint";
import { KpiRow, KpiTile } from "../ui/KpiTile";
import { Segmented } from "../ui/Segmented";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import "../styles/articles.css";
import ArticleCard from "./articles/ArticleCard";
import { byDate, byTitle, channelName, channelsOf, FindAndSort, ListTools, PickRow, PlaceTag, titleHas, useKeptQuery } from "./articles/ListTools";
import { cell, fmtInt, fmtPos, indexShort, SPAN_TEXT, systemState, SYSTEM_LABEL, totals, windowOf, type Cell, type Span, type System } from "./articles/cardView";

/** Вышедшие материалы: дата, площадка, ссылка (Issue #317) и результаты по статьям в поиске (Issue #453). Подробности статьи
 * открываются по запросу (Issue 865). Результаты грузятся отдельно: сбой не прячет сам список. */
export default function Published() {
  return (
    <>
      <PageHead title="Вышедшие материалы" />
      <PublishedList />
    </>
  );
}

type SortKey = "new" | "old" | "title" | "clicks" | "impressions" | "visits";

// Дату фильтра показываем по Москве, как fmtDate. Даты снимков источников остаются в UTC.
const moscowDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit" });
function publicationFilterDay(value: string | null): string | null {
  const time = value ? Date.parse(value) : NaN;
  if (!Number.isFinite(time)) return null;
  const parts = moscowDay.formatToParts(time);
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}


function NumCell({ c, label, pos, wide }: { c: Cell; label: string; pos?: boolean; wide?: boolean }) {
  return (
    <div className={`arow-cell num${wide ? " arow-three" : ""}`} data-label={label} title={c.title}>
      {c.value !== null ? (pos ? fmtPos(c.value) : fmtInt(c.value)) : <span className="muted">{c.note || "нет данных"}</span>}
    </div>
  );
}

const NO_WORKS: Record<Exclude<ArticleWorks["status"], "no_data">, (w: ArticleWorks) => string> = {
  early: (w) => `Какие статьи работают у вас лучше, начнем сравнивать, когда ${plural(w.need, "статья пробудет", "статьи пробудут", "статей пробудут")} в поиске по три месяца.`,
  quiet: () => "Какие статьи работают у вас лучше, пока не видно: людей из поиска на них мало или статьи похожи между собой.",
  ok: () => "Заметной разницы между видами ваших статей пока нет.",
};

/** Какие статьи у клиента работают лучше (Issue #2070). То же слово получают авторы тем и статей. Сайт отключен: статей не
    пишем, и строка только о том, что видно. Сбой или нет данных: строки нет, списку статей она не мешает. */
function Works({ off }: { off: boolean }) {
  const api = useApi();
  const res = useAsync(() => api.getArticleWorks(), [api]);
  if (res.status !== "ready" || res.data.status === "no_data") return null;
  const w = res.data;
  if (w.more.length + w.less.length > 0) {
    return (
      <p data-role="article-works">
        {w.more.length > 0 && <><b>У вас лучше работают {w.more.join(", ")}{off ? "." : ":"}</b>{!off && " будем чаще брать такие темы."} </>}
        {w.less.length > 0 && <>Слабее работают {w.less.join(", ")}{off ? "." : ": будем брать их реже."}</>}
      </p>
    );
  }
  return <p className="small muted" data-role="article-works">{NO_WORKS[w.status as keyof typeof NO_WORKS](w)}{!off && " Пока пишем разные."}</p>;
}

/** Список без шапки: его же показывает вкладка «Страницы и статьи» в Аналитике. */
export function PublishedList({ tab = "published" }: { tab?: "published" | "analytics" }) {
  const off = useSiteOff();
  const api = useApi();
  const q = useAsync(() => api.listPublished(), [api]);
  const res = useAsync(() => api.listPublishedResults(), [api]);
  const [system, setSystem] = useState<System | null>(null);
  const [span, setSpan] = useState<Span>("after28");
  const [sort, setSort] = useState<SortKey>("new");
  const [picked, setChannel] = useState("all");
  const [query, setQuery] = useKeptQuery(tab);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [visitsEnabled, setVisitsEnabled] = useState(false);
  const [visitPeriod, setVisitPeriod] = useState<"28" | "90">("28");
  const [visits, setVisits] = useState<ArticleVisits | null>(null);
  const [visitError, setVisitError] = useState(false);
  const [visitAttempt, setVisitAttempt] = useState(0);
  const [minVisits, setMinVisits] = useState("");
  useEffect(() => {
    if (!visitsEnabled) return;
    let active = true;
    setVisits(null);
    setVisitError(false);
    api.getArticleVisits(visitPeriod).then((data) => { if (active) setVisits(data); }, () => { if (active) setVisitError(true); });
    return () => { active = false; };
  }, [api, visitsEnabled, visitPeriod, visitAttempt]);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const uid = useId();
  const results = res.status === "ready" ? res.data : undefined;

  if (q.status === "loading") return <LoadingBlock rows={4} label="Загружаем вышедшие материалы" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить список" hint={errorText(q.error)} onRetry={q.retry} />;
  const { items } = q.data;
  if (items.length === 0) return <EmptyState title="Пока ничего не вышло">{off ? null : <>Как только первая статья выйдет на сайт или в канал, она появится здесь со ссылкой.</>}</EmptyState>;

  // Пока по Яндексу чисел нет, выбирать не из чего: список показывает Google и называет его в колонках.
  const hasYandex = systemState(results, "yandex").ok;
  const sys: System = !hasYandex ? "google" : (system ?? (systemState(results, "google").ok ? "google" : "yandex"));
  const state = systemState(results, sys);
  // Результаты относятся к конкретному адресу, а не только к статье. Не переносим числа на другую публикацию.
  const rowResult = (it: PublishedItem): PublishedResultItem | undefined => {
    if (it.channel !== "site" || it.withdrawn || !it.url || !it.published_at) return undefined;
    const time = Date.parse(it.published_at);
    if (!Number.isFinite(time)) return undefined;
    const day = new Date(time).toISOString().slice(0, 10);
    const found = results?.items.filter((r) => r.article_id === it.article_id && r.url === it.url && r.published_on === day) ?? [];
    return found.length === 1 ? found[0] : undefined;
  };
  const forSite = [...new Map(items.map(rowResult).filter((x): x is PublishedResultItem => !!x).map((r) => [r.publication_id, r])).values()];
  const tot = totals(forSite, sys, span);
  const known = forSite.filter((r) => indexShort(r) !== "unknown");
  const inYandex = known.filter((r) => indexShort(r) === "yes").length;
  const metric = (it: PublishedItem, f: "clicks" | "impressions"): number | null => {
    const r = rowResult(it);
    return r ? cell(windowOf(r, sys, span), f, fmtDate).value : null;
  };
  const visitCount = (it: PublishedItem): number | null => {
    if (!visits || visits.period !== visitPeriod || visits.status !== "ok" || it.channel !== "site" || it.withdrawn || !it.url || !it.published_at) return null;
    const time = Date.parse(it.published_at);
    if (!Number.isFinite(time)) return null;
    const day = new Date(time).toISOString().slice(0, 10);
    const samePublications = items.filter((p) => p.channel === "site" && !p.withdrawn && p.url === it.url && p.published_at && Number.isFinite(Date.parse(p.published_at)) && new Date(p.published_at).toISOString().slice(0, 10) === day);
    if (samePublications.length !== 1) return null;
    const matches = visits.items.filter((r) => {
      const articleId = (r as typeof r & { article_id?: string }).article_id;
      return r.url === it.url && r.published_on === day && (articleId === undefined || articleId === it.article_id);
    });
    const n = matches.length === 1 ? matches[0].visits : null;
    return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : null;
  };
  const unnamed = { visits: visits?.unnamed ?? 0 };
  const channels = channelsOf(items.map((item) => item.channel));
  const channel = channels.includes(picked) ? picked : "all";
  const datesInvalid = Boolean(from && to && from > to);
  const waitingForVisits = minVisits !== "" && (!visits || visits.period !== visitPeriod || visits.status !== "ok");
  const matching = items.filter((item) => {
    if (datesInvalid || waitingForVisits || !titleHas(item.title, query)) return false;
    if (minVisits !== "") {
      const count = visitCount(item), min = Number(minVisits);
      if (!Number.isFinite(min) || min < 0 || count === null || count < min) return false;
    }
    if (!from && !to) return true;
    const day = publicationFilterDay(item.published_at);
    return day !== null && (!from || day >= from) && (!to || day <= to);
  });
  const filtered = matching.filter((item) => channel === "all" || item.channel === channel);
  const articlesIn = (list: PublishedItem[]) => new Set(list.map((item) => item.article_id)).size;
  const ordered = [...filtered].sort((a, b) => {
    if (sort === "title") return byTitle(a, b);
    if (sort === "new" || sort === "old") return byDate(a.published_at, b.published_at, sort);
    const x = sort === "visits" ? visitCount(a) : metric(a, sort), y = sort === "visits" ? visitCount(b) : metric(b, sort);
    return x === null && y === null ? 0 : x === null ? 1 : y === null ? -1 : y - x;
  });
  const more = Boolean(from || to || minVisits);
  const groups = new Map<string, PublishedItem[]>();
  for (const item of ordered) groups.set(item.article_id, [...(groups.get(item.article_id) ?? []), item]);
  const toggle = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const pending = res.status === "loading";
  const hidden = forSite.some((r) => Object.values(r.windows).some((w) => w.status === "support_hidden"));
  const failed = res.status === "error";

  return (
    <div className="stack">
      <div className="article-search" role="group" aria-label="Показы и переходы из поиска">
          <div className="seg-group">
            {hasYandex && <>
              <span className="seg-cap">Система</span>
              <Segmented label="Система поиска" size="sm" value={sys} onChange={setSystem} options={[{ id: "google", label: "Google" }, { id: "yandex", label: "Яндекс" }]} />
            </>}
            <span className="seg-cap">После выхода каждой статьи</span>
            <Segmented label="Период после выхода" size="sm" value={span} onChange={setSpan} options={[{ id: "after7", label: "7 дней" }, { id: "after28", label: "28 дней" }]} />
            <Hint>Числа считаются за первые 7 или 28 дней после выхода каждой статьи, поэтому статьи разного возраста сравнимы.{hasYandex ? " Яндекс и Google не складываются: у них разный способ счета." : ""}</Hint>
          </div>
      </div>
      <KpiRow label="Итоги по вышедшим статьям">
        <KpiTile label="Вышло статей" value={fmtInt(new Set(items.map((i) => i.article_id)).size)} foot="разных статей, на сайте и в каналах" data={{ metric: "published" }} />
        <KpiTile
          label="В поиске Яндекса"
          value={known.length ? `${inYandex} из ${known.length}` : "нет данных"}
          foot="Яндекс Вебмастер, статьи на сайте"
          busy={pending}
          warn={!pending && !known.length ? (failed ? "результаты не загрузились" : "состояние страниц еще не проверено") : undefined}
          data={{ metric: "yandex-index" }}
        />
        <KpiTile
          label={`Показы ${SYSTEM_LABEL[sys]}`}
          value={tot.impressions === null ? "нет данных" : fmtInt(tot.impressions)}
          foot={state.ok ? `${SPAN_TEXT[span]}; статей с готовыми данными: ${tot.counted} из ${tot.total}` : off ? undefined : `${SYSTEM_LABEL[sys]}: ${state.reason}`}
          busy={pending}
          warn={!pending && state.ok && tot.counted === 0 ? (failed ? "результаты не загрузились" : hidden && sys === "google" ? "видит только тот, кто ведет сайт" : off ? undefined : "данные появятся, когда закончится период после выхода") : undefined}
          data={{ metric: "impressions" }}
        />
        <KpiTile
          label={`Переходы ${SYSTEM_LABEL[sys]}`}
          value={tot.clicks === null ? "нет данных" : fmtInt(tot.clicks)}
          foot={state.ok ? "нажатия на страницу в результатах поиска" : off ? undefined : `${SYSTEM_LABEL[sys]}: ${state.reason}`}
          busy={pending}
          data={{ metric: "clicks" }}
        />
      </KpiRow>
      {tab === "analytics" && <Works off={off} />}

      <section className="alist" aria-label="Вышедшие материалы">
        <ListTools>
          <FindAndSort query={query} onQuery={setQuery} sort={sort} onSort={setSort} sorts={[
            { id: "new", label: "Сначала новые" }, { id: "old", label: "Сначала старые" }, { id: "title", label: "По названию" },
            { id: "clicks", label: "По переходам" }, { id: "impressions", label: "По показам" }, ...(visitsEnabled ? [{ id: "visits" as const, label: "По визитам" }] : [])]} />
          <PickRow label="Площадка" value={channel} onChange={setChannel} options={[
            { id: "all", label: "Все площадки", count: articlesIn(matching) },
            ...channels.map((c) => ({ id: c, label: channelName(c), count: articlesIn(matching.filter((item) => item.channel === c)) }))]} />
          {(channel !== "all" || query || more) && (
            <button type="button" className="btn sm" onClick={() => { setChannel("all"); setQuery(""); setFrom(""); setTo(""); setMinVisits(""); }}>Сбросить фильтры</button>
          )}
          {(channel !== "all" || query || more) && <p className="small muted">Итоги выше по всем публикациям, фильтры меняют только список.</p>}
        </ListTools>
        <details className="article-more">
          <summary>Дата выхода и визиты{more ? " · отбор включен" : ""}</summary>
        <div className="article-filters">
          <div className="article-filter-grid" role="group" aria-label="Дата выхода">
            <label>Дата выхода с <input className="input" type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
            <label>Дата выхода по <input className="input" type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          </div>
          <p className="small muted">Даты по Москве.</p>
          <div className="article-visits" role="group" aria-label="Визиты из поиска по данным Метрики">
            <strong>Визиты из поиска на сайт</strong>
            <p className="small muted">Яндекс Метрика, без роботов, за общий период. Это не просмотры публикаций в каналах.</p>
            {!visitsEnabled ? (
              <button type="button" className="btn sm" onClick={() => setVisitsEnabled(true)}>Загрузить визиты</button>
            ) : (
              <>
                <div className="article-filter-grid">
                  <label>Период визитов
                    <select className="input" value={visitPeriod} onChange={(e) => setVisitPeriod(e.target.value as "28" | "90")}>
                      <option value="28">Последние 28 дней</option>
                      <option value="90">Последние 90 дней</option>
                    </select>
                  </label>
                  <label>Минимум визитов <input className="input" type="number" min="0" step="1" value={minVisits} onChange={(e) => setMinVisits(e.target.value)} /></label>
                  {(visitError || (visits?.period === visitPeriod && visits.status === "no_data")) && <button type="button" className="btn sm" onClick={() => setVisitAttempt((n) => n + 1)}>Повторить загрузку визитов</button>}
                </div>
                <span role="status" className="small muted">{visitError ? "Не удалось загрузить визиты." : !visits || visits.period !== visitPeriod ? "Загружаем визиты." : visits.status !== "ok" ? "За этот период нет полных данных о визитах." : `Визиты с ${fmtDate(visits.from)} по ${fmtDate(visits.to)}.${hasUnnamed(unnamed, "visits") ? ` ${UNNAMED_WHY}, поэтому визитов может быть больше.` : ""}`}</span>
              </>
            )}
          </div>
        </div>
        </details>
        {res.status === "error" && (
          <div className="alist-empty small muted">
            Результаты не загрузились. <button type="button" className="btn sm" onClick={res.retry}>Повторить</button>
          </div>
        )}
        {!state.ok && results && !off && <div className="alist-empty small muted">{SYSTEM_LABEL[sys]}: {state.reason}. Чисел по этой системе пока нет.</div>}
        <div className="arow-head" aria-hidden="true">
          <span>Статья</span>
          <span>В Яндексе</span>
          <span className="num">Показы {SYSTEM_LABEL[sys]}</span>
          <span className="num">Переходы {SYSTEM_LABEL[sys]}</span>
          <span className="num">Позиция {SYSTEM_LABEL[sys]}</span>
          <span />
        </div>
        {datesInvalid ? <p role="alert" className="alist-empty">Дата начала должна быть не позже даты окончания.</p> : waitingForVisits ? <p className="small">{visitError || visits?.status === "no_data" ? "Фильтр визитов недоступен. Очистите минимум или повторите загрузку." : "Ждем данные для фильтра визитов."}</p> : ordered.length === 0 && <p className="small">По выбранным условиям публикаций нет.</p>}
        <ul className="arows" aria-label="Вышедшие материалы">
          {[...groups.entries()].map(([articleId, publications]) => {
            const title = publications[0].title;
            const isOpen = open.has(articleId);
            return (
              <li key={articleId} className="arow" data-open={isOpen}>
                <div className="publication-header">
                  <Link className="arow-title" to={`/articles/${articleId}?section=published`}>{title}</Link>
                  <button type="button" className="btn ghost sm" aria-expanded={isOpen} aria-controls={`${uid}-${articleId}`} aria-label={`${isOpen ? "Свернуть" : "Подробнее"} про статью «${title}»`} onClick={() => toggle(articleId)}>
                    {isOpen ? "Свернуть" : "Подробнее"} <span className="chev" aria-hidden="true">{"\u25BE"}</span>
                  </button>
                </div>
                {publications.map((it, index) => {
                  const r = rowResult(it);
                  const w = r && state.ok ? windowOf(r, sys, span) : undefined;
                  const collected = it.channel === "site" && !it.withdrawn;
                  const none: Cell = { value: null, note: res.status === "ready" ? "нет данных" : "" };
                  const nums = ([["impressions", "Показы"], ["clicks", "Переходы"], ["position", "Позиция"]] as const)
                    .map(([key, name]) => ({ key, name, c: w ? cell(w, key, fmtDate, off) : none }));
                  // причина у окна одна: говорим ее один раз на все три столбца
                  const same = nums.every((n) => n.c.value === null);
                  return (
                    <div className="arow-line publication-place" key={`${it.channel}-${it.url ?? ""}-${it.published_at ?? ""}-${index}`}>
                      <div className="arow-main">
                        <div className="place-line small muted">
                          <PlaceTag channel={it.channel} url={it.url} title={title} />
                          <span>{fmtDate(it.published_at)}{it.host ? ` · ${it.host}` : ""}{it.manual ? " · вручную" : ""}</span>
                          {it.withdrawn && <Badge tone="warn">Снята у нас</Badge>}
                        </div>
                        {visitsEnabled && <div className="small muted">Визиты из поиска: {visitCount(it) === null ? "нет данных" : atLeast(fmtInt(visitCount(it)!), unnamed, "visits")}</div>}
                      </div>
                      {/* показы и позиции есть только у страниц сайта: у каналов и снятых записей ячеек нет */}
                      {collected && <>
                        <div className="arow-cell" data-label="В Яндексе">
                          {r && indexShort(r) === "yes" ? <Badge tone="ok">в поиске</Badge> : r && indexShort(r) === "no" ? <Badge tone="warn">не найдена</Badge> : <span className="muted">нет данных</span>}
                        </div>
                        {same ? <NumCell wide c={nums[0].c} label={`Показы, переходы, позиция ${SYSTEM_LABEL[sys]}`} />
                          : nums.map((n) => <NumCell key={n.key} c={n.c} label={`${n.name} ${SYSTEM_LABEL[sys]}`} pos={n.key === "position"} />)}
                      </>}
                    </div>
                  );
                })}
                {isOpen && <div className="arow-detail" id={`${uid}-${articleId}`}><ArticleCard articleId={articleId} initialSystem={sys} returnToPublished /></div>}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
