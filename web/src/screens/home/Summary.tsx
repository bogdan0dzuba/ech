import { atLeast, hasUnnamed } from "../../unnamed";
import { Link } from "react-router-dom";
import type { HomeResults } from "../../api/types";
import { useSeat, useSiteOff, useTeam } from "../../auth/session";
import { compareSplit, resultTiles, workTiles, type SummaryTile } from "../../home";
import { Hint, Section } from "../../ui/Hint";
import { KpiRow } from "../../ui/KpiTile";
import { BlockError } from "./block";
import type { Block } from "./block";

/** Плитка сводки: число или причина словами («нет данных» не ноль), методика в подсказке «?». Сайт отключен: сбор стоит, причина с просьбой или сроком не нужна. */
export function SumTile({ t, busy }: { t: SummaryTile; busy?: boolean }) {
  const off = useSiteOff();
  const seat = useSeat();
  const why = off ? undefined : t.why;
  // строки «Заявки с сайта» у приглашенного клиента нет: ссылку на нее не даем (Issue #2009)
  const link = why?.link === "/settings#lead-goals" && seat ? undefined : why?.link;
  return (
    <div className="kpi" data-tile={t.id} aria-busy={busy || undefined}>
      <span className="kpi-label">
        {t.label} {t.hint ? <Hint>{t.hint}</Hint> : null}
      </span>
      {busy && t.value === undefined ? (
        <span className="skeleton" style={{ display: "inline-block", width: 64, height: 22 }} />
      ) : t.value !== null ? (
        <span className="kpi-row">
          <span className="kpi-val">{t.value}</span>
        </span>
      ) : (
        <span className="hm-why" data-reason="1">
          {why?.text ?? "Нет данных"}
          {why && link ? (
            <>
              {" "}
              <Link to={link}>{why.linkText ?? "Открыть"}</Link>
            </>
          ) : null}
        </span>
      )}
      <span className="kpi-foot">{t.foot}</span>
    </div>
  );
}

function Skeletons({ n, label }: { n: number; label: string }) {
  return (
    <div className="kpi-grid" role="status" aria-busy="true" aria-label={label}>
      {Array.from({ length: n }, (_, i) => (
        <div key={i} className="kpi">
          <span className="skeleton" style={{ display: "block", width: "60%", height: 12 }} />
          <span className="skeleton" style={{ display: "block", width: 64, height: 24, marginTop: 6 }} />
          <span className="skeleton" style={{ display: "block", width: "80%", height: 10, marginTop: 6 }} />
        </div>
      ))}
    </div>
  );
}

/**
 * «Что сделал Echo AI» и «Результат наших статей» за выбранный период (решение 880). Числа только наших статей: весь рост
 * сайта Echo AI не приписывается; рядом сравнение «статьи / остальные страницы» на одной основе (решение 864).
 */
export function WorkAndResults({ q, google }: { q: Block<HomeResults> & { retry: () => void }; google: boolean }) {
  const team = useTeam();
  const data = q.status === "ready" || q.status === "loading" ? q.data : undefined;
  const stale = q.status === "loading" && Boolean(data);
  if (q.status === "error") return <BlockError onRetry={q.retry} what="не удалось загрузить результаты" />;
  if (!data) {
    return (
      <>
        <Skeletons n={4} label="Загружаем работу Echo AI" />
        <Skeletons n={3} label="Загружаем результат статей" />
      </>
    );
  }
  const work = workTiles(data, google, team);
  const results = resultTiles(data, google);
  const m = data.results.articles.metrika;
  // часть визитов без названной страницы: сколько из них у остальных страниц, неизвестно, полосы нет
  const split = m?.status === "ok" && !hasUnnamed(m.unnamed, "visits") ? compareSplit(m.values.visits, m.site.visits) : null;
  return (
    <div className={`stack hm-sum${stale ? " hm-stale" : ""}`} aria-busy={stale || undefined}>
      <div>
        <h3 className="hm-sub">Что сделал Echo AI</h3>
        <KpiRow label="Что сделал Echo AI">
          {work.map((t) => (
            <SumTile key={t.id} t={t} />
          ))}
        </KpiRow>
      </div>
      <div>
        <h3 className="hm-sub">Результат наших статей</h3>
        <KpiRow label="Результат наших статей">
          {results.map((t) => (
            <SumTile key={t.id} t={t} />
          ))}
        </KpiRow>
        {split && <SplitBar split={split} />}
      </div>
    </div>
  );
}

/** Визиты из поиска: статьи Echo AI и остальные страницы на одной основе (Метрика, решение 864). */
function SplitBar({ split }: { split: { ours: number; rest: number; share: number } }) {
  const w = Math.max(split.share, split.ours > 0 ? 1.5 : 0);
  return (
    <figure className="hm-split" data-testid="home-split" aria-label={`Визиты из поиска: через статьи Echo AI ${split.ours}, остальные страницы ${split.rest}`}>
      <div className="hm-split-bar" aria-hidden="true">
        <span className="hm-split-ours" style={{ width: `${w}%` }} />
      </div>
      <figcaption className="hm-split-legend">
        <span>
          <i className="hm-dot hm-dot-ours" aria-hidden="true" /> Статьи Echo AI: {split.ours.toLocaleString("ru-RU")} ({split.share.toLocaleString("ru-RU")}%)
        </span>
        <span>
          <i className="hm-dot" aria-hidden="true" /> Остальные страницы сайта: {split.rest.toLocaleString("ru-RU")}
        </span>
        <Hint>Визиты людей из поиска на весь сайт по Метрике за те же даты. Статьи Echo AI входят в это число, а не добавляются к нему.</Hint>
      </figcaption>
    </figure>
  );
}

/** Лучшие статьи периода по заявкам, затем визитам и кликам (вклад статей, решение 864). Пусто: блока нет. */
export function TopOfPeriod({ data }: { data: HomeResults | undefined }) {
  const top = data?.results.articles.top.slice(0, 3) ?? [];
  if (!top.length) return null;
  // заявки только по отмеченным целям: без выбранных целей числа заявок у статей не показываем вовсе (и не ноль)
  const leadsKnown = data?.results.articles.metrika?.leads_reason !== "not_chosen";
  const unnamed = data?.results.articles.metrika?.unnamed;
  const n = (v: number | null, key = "") => (v === null ? "нет данных" : atLeast(v.toLocaleString("ru-RU"), unnamed, key));
  return (
    <Section title="Лучшие статьи периода" aside={<Link className="small" to="/analytics">Все страницы</Link>}>
      <ol className="hm-list" data-testid="home-top">
        {top.map((t) => (
          <li key={t.publication_id}>
            <a href={t.url} target="_blank" rel="noreferrer" className="hm-list-title">
              {t.title ?? t.url}
            </a>
            <span className="hm-list-meta">
              визиты из поиска {n(t.visits, "visits")}
              {leadsKnown && t.leads !== null ? `, заявки ${n(t.leads, "leads")}` : ""}
              {t.clicks !== null ? `, переходы из Google ${n(t.clicks)}` : ""}
            </span>
          </li>
        ))}
      </ol>
    </Section>
  );
}
