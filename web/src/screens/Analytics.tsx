import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { googleAvailable, googleVisible } from "../google";
import type { MetricChange, MetricDaySource, MetricPeriod, MetricPeriods, MetricSeries, TrafficLine } from "../api/types";
import { MIN_POSITION_IMPRESSIONS, positionComparable } from "../change";
import { errorText } from "../errors";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { LineChart } from "../ui/LineChart";
import { PublishedList } from "./Published";
import { SitePagesPanel } from "./SitePages";
import { SourceCard } from "./SiteHealth";
import { needsConnectLink } from "./siteHealth";
import {
  CHART_METRIC_LABEL, blockedText, PERIOD_LABEL, SYSTEM_LABEL, WINDOW_NOTE, chartLines, chartSources, compareCaption, fmtChange, fmtValue, gapsText,
  hasNumbers, indexingLines, lineChangeText, periodNotes, periodRange, tilesFor, trafficBlocked, trafficNotes, windowValue,
  type ChartMetric, type MetricKind, type System, type TileSource,
} from "./analytics";

type Tab = "overview" | "sources" | "pages" | "indexing";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Обзор" },
  { id: "sources", label: "Источники и заявки" },
  { id: "pages", label: "Страницы и статьи" },
  { id: "indexing", label: "Индексация" },
];
const isTab = (v: string | null): v is Tab => TABS.some((t) => t.id === v);

