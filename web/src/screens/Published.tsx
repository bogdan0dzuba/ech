import { useId, useMemo, useState } from "react";
import { useApi } from "../api/context";
import type { PublishedItem, PublishedResultItem } from "../api/types";
import { errorText } from "../errors";
import { Hint } from "../ui/Hint";
import { KpiRow, KpiTile } from "../ui/KpiTile";
import { Segmented } from "../ui/Segmented";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import "../styles/articles.css";
import ArticleCard from "./articles/ArticleCard";
import { cell, fmtInt, fmtPos, indexShort, SPAN_TEXT, systemState, SYSTEM_LABEL, totals, windowOf, type Cell, type Span, type System } from "./articles/cardView";
import { safeHttps } from "./ManualPublishing";
import { CHANNEL } from "./PublishingCard";
import { resultsByArticle } from "./results";

/** Вышедшие материалы: дата, площадка, ссылка (Issue #317) и результаты по статьям в поиске (Issue #453). Подробности статьи
 * открываются по запросу (Issue 865). Результаты грузятся отдельно: сбой не прячет сам список. */
export default function Published() {
  return (
    <>
      <PageHead title="Вышедшие материалы" sub="Что вышло и что стало со страницей в поиске." />
      <PublishedList />
    </>
  );
}

type SortKey = "new" | "clicks" | "impressions";

function NumCell({ c, label, pos }: { c: Cell; label: string; pos?: boolean }) {
  return (
    <div className="arow-cell num" data-label={label} title={c.title}>
      {c.value !== null ? (pos ? fmtPos(c.value) : fmtInt(c.value)) : <span className="muted">{c.note || "нет данных"}</span>}
    </div>
  );
}

