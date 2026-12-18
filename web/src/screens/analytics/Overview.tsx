import { useState } from "react";
import "../../styles/analytics.css";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { ArticlesContribution, ContributionTop, MetricPeriod, MetricPeriods, PublishedList, TrafficSources } from "../../api/types";
import { deltaView } from "../../change";
import { errorText } from "../../errors";
import { DayChart } from "../../ui/DayChart";
import { Hint, Section } from "../../ui/Hint";
import { DeltaChip, KpiRow, KpiTile } from "../../ui/KpiTile";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, useAsync, type Async } from "../../ui/kit";
import { SortTable, type SortColumn } from "../../ui/SortTable";
import { fmtValue, NO_DATA, periodNotes, periodRange, PERIOD_LABEL, trafficBlocked, type System } from "../analytics";
import { needsConnectLink } from "../siteHealth";
import { WhatChanged } from "../WhatChanged";
import {
  compareLine, contribReason, ENGINE_ROW, publicationMarkers, scopeTiles, SCOPE_LABEL, seriesOf, siteTile, siteTileDefs,
  type GoogleShown, type Scope, type SiteSource, type SourceNote, type TileDef, type TileModel,
} from "./overviewModel";

type Load<T> = Async<T> & { retry: () => void };
export type OverviewTab = "sources" | "pages";

/**
 * «Аналитика» → «Обзор» по согласованному прототипу (Issue 865): ряд плиток, график выбранной плитки, источники
 * визитов и лучшие статьи. Все блоки берут один период, одну систему и один охват; что фильтр не поддерживает,
 * сказано прямо, данные другой системы не подставляются.
 */
export function Overview({ period, system, scope, google, support, openTab }: { period: MetricPeriod; system: System; scope: Scope; google: GoogleShown; support: boolean; openTab: (t: OverviewTab) => void }) {
  const api = useApi();
  // каждый источник запрашивается один раз на период: плитки и график читают один ответ (Issue #808); Google и GA4 без
  // показа не запрашиваются (режим поддержки, решение 110; GA4 по согласию, решение 802)
  const search = useAsync<MetricPeriods | null>(() => api.getMetricPeriods("search", period), [api, period]);
  const goals = useAsync<MetricPeriods | null>(() => api.getMetricPeriods("goals", period), [api, period]);
  const gsearch = useAsync<MetricPeriods | null>(() => (google.gsc ? api.getMetricPeriods("google_search", period) : Promise.resolve(null)), [api, period, google.gsc]);
  const gtraffic = useAsync<MetricPeriods | null>(() => (google.ga4 ? api.getMetricPeriods("google_traffic", period) : Promise.resolve(null)), [api, period, google.ga4]);
  // вклад статей и список вышедших режиму поддержки закрыты (нет в ALLOWED_GET): не запрашиваем
  const contrib = useAsync<ArticlesContribution | null>(() => (support ? Promise.resolve(null) : api.getArticlesContribution(period)), [api, period, support]);
  const published = useAsync<PublishedList | null>(() => (support ? Promise.resolve(null) : api.listPublished()), [api, support]);
  const states: Record<SiteSource, Load<MetricPeriods | null>> = { search, goals, google_search: gsearch, google_traffic: gtraffic };
  return (
    <div className="stack-lg">
      {/* «Что изменилось и что делать» (решение 871) первым: числа всего сайта, поэтому только при «Весь сайт» */}
      {scope === "site" && <WhatChanged period={period} system={system} />}
      {scope === "site" ? (
        <SiteOverview period={period} system={system} google={google} states={states} published={published.status === "ready" ? published.data : null} />
      ) : (
        <ScopeOverview scope={scope} system={system} google={google} support={support} contrib={contrib} />
      )}
      <div className="an-bottom">
        <SourcesMini period={period} system={system} scope={scope} support={support} openTab={openTab} />
        <TopArticles system={system} scope={scope} google={google} support={support} contrib={contrib} />
      </div>
    </div>
  );
}

