import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { useSiteOff, useTeam } from "../../auth/session";
import type { ArticleCard as Card, ArticleCardBlock, ArticleCardPeriod } from "../../api/types";
import { SITE_URL } from "../../brand";
import { errorText } from "../../errors";
import { Hint } from "../../ui/Hint";
import { KpiRow, KpiTile } from "../../ui/KpiTile";
import { Segmented } from "../../ui/Segmented";
import { Badge, ErrorState, fmtDate, LoadingBlock, plural, useAsync } from "../../ui/kit";
import { safeHttps } from "../ManualPublishing";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "../../unnamed";
import { updatesDuring } from "../results";
import "../../styles/articles.css";
import ReaderBehavior from "./ReaderBehavior";
import { BLOCK_REASON, cell, fmtInt, fmtPos, googleIndexText, PERIOD_TEXT, systemState, yandexIndexText, type Span, type System } from "./cardView";

const range = (from: string, to: string) => (from === to ? fmtDate(from) : `${fmtDate(from)} \u2013 ${fmtDate(to)}`);
const PLATFORM = { google: "Google", yandex: "Яндекс" } as const;
const SPAN_ROWS: { span: "before28" | "before7" | "after7" | "after28"; label: string }[] = [
  { span: "before28", label: "До выхода, 28 дней" },
  { span: "after28", label: "После выхода, 28 дней" },
  { span: "before7", label: "До выхода, 7 дней" },
  { span: "after7", label: "После выхода, 7 дней" },
];

/** Подробная карточка статьи по запросу (Issue 865, раздел «Статьи»). Грузится, когда клиент раскрыл строку. */
export default function ArticleCard({ articleId, initialSystem, returnToPublished }: { articleId: string; initialSystem?: System; returnToPublished?: boolean }) {
  const api = useApi();
  const q = useAsync(() => api.getArticleCard(articleId), [api, articleId]);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем подробности статьи" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить подробности" hint={errorText(q.error)} onRetry={q.retry} />;
  return <CardBody card={q.data} initialSystem={initialSystem} returnToPublished={returnToPublished} />;
}

function Block({ title, hint, children, id }: { title: string; hint?: string; children: React.ReactNode; id?: string }) {
  return (
    <section className="acard-block" aria-label={title} id={id}>
      <h4 className="acard-h">
        {title}
        {hint ? <Hint>{hint}</Hint> : null}
      </h4>
      {children}
    </section>
  );
}

function CardBody({ card, initialSystem, returnToPublished }: { card: Card; initialSystem?: System; returnToPublished?: boolean }) {
  const off = useSiteOff();
  const team = useTeam();
  const link = safeHttps(card.url);
  const item = card.results.item;
  return (
    <div className="acard" data-article={card.article_id}>
      <div className="acard-top">
        <div className="acard-meta small muted">
          {card.published_on ? `Вышла ${fmtDate(card.published_on)}` : "Еще не вышла"}
          {card.published.length ? ` · ${card.published.map((p) => p.title).join(", ")}` : ""}
          {card.age_days != null ? ` · ${plural(card.age_days, "день", "дня", "дней")} на сайте` : ""}
          {card.withdrawn ? " · снята" : ""}
        </div>
        <div className="acard-links">
          {link ? <a href={link} target="_blank" rel="noopener noreferrer" className="small" style={{ overflowWrap: "anywhere" }}>Открыть на сайте</a> : null}
          <Link to={`/articles/${card.article_id}${returnToPublished ? "?section=published" : ""}`} className="small">Текст и решения</Link>
        </div>
      </div>
      {card.results.reason === "withdrawn" && <p className="small">Статья снята с публикации, числа по ней больше не собираем.</p>}
      {card.results.reason === "not_in_collection" && <p className="small">Эту статью мы пока не включили в сбор чисел поиска: данные по ней не собираются, это не ноль.</p>}
      <div className="acard-grid">
        {item ? <SearchBlock card={card} initialSystem={initialSystem} /> : null}
        {Object.keys(card.periods).length ? <PeriodsBlock periods={card.periods} /> : null}
        <Block title="Как читают статью" id="reader-behavior">
          <ReaderBehavior articleId={card.article_id} />
        </Block>
        <Block title="Что менялось" hint="Только действия, записанные в журнале: получение, согласование, правки текста, выход, снятие. Без имен людей и текстов.">
          <History card={card} />
        </Block>
        {team && <Block title="Что можно улучшить" hint="Правила редактора версии 1: одна правка с основанием или честное «нет данных». Пока они видят возраст и охват статьи; числа поиска, целей и чтения подключаем отдельно, поэтому конкретных правок здесь пока не бывает.">
          <Recommendation card={card} />
        </Block>}
        {team && <Block title="После улучшений">
          <p className="small">
            Улучшений статьи после выхода пока не записано.{!off && " Когда мы улучшим статью, здесь появится сравнение до и после за равные периоды, с честной оговоркой, если за это время менялся поиск или сайт."}
          </p>
        </Block>}
      </div>
    </div>
  );
}