/** Список без шапки: его же показывает вкладка «Страницы и статьи» в Аналитике. */
export function PublishedList() {
  const api = useApi();
  const q = useAsync(() => api.listPublished(), [api]);
  const res = useAsync(() => api.listPublishedResults(), [api]);
  const [system, setSystem] = useState<System | null>(null);
  const [span, setSpan] = useState<Span>("after28");
  const [sort, setSort] = useState<SortKey>("new");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const uid = useId();
  const results = res.status === "ready" ? res.data : undefined;
  const byArticle = useMemo(() => resultsByArticle(results), [results]);

  if (q.status === "loading") return <LoadingBlock rows={4} label="Загружаем вышедшие материалы" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить список" hint={errorText(q.error)} onRetry={q.retry} />;
  const { items } = q.data;
  if (items.length === 0) return <EmptyState title="Пока ничего не вышло">Как только первая статья выйдет на сайт или в канал, она появится здесь со ссылкой.</EmptyState>;

  const sys: System = system ?? (results && systemState(results, "google").ok ? "google" : results && systemState(results, "yandex").ok ? "yandex" : "google");
  const state = systemState(results, sys);
  const rowResult = (it: PublishedItem): PublishedResultItem | undefined => (it.channel === "site" && !it.withdrawn ? byArticle.get(it.article_id) : undefined);
  const forSite = items.map(rowResult).filter((x): x is PublishedResultItem => !!x);
  const tot = totals(forSite, sys, span);
  const known = forSite.filter((r) => indexShort(r) !== "unknown");
  const inYandex = known.filter((r) => indexShort(r) === "yes").length;
  const metric = (it: PublishedItem, f: "clicks" | "impressions"): number | null => {
    const r = rowResult(it);
    return r ? cell(windowOf(r, sys, span), f, fmtDate).value : null;
  };
  const ordered = sort === "new" ? items : [...items].sort((a, b) => {
    const x = metric(a, sort), y = metric(b, sort);
    return x === null && y === null ? 0 : x === null ? 1 : y === null ? -1 : y - x;
  });
  const toggle = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const pending = res.status === "loading";
  const hidden = forSite.some((r) => Object.values(r.windows).some((w) => w.status === "support_hidden"));
  const failed = res.status === "error";

  return (
    <div className="stack">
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
          foot={state.ok ? `${SPAN_TEXT[span]}; статей с готовыми данными: ${tot.counted} из ${tot.total}` : `${SYSTEM_LABEL[sys]}: ${state.reason}`}
          busy={pending}
          warn={!pending && state.ok && tot.counted === 0 ? (failed ? "результаты не загрузились" : hidden && sys === "google" ? "скрыто в режиме поддержки" : "данные появятся, когда закончится период после выхода") : undefined}
          data={{ metric: "impressions" }}
        />
        <KpiTile
          label={`Переходы ${SYSTEM_LABEL[sys]}`}
          value={tot.clicks === null ? "нет данных" : fmtInt(tot.clicks)}
          foot={state.ok ? "нажатия на страницу в результатах поиска" : `${SYSTEM_LABEL[sys]}: ${state.reason}`}
          busy={pending}
          data={{ metric: "clicks" }}
        />
      </KpiRow>

      <section className="alist" aria-label="Вышедшие материалы">
        <div className="alist-bar">
          <div className="seg-group">
            <span className="seg-cap">Система</span>
            <Segmented label="Система поиска" size="sm" value={sys} onChange={setSystem} options={[{ id: "google", label: "Google" }, { id: "yandex", label: "Яндекс" }]} />
            <span className="seg-cap">Период</span>
            <Segmented label="Период после выхода" size="sm" value={span} onChange={setSpan} options={[{ id: "after7", label: "7 дней" }, { id: "after28", label: "28 дней" }]} />
            <Hint>Числа считаются за первые 7 или 28 дней после выхода каждой статьи, поэтому статьи разного возраста сравнимы. Яндекс и Google не складываются: у них разный способ счета.</Hint>
          </div>
          <div className="seg-group">
            <span className="seg-cap">Сначала</span>
            <Segmented label="Порядок" size="sm" value={sort} onChange={setSort} options={[{ id: "new", label: "новые" }, { id: "clicks", label: "по переходам" }, { id: "impressions", label: "по показам" }]} />
          </div>
        </div>
        {res.status === "error" && (
          <div className="alist-empty small muted">
            Результаты не загрузились. <button type="button" className="btn sm" onClick={res.retry}>Повторить</button>
          </div>
        )}
        {!state.ok && results && <div className="alist-empty small muted">{SYSTEM_LABEL[sys]}: {state.reason}. Чисел по этой системе пока нет.</div>}
        <div className="arow-head" aria-hidden="true">
          <span>Статья</span>
          <span>В Яндексе</span>
          <span className="num">Показы</span>
          <span className="num">Переходы</span>
          <span className="num">Позиция</span>
          <span />
        </div>
        <ul className="arows" aria-label="Вышедшие материалы">
          {ordered.map((it) => {
            const link = safeHttps(it.url);
            const key = `${it.article_id}-${it.channel}`;
            const r = rowResult(it);
            const w = r && state.ok ? windowOf(r, sys, span) : undefined;
            const isOpen = open.has(key);
            const collected = it.channel === "site" && !it.withdrawn; // числа поиска собираем только для статей на сайте
            const none: Cell = { value: null, note: !collected ? "не собираем" : res.status === "ready" ? "нет данных" : "" };
            return (
              <li key={key} className="arow" data-open={isOpen}>
                <div className="arow-line">
                  <div className="arow-main">
                    <div className="arow-title">{it.title}{it.withdrawn && <> <Badge tone="warn">Снята у нас</Badge></>}</div>
                    <div className="small muted">
                      {fmtDate(it.published_at)} · {CHANNEL[it.channel] ?? it.channel}{it.host ? ` · ${it.host}` : ""}{it.manual ? " · вручную" : ""}
                    </div>
                    {it.blog && <div className="small muted">Статья передана в блог. Страница откроется после ближайшего обновления блога, обычно в течение часа.</div>}
                    {link ? <a href={link} target="_blank" rel="noopener noreferrer" className="small">{link}</a> : <span className="small muted">Ссылка не указана</span>}
                  </div>
                  <div className="arow-cell" data-label="В Яндексе">
                    {r ? (indexShort(r) === "yes" ? <Badge tone="ok">в поиске</Badge> : indexShort(r) === "no" ? <Badge tone="warn">не найдена</Badge> : <span className="muted">нет данных</span>) : <span className="muted">нет данных</span>}
                  </div>
                  <NumCell c={w ? cell(w, "impressions", fmtDate) : none} label="Показы" />
                  <NumCell c={w ? cell(w, "clicks", fmtDate) : none} label="Переходы" />
                  <NumCell c={w ? cell(w, "position", fmtDate) : none} label="Позиция" pos />
                  <div className="arow-toggle">
                    <button type="button" className="btn ghost sm" aria-expanded={isOpen} aria-controls={`${uid}-${key}`} aria-label={`${isOpen ? "Свернуть" : "Подробнее"} про статью «${it.title}»`} onClick={() => toggle(key)}>
                      {isOpen ? "Свернуть" : "Подробнее"} <span className="chev" aria-hidden="true">{"\u25BE"}</span>
                    </button>
                  </div>
                </div>
                {isOpen && (
                  <div className="arow-detail" id={`${uid}-${key}`}>
                    <ArticleCard articleId={it.article_id} initialSystem={sys} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