function Notes({ notes: raw }: { notes: SourceNote[] }) {
  // одинаковая причина у нескольких источников одной строкой: «Поиск Яндекса, Яндекс Метрика: адрес сайта не указан»
  const notes: SourceNote[] = [];
  for (const n of raw) {
    const same = notes.find((x) => x.text === n.text);
    if (same) {
      same.source = `${same.source}, ${n.source}`;
      same.connect = same.connect || n.connect;
    } else notes.push({ ...n });
  }
  if (!notes.length) return null;
  return (
    <ul className="an-notes" data-role="source-notes">
      {notes.map((n) => (
        <li key={`${n.source}${n.text}`}>
          <strong>{n.source}:</strong> {n.text}
          {n.connect && (
            <>
              {" "}
              <Link to="/connect">Открыть «Подключения»</Link>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

const SOURCE_TITLE: Record<SiteSource, string> = { search: "Поиск Яндекса", goals: "Яндекс Метрика", google_search: "Поиск Google", google_traffic: "Google Analytics 4" };

function SiteOverview({ period, system, google, states, published }: { period: MetricPeriod; system: System; google: GoogleShown; states: Record<SiteSource, Load<MetricPeriods | null>>; published: PublishedList | null }) {
  const [picked, setPicked] = useState<string | null>(null);
  const defs = siteTileDefs(system, google);
  const models: { def: TileDef; m: TileModel | null; state: Load<MetricPeriods | null> }[] = defs.map((def) => {
    const st = states[def.source];
    return { def, state: st, m: st.status === "ready" && st.data ? siteTile(def, st.data) : null };
  });
  const chartable = models.filter((x) => x.m?.chartable);
  const sel = chartable.find((x) => x.def.id === picked) ?? chartable.find((x) => x.def.key === "clicks") ?? chartable[0] ?? null;
  const used = [...new Set(defs.map((d) => d.source))];
  const failed = used.filter((s) => states[s].status === "error");
  const notes: SourceNote[] = [];
  for (const s of used) {
    const st = states[s];
    if (st.status !== "ready" || !st.data) continue;
    const n = periodNotes(st.data);
    if (n.blocked) notes.push({ source: SOURCE_TITLE[s], text: n.blocked, connect: needsConnectLink({ status: st.data.status, reason: st.data.reason }) });
    else if (n.compare) notes.push({ source: SOURCE_TITLE[s], text: n.compare, connect: false });
  }
  if (system !== "all") notes.push({ source: "Визиты и заявки", text: `Метрика считает их по всем источникам вместе, по системам они не делятся, поэтому видны при «Все системы». Визиты из поиска ${system === "google" ? "Google" : "Яндекса"} в блоке «Откуда пришли».`, connect: false });
  const p = sel ? states[sel.def.source] : null;
  const data = p && p.status === "ready" ? p.data : null;
  const ser = data && sel ? seriesOf(data, sel.def.key) : null;
  const hasPrev = period !== "start" && Boolean(ser?.previous.some((v) => v !== null));
  const markers = ser && published ? publicationMarkers(published.items, ser.days) : [];
  const fmt = sel?.def.kind === "dec" ? (v: number) => fmtValue(v, "dec") : undefined;
  return (
    <>
      <KpiRow label="Показатели за период">
        {models.map(({ def, m, state }, i) =>
          // закрытый источник одной плиткой, а не тремя «нет данных» подряд; только если закрыты все его плитки, иначе
          // плитка без дней остается на месте с «нет данных» (неполный период: часть показателей с числами)
          m?.blocked && models.every((x) => x.def.source !== def.source || x.m?.blocked) ? (
            models.findIndex((x) => x.def.source === def.source) === i ? (
              <KpiTile key={def.source} label={SOURCE_TITLE[def.source]} value={NO_DATA} foot={def.origin} warn="причина ниже" data={{ source: def.source, blocked: "true" }} />
            ) : null
          ) :
          state.status === "loading" ? (
            <KpiTile key={def.id} label={def.label} value="" busy />
          ) : (
            <KpiTile
              key={def.id}
              label={def.label}
              value={m ? m.value : NO_DATA}
              delta={m?.delta}
              spark={m?.spark}
              lowerIsBetter={def.lowerIsBetter}
              foot={m?.foot ?? def.origin}
              warn={state.status === "error" ? "не загрузилось" : m?.warn}
              selected={sel?.def.id === def.id}
              onSelect={m?.chartable ? () => setPicked(def.id) : undefined}
              data={{ source: def.source, metric: def.key }}
            />
          ),
        )}
      </KpiRow>
      {failed.length > 0 && <ErrorState title="Часть чисел не загрузилась" hint={`Не загрузилось: ${failed.map((s) => SOURCE_TITLE[s]).join(", ")}.`} onRetry={() => failed.forEach((s) => states[s].retry())} />}
      <Notes notes={notes} />
      <Section
        title={sel ? `${sel.def.label} по дням` : "График по дням"}
        label="График"
        aside={
          <Hint>
            Точка: число одного дня из того же источника, что и плитка. Пунктир: прошлый период той же длины, день к дню.
            Штриховка: дни без данных, это не ноль. Плашка зеленая или красная только при заметном изменении вне обычных
            колебаний; при малой базе вместо процента «было N». {sel?.def.lowerIsBetter ? "Позиция: чем меньше число, тем выше страница в выдаче." : ""}
          </Hint>
        }
      >
        {models.some((x) => x.state.status === "loading") && !sel ? (
          <LoadingBlock rows={3} label="Загружаем график" />
        ) : sel && ser ? (
          <>
            <DayChart
              days={ser.days}
              current={ser.current}
              previous={hasPrev ? ser.previous : undefined}
              previousDays={hasPrev ? ser.previousDays : undefined}
              label={sel.def.label}
              ariaLabel={`${sel.def.label} по дням${data?.current ? `, ${periodRange(data.current, fmtDate)}` : ""}`}
              lowerIsBetter={sel.def.lowerIsBetter}
              format={fmt}
              markers={markers}
              renderMarkerLink={(mk) => <Link to={mk.href!}>{mk.label}</Link>}
            />
            <p className="small muted an-foot" data-role="chart-note">
              {sel.def.origin}. {data?.current ? `${periodRange(data.current, fmtDate)}. ` : ""}
              {compareLine(period)}
            </p>
          </>
        ) : (
          <p className="small" data-role="chart-empty">Чисел по дням за {PERIOD_LABEL[period].toLowerCase()} нет: причина у источника выше.</p>
        )}
      </Section>
    </>
  );
}

function ScopeOverview({ scope, system, google, support, contrib }: { scope: Exclude<Scope, "site">; system: System; google: GoogleShown; support: boolean; contrib: Load<ArticlesContribution | null> }) {
  if (support) return <EmptyState title="В режиме поддержки не показываются">Разделение по материалам Echo AI видит только клиент. Выберите «Весь сайт».</EmptyState>;
  if (contrib.status === "loading") return <LoadingBlock rows={3} label="Загружаем числа по материалам" />;
  if (contrib.status === "error") return <ErrorState title="Не удалось загрузить числа по материалам" hint={errorText(contrib.error)} onRetry={contrib.retry} />;
  const c = contrib.data;
  if (!c) return null;
  const { tiles, notes } = scopeTiles(c, scope, system, google);
  if (c.status !== "ok" && c.reason && !c.google_search && !c.metrika) notes.unshift({ source: SCOPE_LABEL[scope], text: contribReason(c.reason), connect: false });
  return (
    <>
      {tiles.length > 0 && (
        <KpiRow label={`${SCOPE_LABEL[scope]}: итоги периода`}>
          {tiles.map((t) => (
            <KpiTile key={t.id} label={t.label} value={t.value} foot={t.foot} warn={t.warn} data={t.blocked ? { source: t.source, blocked: "true", scope } : { source: t.source, metric: t.metric, scope }} />
          ))}
        </KpiRow>
      )}
      <Notes notes={notes} />
      <Section title="График по дням" label="График">
        <p className="small" data-role="chart-unsupported">
          Для «{SCOPE_LABEL[scope]}» график по дням пока не строим: числа по страницам собираются итогом за период. Дни видны
          при «Весь сайт». Сравнения с прошлым периодом здесь тоже нет.
        </p>
      </Section>
    </>
  );
}

function SourcesMini({ period, system, scope, support, openTab }: { period: MetricPeriod; system: System; scope: Scope; support: boolean; openTab: (t: OverviewTab) => void }) {
  const api = useApi();
  const unsupported =
    support ? "В режиме поддержки не показываются." :
    scope !== "site" ? "Источники визитов есть только для всего сайта: по группам страниц они не делятся. Выберите «Весь сайт»." : null;
  const days: 28 | 90 = period === "90" ? 90 : 28;
  const q = useAsync<TrafficSources | null>(() => (unsupported ? Promise.resolve(null) : api.getTrafficSources(days)), [api, days, Boolean(unsupported)]);
  const more = (
    <button type="button" className="btn ghost sm" onClick={() => openTab("sources")}>
      Все источники и заявки
    </button>
  );
  return (
    <Section title="Откуда пришли" aside={!unsupported ? more : undefined} className="an-src">
      {unsupported ? (
        <p className="small muted" data-role="unsupported">{unsupported}</p>
      ) : q.status === "loading" ? (
        <LoadingBlock rows={4} label="Загружаем источники" />
      ) : q.status === "error" ? (
        <ErrorState title="Не удалось загрузить источники" hint={errorText(q.error)} onRetry={q.retry} />
      ) : q.data ? (
        <>
          {/* то же правило, что у вкладки «Источники и заявки»: для «С начала» показаны 28 дней с пометкой */}
          {period === "start" && <p className="small" role="note">Для «С начала работы» источники не считаем: показаны 28 дней.</p>}
          <SourceBars t={q.data} system={system} />
        </>
      ) : null}
    </Section>
  );
}

function SourceBars({ t, system }: { t: TrafficSources; system: System }) {
  const blocked = trafficBlocked(t);
  if (blocked) return <p className="small">{blocked}</p>;
  // при «Яндекс» и «Google» только строка поиска этой системы (визиты по последнему переходу Метрики, решение 879)
  const engine = system === "all" ? null : ENGINE_ROW[system];
  const total = t.total?.visits ?? null;
  const rows = [...t.rows]
    .filter((r) => (engine ? r.key === engine : r.visits !== null && r.visits > 0))
    .sort((a, b) => (b.visits ?? 0) - (a.visits ?? 0))
    .slice(0, 6);
  if (!rows.length) return <p className="small">За этот период визитов нет.</p>;
  const max = engine ? Math.max(total ?? 0, rows[0].visits ?? 0, 1) : Math.max(...rows.map((r) => r.visits ?? 0), 1);
  return (
    <>
      <ul className="an-bars">
        {rows.map((r) => (
          <li key={r.key} data-row={r.key}>
            <span className="an-bar-label">{r.label}</span>
            <span className="an-bar-track" aria-hidden="true">
              <span className="an-bar" style={{ width: `${Math.max(2, ((r.visits ?? 0) / max) * 100)}%` }} />
            </span>
            <span className="an-bar-val num">{fmtValue(r.visits)}</span>
            {r.previous ? <DeltaChip d={deltaView({ key: "visits", kind: "int", prev: r.previous.visits, cur: r.visits })} /> : <span />}
          </li>
        ))}
      </ul>
      <p className="small muted an-foot">
        {engine
          ? `Яндекс Метрика: визиты людей из поиска ${system === "google" ? "Google" : "Яндекса"} (это визиты на сайт, а не показы в поиске)${total !== null ? `, всего визитов сайта ${fmtValue(total)}` : ""}. Остальные источники при «Все системы».`
          : `Яндекс Метрика, визиты людей${total !== null ? `, всего ${fmtValue(total)}` : ""}.`}{" "}
        {t.period ? periodRange(t.period, fmtDate) : ""}
      </p>
    </>
  );
}

function TopArticles({ system, scope, google, support, contrib }: { system: System; scope: Scope; google: GoogleShown; support: boolean; contrib: Load<ArticlesContribution | null> }) {
  const body = (() => {
    if (support) return <p className="small muted">В режиме поддержки не показываются.</p>;
    if (contrib.status === "loading") return <LoadingBlock rows={4} label="Загружаем статьи" />;
    if (contrib.status === "error") return <ErrorState title="Не удалось загрузить статьи" hint={errorText(contrib.error)} onRetry={contrib.retry} />;
    const c = contrib.data;
    if (!c) return null;
    if (c.status !== "ok") return <p className="small">{contribReason(c.reason)}</p>;
    const g = google.gsc && system !== "yandex" && c.google_search?.status === "ok";
    // визиты и заявки Метрики через статьи по системам не делятся (все поисковые системы вместе): только при «Все системы»
    const m = system === "all" && c.metrika?.status === "ok";
    if (!g && !m) {
      if (system === "yandex") {
        return (
          <p className="small" data-role="unsupported">
            Показы и переходы Яндекса по отдельным статьям пока не собираем. Визиты и заявки через статьи Метрика считает по всем
            поисковым системам вместе, по системам они не делятся: они видны при «Все системы».
          </p>
        );
      }
      const src = system === "google" ? "google_search" : "metrika";
      const b = c[src];
      const why = !b || b.status === "ok" ? "" : ` ${contribReason(b.reason, src)}`;
      return <p className="small" data-role="unsupported">{system === "google" ? "Чисел Google по статьям нет." : "Чисел Метрики по статьям нет."}{why}</p>;
    }
    const cols: SortColumn<ContributionTop>[] = [
      { key: "title", label: "Статья", value: (r) => r.title ?? r.url, render: (r) => <a href={r.url} target="_blank" rel="noreferrer">{r.title ?? r.url}</a> },
      { key: "published_on", label: "Вышла", value: (r) => r.published_on || null, render: (r) => (r.published_on ? fmtDate(r.published_on) : NO_DATA), firstDir: "desc" },
    ];
    if (g) cols.push({ key: "impressions", label: "Показы в Google", value: (r) => r.impressions, numeric: true }, { key: "clicks", label: "Переходы из Google", value: (r) => r.clicks, numeric: true });
    if (m) cols.push({ key: "visits", label: "Визиты из поиска", value: (r) => r.visits, numeric: true, title: "Визиты людей из поиска, вошедших на сайт через статью (Метрика)" }, { key: "leads", label: "Заявки", value: (r) => r.leads, numeric: true });
    const table = <SortTable rows={c.top} columns={cols} rowKey={(r) => r.publication_id} caption="Лучшие статьи Echo AI за период" initial={{ key: m ? "visits" : "clicks", dir: "desc" }} limit={5} empty="Чисел по статьям за этот период еще нет." />;
    if (scope !== "rest") return table;
    // при «Остальных страницах» таблица остается про статьи: своей таблицы у остальных страниц нет, говорим это прямо
    return (
      <>
        <p className="small muted" data-role="scope-note">Здесь только статьи Echo AI: по остальным страницам таблицы пока нет.</p>
        {table}
      </>
    );
  })();
  return (
    <Section title="Лучшие статьи Echo AI" className="an-top" aside={<Hint>Только то, что пришло через адреса наших статей: Google по странице статьи, Метрика по странице входа. Весь рост сайта статьям не приписываем.</Hint>}>
      {body}
    </Section>
  );
}