// ---------- показы, переходы, позиция ----------

function SearchBlock({ card, initialSystem }: { card: Card; initialSystem?: System }) {
  const off = useSiteOff();
  const item = card.results.item!;
  // Пока по Яндексу чисел нет, переключателя систем нет и таблица всегда про Google.
  const hasYandex = card.results.yandex === "ok";
  const [picked, setSystem] = useState<System>(initialSystem ?? (card.results.google === "ok" ? "google" : "yandex"));
  const system: System = hasYandex ? picked : "google";
  const state = systemState({ google: card.results.google, yandex: card.results.yandex, min_age_days: card.results.min_age_days, items: [] }, system);
  const { shown, more } = item.too_early ? { shown: [], more: 0 } : updatesDuring(item);
  const fetched = Object.values(item.windows).map((w) => w.fetched_at).filter((d): d is string => !!d).sort().at(-1) ?? null;
  const spans = system === "google" ? SPAN_ROWS : SPAN_ROWS.filter((r) => r.span.startsWith("after"));
  return (
    <Block title="В поиске: показы и переходы" hint={`Показы: сколько раз страницу показали в результатах. Переходы: сколько раз по ней нажали. Средняя позиция: меньше значит выше. Это наблюдение, а не вывод о причине.${hasYandex ? " Яндекс и Google не складываются: у них разный способ счета." : ""}`}>
      <div className="acard-line"><strong>Яндекс:</strong> {yandexIndexText(item, fmtDate)}</div>
      <div className="acard-line"><strong>Google:</strong> {googleIndexText(item, card.results.google)}</div>
      {hasYandex && (
        <div className="acard-tools">
          <Segmented
            label="Система поиска"
            size="sm"
            value={system}
            onChange={setSystem}
            options={[
              { id: "google", label: "Google" },
              { id: "yandex", label: "Яндекс" },
            ]}
          />
        </div>
      )}
      {item.too_early && state.ok ? (
        <p className="small" data-state="too-early">
          Рано судить: с выхода прошло {plural(item.age_days, "день", "дня", "дней")}.{!off && <> Числа покажем через {plural(card.results.min_age_days, "день", "дня", "дней")} после выхода, с {fmtDate(new Date(Date.parse(item.published_on) + card.results.min_age_days * 86_400_000).toISOString())}.</>}
        </p>
      ) : !state.ok ? (
        <p className="small muted">{system === "google" ? "Google" : "Яндекс"}: {off ? "нет данных" : `${state.reason}. Чисел по этой системе пока нет`}.</p>
      ) : (
        <div className="stable-wrap">
          <table className="stable acard-table">
            <caption className="sr-only">Показы, переходы и средняя позиция статьи по периодам</caption>
            <thead>
              <tr>
                <th scope="col">Период</th>
                <th scope="col" className="num">Показы {PLATFORM[system]}</th>
                <th scope="col" className="num">Переходы {PLATFORM[system]}</th>
                <th scope="col" className="num">Позиция {PLATFORM[system]}</th>
              </tr>
            </thead>
            <tbody>
              {spans.map(({ span, label }) => {
                const w = system === "google" ? item.windows[span] : item.yandex_windows?.[span as Span];
                const cells = (["impressions", "clicks", "position"] as const).map((f) => cell(w, f, fmtDate, off));
                const wholeNote = cells.every((c) => c.value === null) ? cells[0].note : null;
                return (
                  <tr key={span}>
                    <th scope="row">
                      {label}
                      {w ? <span className="small faint block">{range(w.from, w.to)}</span> : null}
                    </th>
                    {wholeNote ? (
                      <td colSpan={3} className="muted small">{wholeNote}</td>
                    ) : (
                      cells.map((c, i) => (
                        <td key={i} className="num" title={c.title}>
                          {c.value === null ? <span className="muted">нет данных</span> : i === 2 ? fmtPos(c.value) : fmtInt(c.value)}
                        </td>
                      ))
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {system === "yandex" && state.ok && <p className="small muted">До выхода Яндекс по адресу статьи данных не дает: страницы тогда не было.</p>}
      <p className="small muted">
        {system === "google" ? "Числа из Google Search Console" : "Числа из Яндекс Вебмастера"}
        {fetched && system === "google" ? `, получены ${fmtDate(fetched)}` : ""}. Период указан под названием строки. Это наблюдение, а не вывод о причине.
      </p>
      {shown.length > 0 && (
        <p className="small">
          За эти периоды вышли обновления поиска:{" "}
          {shown.map((u) => `${PLATFORM[u.platform]}, ${range(u.from, u.to)}: ${u.title}`).join("; ")}
          {more > 0 ? `; и еще ${more} в справочнике` : ""}. <a href={`${SITE_URL}/obnovleniya/`} target="_blank" rel="noopener noreferrer">Справочник обновлений</a>
        </p>
      )}
      {card.results.google === "not_connected" && system === "google" && !off && <p className="small"><Link to="/connect">Подключите Google Search Console</Link>, чтобы видеть показы и переходы.</p>}
    </Block>
  );
}

// ---------- визиты и заявки по периодам ----------

function blockWarn(b: ArticleCardBlock | ArticleCardPeriod["google"], off: boolean): string | null {
  if (b.status === "ok") return null;
  if (off) return "нет данных";
  const code = b.reason ?? "";
  return BLOCK_REASON[code] ?? (code ? `нет данных (${code})` : "нет данных");
}

function PeriodsBlock({ periods }: { periods: Card["periods"] }) {
  const off = useSiteOff();
  const [p, setP] = useState<"28" | "90" | "start">("28");
  const cur = periods[p];
  const g = cur?.google;
  const m = cur?.metrika;
  const gv = g && g.status === "ok" ? (g as ArticleCardBlock) : null;
  const mv = m && m.status === "ok" ? (m as ArticleCardBlock) : null;
  const shareText = (b: ArticleCardBlock | null, key: string, of: string) => {
    const v = b?.share[key];
    return typeof v === "number" ? `${atLeast(v.toLocaleString("ru-RU"), b?.unnamed, key)}% от ${of} сайта` : null;
  };
  return (
    <Block title="Визиты, цели и клики за период" hint="Снимки по периодам, не по дням: считаем по адресу статьи. Визиты это люди, пришедшие из поиска на эту страницу, роботы не входят. Достижения целей и визиты с целью не равны принятым заявкам: «заявкой» мы называем только подтвержденное.">
      <div className="acard-tools">
        <Segmented label="Период" size="sm" value={p} onChange={setP} options={(["28", "90", "start"] as const).map((k) => ({ id: k, label: PERIOD_TEXT[k] }))} />
      </div>
      {cur?.from && cur?.to ? <p className="small muted">{range(cur.from, cur.to)}</p> : null}
      <KpiRow label="Числа статьи за период">
        <KpiTile
          label="Визиты из поиска"
          value={mv && typeof mv.values.visits === "number" ? atLeast(fmtInt(mv.values.visits), mv.unnamed, "visits") : "нет данных"}
          foot={mv ? [mv.source, shareText(mv, "visits", "визитов из поиска")].filter(Boolean).join(" · ") : "Яндекс Метрика"}
          warn={mv ? (hasUnnamed(mv.unnamed, "visits") ? UNNAMED_WHY : undefined) : m ? blockWarn(m, off) : "нет данных"}
          data={{ metric: "visits" }}
        />
        <KpiTile
          label="Достижения целей"
          value={mv && typeof mv.values.leads === "number" ? atLeast(fmtInt(mv.values.leads), mv.unnamed, "leads") : "нет данных"}
          foot={mv ? mv.source : "Яндекс Метрика"}
          warn={mv?.leads_reason === "not_chosen" ? "цели-заявки не выбраны" : mv?.leads_reason === "no_data" ? "заявок нет данных" : mv ? (hasUnnamed(mv.unnamed, "leads") ? UNNAMED_WHY : undefined) : m ? blockWarn(m, off) : "нет данных"}
          data={{ metric: "leads" }}
        />
        <KpiTile
          label="Клики Google"
          value={gv && typeof gv.values.clicks === "number" ? fmtInt(gv.values.clicks) : "нет данных"}
          foot={gv ? [gv.source, shareText(gv, "clicks", "кликов")].filter(Boolean).join(" · ") : "Google Search Console"}
          warn={gv ? undefined : g ? blockWarn(g, off) : "нет данных"}
          data={{ metric: "google-clicks" }}
        />
        <KpiTile
          label="Показы Google"
          value={gv && typeof gv.values.impressions === "number" ? fmtInt(gv.values.impressions) : "нет данных"}
          foot={gv ? gv.source : "Google Search Console"}
          warn={gv ? undefined : g ? blockWarn(g, off) : "нет данных"}
          data={{ metric: "google-impressions" }}
        />
      </KpiRow>
      {!cur && <p className="small muted">За этот период чисел пока нет.</p>}
    </Block>
  );
}

// ---------- история, рекомендации ----------

function History({ card }: { card: Card }) {
  const [all, setAll] = useState(false);
  const rows = all ? card.history : card.history.slice(0, 5);
  if (!card.history.length) return <p className="small muted">В журнале по этой статье пока нет записей.</p>;
  return (
    <>
      <ul className="acard-history" aria-label="История статьи">
        {rows.map((h, i) => (
          <li key={`${h.kind}-${h.at}-${i}`}>
            <span className="small muted acard-date">{fmtDate(h.at)}</span>
            <span>{h.text}</span>
          </li>
        ))}
      </ul>
      {card.history.length > 5 && (
        <button type="button" className="btn ghost sm" onClick={() => setAll((a) => !a)} aria-expanded={all}>
          {all ? "Свернуть" : `Показать все (${card.history.length})`}
        </button>
      )}
    </>
  );
}

function Recommendation({ card }: { card: Card }) {
  const off = useSiteOff();
  const r = card.recommendation;
  const tone = r.status === "recommendation" || r.status === "technical" ? "warn" : r.status === "keep" ? "ok" : undefined;
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div><Badge tone={tone}>{r.status_text}</Badge></div>
      {!r.reason && r.situation_text ? <p className="small">{r.situation_text}.</p> : null}
      {r.reason ? <p className="small">{r.reason.text.charAt(0).toUpperCase() + r.reason.text.slice(1)}.</p> : null}
      {r.action ? <p className="small"><strong>Что сделать:</strong> {r.action.text}</p> : null}
      {r.competing ? <p className="small muted">Что еще могло повлиять: {r.competing.text}</p> : null}
      {r.limitations.map((l) => <p key={l.code} className="small muted">Ограничение: {l.text}</p>)}
      {(r.action || !off) && <p className="small muted">
        {r.action
          ? "Решение о правке принимает редактор Echo AI, от вас ничего не требуется: сама статья не меняется."
          : "Echo AI продолжает работу сам, от вас ничего не требуется: правку предложим, когда по числам статьи она будет обоснована."}
      </p>}
    </div>
  );
}