function Seg<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: { id: T; label: string }[]; onChange: (v: T) => void }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.id} type="button" aria-pressed={value === o.id} onClick={() => onChange(o.id)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

const PERIOD_OPTIONS = (["28", "90", "start"] as MetricPeriod[]).map((id) => ({ id, label: PERIOD_LABEL[id] }));
const SYSTEM_OPTIONS = (["all", "yandex", "google"] as System[]).map((id) => ({ id, label: SYSTEM_LABEL[id] }));

function SourceTiles({ t, period }: { t: TileSource; period: MetricPeriod }) {
  const api = useApi();
  const q = useAsync(() => api.getMetricPeriods(t.source as MetricDaySource, period), [api, t.source, period]);
  const head = (
    <div className="panel-title" style={{ marginBottom: 0 }}>
      <h2 className="an-h">{t.title}</h2>
      <span className="small muted">{t.origin}</span>
    </div>
  );
  if (q.status === "loading") return <section className="card stack" aria-busy="true" aria-label={`${t.title}: загрузка`}>{head}<LoadingBlock rows={2} label={`Загружаем: ${t.title}`} /></section>;
  if (q.status === "error") return <section className="card stack">{head}<ErrorState title="Не удалось загрузить числа" hint={errorText(q.error)} onRetry={q.retry} /></section>;
  return <TilesBody t={t} p={q.data} head={head} />;
}

/** Изменение в плитке: процент по порогу базы, позиция только при достаточных показах в обоих периодах (решение 163, п. 3). */
function changeCell(p: MetricPeriods, key: string, kind: MetricKind, ch: MetricChange | undefined): string {
  if (key === "avg_position" && !positionComparable(windowValue(p.current, "impressions"), windowValue(p.previous, "impressions"))) {
    return `для сравнения позиции мало показов (нужно от ${MIN_POSITION_IMPRESSIONS} в обоих периодах)`;
  }
  return fmtChange(ch, kind, { key, prev: windowValue(p.previous, key), cur: windowValue(p.current, key) });
}

function TilesBody({ t, p, head }: { t: TileSource; p: MetricPeriods; head: React.ReactNode }) {
  const notes = periodNotes(p);
  const w = p.current;
  const gaps = gapsText(w);
  return (
    <section className="card stack" data-source={t.source} data-status={p.status} aria-label={t.title}>
      {head}
      {notes.blocked ? (
        <div className="stack" style={{ gap: 8 }}>
          <p className="small">{notes.blocked}</p>
          <p className="small muted">Чисел нет: это «нет данных», а не ноль.</p>
          {needsConnectLink({ status: p.status, reason: p.reason }) && <div><Link className="btn sm" to="/connect">Открыть «Подключения»</Link></div>}
        </div>
      ) : (
        <>
          <p className="small muted">
            Источник: {t.origin}. Период: {w ? periodRange(w, fmtDate) : "нет данных"}
            {w?.scale === "month" ? ", в среднем за месяц" : ""}.
          </p>
          <div className="an-tiles">
            {t.metrics.map((m) => {
              const hasKey = p.metrics.length === 0 || p.metrics.some((x) => x.key === m.key);
              if (!hasKey) return null;
              const v = windowValue(w, m.key);
              const ch = p.changes?.[m.key];
              return (
                <div key={m.key} className="an-tile" data-metric={m.key}>
                  <div className="small muted">{m.label}</div>
                  <div className="an-val">{fmtValue(v, m.kind)}</div>
                  <div className="small muted" data-role="change">
                    {p.changes ? changeCell(p, m.key, m.kind, ch) : ""}
                  </div>
                </div>
              );
            })}
          </div>
          {p.changes ? (
            <p className="small muted">Изменение {compareCaption(p)}{p.previous ? ` (${periodRange(p.previous, fmtDate)})` : ""}.</p>
          ) : (
            <p className="small muted">{notes.compare}{p.period === "start" ? ` Подпись для периода: ${compareCaption(p)}.` : ""}</p>
          )}
          {gaps && <p className="small">{gaps}</p>}
          {t.metrics.some((m) => m.lowerIsBetter) && <p className="small muted">Позиция: чем меньше число, тем выше страница в выдаче.</p>}
        </>
      )}
    </section>
  );
}

function OverviewChart({ system, google: googleOn }: { system: System; google: boolean }) {
  const api = useApi();
  const [metric, setMetric] = useState<ChartMetric>("clicks");
  const search = useAsync<MetricSeries | null>(() => api.getMetricHistory("search", 13), [api]);
  // Google сервер не предлагает: ряд не запрашиваем и линии нет (иначе тупик «подключите» без кнопки подключения).
  const google = useAsync<MetricSeries | null>(() => (googleOn ? api.getMetricHistory("google_search", 13) : Promise.resolve(null)), [api, googleOn]);
  const goals = useAsync<MetricSeries | null>(() => api.getMetricHistory("goals", 13), [api]);
  const states = { search, google_search: google, goals } as const;
  const need = chartSources(metric, system).filter((k) => googleOn || k !== "google_search");
  const data = (a: typeof search) => (a.status === "ready" ? a.data : null);
  const lines = chartLines(metric, system, { search: data(search), google: data(google), goals: data(goals) });
  const loading = need.some((k) => states[k].status === "loading");
  const failed = need.filter((k) => states[k].status === "error");
  const closed = need.filter((k) => {
    const s = data(states[k]);
    return s && s.status !== "ok";
  });
  const shown = lines.filter(hasNumbers);
  return (
    <section className="card stack" aria-label="График">
      <div className="row row-between" style={{ flexWrap: "wrap", gap: 8 }}>
        <h2 className="an-h">{CHART_METRIC_LABEL[metric]} по датам сбора</h2>
        <Seg label="Показатель графика" value={metric} options={(["clicks", "impressions", "visits"] as ChartMetric[]).map((id) => ({ id, label: CHART_METRIC_LABEL[id] }))} onChange={setMetric} />
      </div>
      {need.length === 0 && (
        <p className="small">
          {metric === "visits" ? "Посещения считает Метрика, у Google такого показателя в ряде нет." : "Ряда Google нет: Search Console сейчас не подключаем."} Выберите «Все системы» или «Яндекс».
        </p>
      )}
      {loading && <LoadingBlock rows={3} label="Загружаем график" />}
      {!loading && failed.length > 0 && (
        <ErrorState title="Не удалось загрузить часть ряда" hint={`Не загрузилось: ${failed.map((k) => (k === "search" ? "Яндекс" : k === "google_search" ? "Google" : "Метрика")).join(", ")}.`} onRetry={() => failed.forEach((k) => states[k].retry())} />
      )}
      {!loading && closed.map((k) => {
        const s = data(states[k])!;
        const text = blockedText(s.status, s.reason, s.source);
        return <p key={k} className="small" data-role="series-closed"><strong>{s.title}:</strong> {text}</p>;
      })}
      {!loading && need.length > 0 && shown.length > 0 && (
        <>
          <LineChart series={shown} ariaLabel={`${CHART_METRIC_LABEL[metric]}: ряд по датам сбора`} height={220} />
          <p className="small muted">{metric === "visits" ? "Визиты без роботов по данным Метрики. " : ""}{WINDOW_NOTE}. Источник: {metric === "visits" ? "Яндекс Метрика" : shown.map((l) => (l.key === "yandex" ? "Яндекс Вебмастер" : "Google Search Console")).join(" и ")}{shown.length > 1 ? ", отдельными линиями" : ""}.</p>
        </>
      )}
      {!loading && need.length > 0 && shown.length === 0 && failed.length === 0 && closed.length === 0 && <p className="small">Нет данных за этот период: сбор еще не дал ни одной точки.</p>}
    </section>
  );
}

function Overview({ period, system, google }: { period: MetricPeriod; system: System; google: GoogleShown }) {
  const tiles = tilesFor(system).filter((t) => (t.source === "google_search" ? google.gsc : t.source === "google_traffic" ? google.ga4 : true));
  return (
    <div className="stack-lg">
      <div className="an-tilegrid">
        {tiles.map((t) => <SourceTiles key={t.source} t={t} period={period} />)}
      </div>
      <OverviewChart system={system} google={google.gsc} />
      <p className="small muted">{google.gsc || google.ga4 ? "Яндекс и Google показаны отдельно и в одно число не складываются: у них разные способы счета. " : ""}Позиции и трафик не обещаем.</p>
    </div>
  );
}

function ChangeCell({ l }: { l: TrafficLine }) {
  const c = lineChangeText(l);
  return (
    <>
      <div>Визиты: {c.visits}</div>
      <div className="muted">Заявки: {c.leads}</div>
    </>
  );
}

function Row({ l, bold, indent }: { l: TrafficLine; bold?: boolean; indent?: boolean }) {
  return (
    <tr data-row={l.key}>
      <td style={{ fontWeight: bold ? 600 : undefined, paddingLeft: indent ? 28 : undefined }}>{l.label}</td>
      <td className="r">{fmtValue(l.visits)}</td>
      <td className="r">{fmtValue(l.leads)}</td>
      <td><ChangeCell l={l} /></td>
    </tr>
  );
}

function Sources({ period }: { period: MetricPeriod }) {
  const api = useApi();
  const days: 28 | 90 = period === "90" ? 90 : 28;
  const q = useAsync(() => api.getTrafficSources(days), [api, days]);
  return (
    <div className="stack-lg">
      {period === "start" && <p className="small" role="note">Для этой вкладки период «С начала работы» недоступен: показаны 28 дней. Выберите 28 или 90 дней.</p>}
      {q.status === "loading" && <LoadingBlock rows={6} label="Загружаем источники визитов" />}
      {q.status === "error" && <ErrorState title="Не удалось загрузить источники и заявки" hint={errorText(q.error)} onRetry={q.retry} />}
      {q.status === "ready" && <SourcesBody t={q.data} />}
    </div>
  );
}

function SourcesBody({ t }: { t: import("../api/types").TrafficSources }) {
  const blocked = trafficBlocked(t);
  if (blocked) {
    return (
      <EmptyState title="Нет данных об источниках визитов" action={needsConnectLink({ status: t.status, reason: t.reason }) ? <Link className="btn sm" to="/connect">Открыть «Подключения»</Link> : undefined}>
        {blocked}
      </EmptyState>
    );
  }
  const notes = trafficNotes(t, fmtDate);
  const rows = t.rows;
  return (
    <>
      <p className="small muted">
        Источник: Яндекс Метрика, визиты без роботов. Период: {t.period ? periodRange(t.period, fmtDate) : "нет данных"}
        {t.previous_period ? `; прошлый период: ${periodRange(t.previous_period, fmtDate)}` : ""}.
      </p>
      <div className="table-wrap">
        <table className="t an-table">
          <thead>
            <tr><th>Источник</th><th className="r">Визиты</th><th className="r">Заявки</th><th>Изменение к прошлому периоду</th></tr>
          </thead>
          <tbody>
            {t.total && <Row l={t.total} bold />}
            {rows.map((l) => <Row key={l.key} l={l} />)}
            {t.ai.length > 0 && (
              <>
                <tr><th colSpan={4} className="an-group">Нейросети по системам (входят в строку «Нейросети» выше, второй раз не считаются)</th></tr>
                {t.ai.map((l) => <Row key={l.key} l={l} indent />)}
              </>
            )}
          </tbody>
        </table>
      </div>
      <div className="stack" style={{ gap: 4 }}>
        <p className="small muted">Заявка считается один раз, по источнику визита.</p>
        {t.notes.filter((n) => !/один раз, по источнику визита/.test(n)).map((n) => <p key={n} className="small muted">{n}</p>)}
        {notes.map((n) => <p key={n} className="small">{n}</p>)}
      </div>
    </>
  );
}

function Indexing() {
  const api = useApi();
  const health = useAsync(() => api.getSiteHealth(), [api]);
  const hist = useAsync(() => api.getMetricHistory("indexing", 13), [api]);
  const src = health.status === "ready" ? health.data.sources.find((s) => s.key === "indexing") : undefined;
  const lines = hist.status === "ready" ? indexingLines(hist.data) : [];
  const shown = lines.some(hasNumbers);
  return (
    <div className="stack-lg">
      {health.status === "loading" && <LoadingBlock rows={4} label="Загружаем индексацию" />}
      {health.status === "error" && <ErrorState title="Не удалось загрузить индексацию" hint={errorText(health.error)} onRetry={health.retry} />}
      {health.status === "ready" && (src ? <SourceCard s={src} /> : <EmptyState title="Нет данных об индексации">Источник индексации пока не передал данных.</EmptyState>)}
      <section className="card stack" aria-label="График индексации">
        <h2 className="an-h">Сколько страниц и статей в поиске</h2>
        {hist.status === "loading" && <LoadingBlock rows={3} label="Загружаем график" />}
        {hist.status === "error" && <ErrorState title="Не удалось загрузить график" hint={errorText(hist.error)} onRetry={hist.retry} />}
        {hist.status === "ready" && hist.data.status !== "ok" && (
          <p className="small">{blockedText(hist.data.status, hist.data.reason, "indexing")}</p>
        )}
        {hist.status === "ready" && hist.data.status === "ok" && !shown && <p className="small">Нет данных за этот период: точек пока нет.</p>}
        {shown && (
          <>
            <LineChart series={lines} ariaLabel="Страницы сайта и статьи в поиске Яндекса по дням" height={220} />
            <p className="small muted">Точка ряда это состояние на этот день (не сумма за период). День без сбора оставлен пропуском. Источник: Яндекс Вебмастер.</p>
          </>
        )}
      </section>
    </div>
  );
}

/** «Страницы и статьи» (решение 872): страницы сайта по Метрике, затем результаты статей Echo AI после выхода. Режим
 * поддержки видит страницы (числа Метрики, /api/site/pages в ALLOWED_GET), а результаты статей нет: /api/published/results
 * вне ALLOWED_GET. */
function Pages({ period, support }: { period: MetricPeriod; support: boolean }) {
  return (
    <div className="stack-lg">
      <SitePagesPanel period={period} />
      <section className="stack" aria-label="Статьи Echo AI после выхода">
        <h2 className="an-h">Статьи Echo AI: что стало после выхода</h2>
        {support ? <SupportClosed /> : <PublishedList />}
      </section>
    </div>
  );
}

function SupportClosed() {
  return <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState>;
}

/** Что из Google показывать: экран Google есть (googleVisible) и сервис предлагается или уже выдан (googleAvailable). */
interface GoogleShown {
  gsc: boolean;
  ga4: boolean;
}

export default function Analytics() {
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const support = Boolean(me?.support);
  // без сеанса (отдельный показ экрана) ничего не скрываем
  const av = me ? googleAvailable(me) : { gsc: true, ga4: true };
  // режим поддержки чисел Google не видит (решение 110): адреса google_* не запрашиваем вовсе
  // GA4 необязателен (решение 802): его плитки только у клиента, который выбрал ресурс GA4; остальным «выберите ресурс» не показываем
  const shown: GoogleShown = me && (!googleVisible(me) || support) ? { gsc: false, ga4: false } : { gsc: av.gsc, ga4: av.ga4 && (!me || Boolean(me.site?.ga4_property_id)) };
  const anyGoogle = shown.gsc || shown.ga4;
  const [params, setParams] = useSearchParams();
  const raw = params.get("tab");
  const tab: Tab = isTab(raw) ? raw : "overview";
  const [period, setPeriod] = useState<MetricPeriod>("28");
  const [picked, setSystem] = useState<System>("all");
  // без Google переключатель систем не показываем, «Все системы» тогда только Яндекс
  const system: System = anyGoogle ? picked : "all";
  const go = (id: Tab) => setParams(id === "overview" ? {} : { tab: id }, { replace: true });
  return (
    <>
      <PageHead title="Аналитика" sub={`${anyGoogle ? "Числа Яндекса и Google отдельно" : "Числа Яндекса"}, у каждого числа источник и дата. Позиции и трафик не обещаем.`} />
      <div className="stack-lg">
        <div className="tabs" role="tablist" aria-label="Разделы аналитики">
          {TABS.map((t) => (
            <button key={t.id} type="button" role="tab" id={`an-tab-${t.id}`} aria-selected={tab === t.id} aria-controls="an-panel" onClick={() => go(t.id)}>
              {t.label}
            </button>
          ))}
        </div>
        {(tab === "overview" || tab === "sources" || tab === "pages") && (
          <div className="row an-filters">
            <Seg label="Период" value={period} options={PERIOD_OPTIONS} onChange={setPeriod} />
            {tab === "overview" && anyGoogle && <Seg label="Система" value={system} options={SYSTEM_OPTIONS} onChange={setSystem} />}
          </div>
        )}
        <div id="an-panel" role="tabpanel" aria-labelledby={`an-tab-${tab}`} className="stack-lg">
          {tab === "overview" && <Overview period={period} system={system} google={shown} />}
          {/* режим поддержки: /api/published/results вне ALLOWED_GET (app/echo_api/support.py), сервер ответил бы 403; не
              запрашиваем и говорим прямо. /api/site/traffic-sources с PR 748 поддержке открыт, вкладку откроет Issue 761 */}
          {tab === "sources" && (support ? <SupportClosed /> : <Sources period={period} />)}
          {tab === "pages" && <Pages period={period} support={support} />}
          {tab === "indexing" && <Indexing />}
        </div>
      </div>
    </>
  );
}
