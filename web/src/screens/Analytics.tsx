import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useSessionOptional, useSiteOff, useTeam } from "../auth/session";
import { googleAvailable, googleVisible } from "../google";
import type { AnalyticsPeriod, DateRange, TrafficLine } from "../api/types";
import { errorText } from "../errors";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, sentence, useAsync } from "../ui/kit";
import { LineChart } from "../ui/LineChart";
import { ScrollTabs } from "../ui/ScrollTabs";
import { Segmented, type SegOption } from "../ui/Segmented";
import { V10Period, type HomeRange } from "./home/V10Period";
import { Overview } from "./analytics/Overview";
import { Pages } from "./analytics/Pages";
import { TrafficWindow, VisitComparison } from "./analytics/VisitComparison";
import { ENGINE_ROW, SCOPE_LABEL, type GoogleShown, type Scope } from "./analytics/overviewModel";
import { MonthlyReportList } from "./MonthlyReport";
import { WeeklyReportList } from "./WeeklyReport";
import { NUMBERS_WAIT } from "../home";
import { useSetupPending, useSetupWhy, useStopWhy } from "./setupWhy";
import { SourceCard } from "./SiteHealth";
import { needsConnectLink } from "./siteHealthModel";
import {
  blockedText, periodLabel, SYSTEM_LABEL, fmtValue, hasNumbers, indexingLines, indexingNotes, pastDaysNote, lineChangeText, trafficBlocked, trafficNotes,
  type System,
} from "./analyticsModel";
import { ConnectLink, SEAT_CONNECT, useSeatText } from "./ConnectLink";
import { GOOGLE_HIDDEN, GOOGLE_HIDDEN_SUPPORT, isSeat, readOnly } from "../roles";

type Tab = "overview" | "sources" | "pages" | "indexing" | "months";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Обзор" },
  { id: "sources", label: "Сравнить визиты" },
  { id: "pages", label: "Страницы и статьи" },
  { id: "indexing", label: "Индексация" },
  { id: "months", label: "Отчеты по месяцам" },
];
/** Состояние сбора и страниц Вебмастера: рабочая вкладка команды. Клиенту итог по поиску дает «Страницы и статьи». */
const TEAM_TABS: Tab[] = ["indexing"];
const isTab = (v: string | null): v is Tab => TABS.some((t) => t.id === v);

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
      <td className="card-title" style={{ fontWeight: bold ? 600 : undefined, paddingLeft: indent ? 28 : undefined }}>{l.label}</td>
      <td className="r" data-label="Визиты">{fmtValue(l.visits)}</td>
      <td className="r" data-label="Заявки">{fmtValue(l.leads)}</td>
      <td className="wide" data-label="Изменение к прошлому периоду"><ChangeCell l={l} /></td>
    </tr>
  );
}

function Sources({ period, range, system }: { period: AnalyticsPeriod; range: DateRange | null; system: System }) {
  const api = useApi();
  const days: 28 | 90 = period === "90" ? 90 : 28;
  const r = period === "custom" ? range : null;
  const rk = r ? `${r.from}/${r.to}` : "";
  // система и свой диапазон уходят на сервер (решение 879): в ответе только строка поиска этой системы
  const q = useAsync(() => api.getTrafficSources(days, { range: r ?? undefined, source: system }), [api, days, rk, system]);
  return (
    <div className="stack-lg">
      {period === "start" && <p className="small" role="note">Для этой вкладки период «С начала работы» недоступен: показаны 28 дней. Выберите 28 или 90 дней.</p>}
      {q.status === "loading" && <LoadingBlock rows={6} label="Загружаем источники визитов" />}
      {q.status === "error" && <ErrorState title="Не удалось загрузить источники и заявки" hint={errorText(q.error)} onRetry={q.retry} />}
      {q.status === "ready" && <SourcesBody t={q.data} system={system} />}
    </div>
  );
}

function SourcesBody({ t, system }: { t: import("../api/types").TrafficSources; system: System }) {
  const blocked = trafficBlocked(t);
  const lead = useStopWhy("goals", blocked ? t.reason : null);
  const off = useSiteOff();
  const own = useSeatText();
  if (off && !t.total) return <EmptyState title="Нет данных об источниках визитов" />;
  if (blocked && !off) {
    return (
      <EmptyState title="Нет данных об источниках визитов" action={lead || needsConnectLink({ status: t.status, reason: t.reason }) ? <ConnectLink lead={lead} className="btn sm" /> : undefined}>
        {own(lead ? sentence(lead.note) : blocked)}
      </EmptyState>
    );
  }
  const notes = trafficNotes(t, fmtDate, off);
  // при «Яндекс» и «Google» только строка поиска этой системы (решение 879): данные другой системы не показываем
  const engine = system === "all" ? null : ENGINE_ROW[system];
  const rows = engine ? t.rows.filter((r) => r.key === engine) : t.rows;
  return (
    <>
      {!engine && t.period ? <VisitComparison traffic={t} /> : (
        <div className="stack">
          {engine && <p className="small">Только визиты из поиска {system === "google" ? "Google" : "Яндекса"} по Метрике. Для сравнения всех источников выберите «Все системы».</p>}
          <TrafficWindow traffic={t} />
        </div>
      )}
      <div className="table-wrap cards-sm">
        <table className="t an-table t-cards dense">
          <thead>
            <tr><th>Источник</th><th className="r">Визиты</th><th className="r">Заявки</th><th>Изменение к прошлому периоду</th></tr>
          </thead>
          <tbody>
            {!engine && t.total && <Row l={t.total} bold />}
            {rows.map((l) => <Row key={l.key} l={l} />)}
            {!engine && t.ai.length > 0 && (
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
        {[...new Set([...t.notes, ...notes])].filter((n) => !/один раз, по источнику визита/.test(n)).map((n) => (
          <p key={n} className={notes.includes(n) ? "small" : "small muted"}>{n}</p>
        ))}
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
  const graph = { key: "indexing", reason: hist.status === "ready" && hist.data.status !== "ok" ? hist.data.reason : null };
  const off = useSiteOff();
  const setupWhy = useSetupWhy(src ? [src, graph] : [graph], true);
  const graphLead = setupWhy(graph);
  const notes = indexingNotes(src, lines, fmtDate);
  const past = hist.status === "ready" ? pastDaysNote(hist.data) : null;
  return (
    <div className="stack-lg">
      {health.status === "loading" && <LoadingBlock rows={4} label="Загружаем индексацию" />}
      {health.status === "error" && <ErrorState title="Не удалось загрузить индексацию" hint={errorText(health.error)} onRetry={health.retry} />}
      {health.status === "ready" && (src ? <SourceCard s={src} lead={setupWhy(src)} quiet={off} /> : off ? <EmptyState title="Нет данных об индексации" /> : <EmptyState title="Нет данных об индексации">Источник индексации пока не передал данных.</EmptyState>)}
      {health.status === "ready" && notes.card && !off && <p className="small" data-role="indexing-note">{notes.card}</p>}
      <section className="card stack" aria-label="График индексации">
        <h2 className="an-h">Сколько страниц и статей в поиске</h2>
        {hist.status === "loading" && <LoadingBlock rows={3} label="Загружаем график" />}
        {hist.status === "error" && <ErrorState title="Не удалось загрузить график" hint={errorText(hist.error)} onRetry={hist.retry} />}
        {hist.status === "ready" && hist.data.status !== "ok" && (
          <p className="small">{off ? "Нет данных." : graphLead ? <>{sentence(graphLead.note)} <Link to={graphLead.to}>{graphLead.label}</Link></> : blockedText(hist.data.status, hist.data.reason, "indexing")}</p>
        )}
        {hist.status === "ready" && hist.data.status === "ok" && !shown && <p className="small">Нет данных за этот период: точек пока нет.</p>}
        {shown && (
          <>
            <LineChart series={lines} ariaLabel="Страницы сайта и статьи в поиске Яндекса по дням" height={220} />
            {notes.chart && !off && <p className="small" data-role="indexing-chart-note">{notes.chart}</p>}
            {past && <p className="small" data-role="indexing-past-note">{past}</p>}
            <p className="small muted">Точка ряда это состояние на этот день (не сумма за период). День без данных оставлен пропуском. Источник: Яндекс Вебмастер.</p>
          </>
        )}
      </section>
    </div>
  );
}

export default function Analytics() {
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const support = Boolean(me?.support);
  // числа Google по политике видит только тот, кто ведет сайт
  const noGoogle = me !== null && readOnly(me);
  const off = useSiteOff();
  // без сеанса (отдельный показ экрана) ничего не скрываем
  const av = me ? googleAvailable(me) : { gsc: true, ga4: true };
  // режим поддержки чисел Google не видит (решение 110): адреса google_* не запрашиваем вовсе
  // GA4 необязателен (решение 802): его плитки только у клиента, который выбрал ресурс GA4; остальным «выберите ресурс» не показываем
  const shown: GoogleShown = me && (!googleVisible(me) || noGoogle) ? { gsc: false, ga4: false } : { gsc: av.gsc, ga4: av.ga4 && (!me || Boolean(me.site?.ga4_property_id)) };
  const anyGoogle = shown.gsc || shown.ga4;
  const [params, setParams] = useSearchParams();
  const raw = params.get("tab");
  const team = useTeam();
  const tabs = team ? TABS : TABS.filter((t) => !TEAM_TABS.includes(t.id));
  const tab: Tab = isTab(raw) && tabs.some((t) => t.id === raw) ? raw : "overview";
  const [selection, setSelection] = useState<HomeRange>({ choice: "28", period: "28", range: null });
  const { period: shownPeriod, range } = selection;
  const [picked, setSystem] = useState<System>("all");
  const [scope, setScope] = useState<Scope>("site");
  // без Google «Все системы» это только Яндекс; Google в переключателе выключен с причиной
  const system: System = anyGoogle ? picked : picked === "google" ? "all" : picked;
  const go = (id: Tab) => setParams(id === "overview" ? {} : { tab: id }, { replace: true });
  const googleWhy = noGoogle ? GOOGLE_HIDDEN : off ? "Google не подключен." : me && isSeat(me) ? `Google не подключен. ${SEAT_CONNECT}` : "Google не подключен: подключите его в «Подключениях».";
  const systemOptions: SegOption<System>[] = (["all", "yandex", "google"] as System[]).map((id) => ({
    id, label: id === "all" ? "Все системы" : SYSTEM_LABEL[id], short: id === "all" ? "Все" : undefined, unsupported: id === "google" && !anyGoogle ? googleWhy : undefined,
  }));
  const scopeOptions: SegOption<Scope>[] = (["site", "echo", "rest"] as Scope[]).map((id) => ({
    id, label: SCOPE_LABEL[id], short: id === "site" ? "Весь сайт" : id === "echo" ? "Echo AI" : "Остальные", unsupported: id !== "site" && support ? "В режиме поддержки разделение по материалам не показывается." : undefined,
  }));
  const numbers = tab === "overview" || tab === "sources" || tab === "pages";
  // Счетчик еще заводит настройка: одна строка вместо просьб выбрать его в каждом блоке, как на «Обзоре» (Issue #1206)
  // Страницы и статьи не прячем: их список, итоги и правки от счетчика не зависят
  const waiting = useSetupPending();
  const pending = tab === "overview" || tab === "sources" ? waiting : null;
  const filters = numbers && pending === null;
  // сервер Google не предлагает (и это не режим поддержки): переключателя систем нет, только Яндекс
  const googleOffered = noGoogle || !me || googleVisible(me);
  return (
    <>
      <header className="an-head">
        <h1>Аналитика</h1>
        {filters && <V10Period value={selection} onChange={setSelection} />}
      </header>
      <div className="stack an-page">
        {support && numbers && me && googleVisible(me) && <p className="small muted" data-role="google-support">{GOOGLE_HIDDEN_SUPPORT}</p>}
        <ScrollTabs items={tabs} value={tab} onChange={go} label="Разделы аналитики" idPrefix="an-tab" controls="an-panel" />
        {filters && (
          <div className="an-toolbar" role="toolbar" aria-label="Фильтры аналитики">
            {googleOffered && tab !== "pages" && <Segmented label="Система" value={system} options={systemOptions} onChange={setSystem} />}
            {tab === "overview" && <Segmented label="Страницы" value={support ? "site" : scope} options={scopeOptions} onChange={setScope} />}
          </div>
        )}
        {filters && shownPeriod === "custom" && range && <p className="small muted" data-role="range-shown">Период: {periodLabel("custom", range)}. Сравнение с предыдущими датами той же длины.</p>}
        <div id="an-panel" role="tabpanel" aria-labelledby={`an-tab-${tab}`} className="stack-lg">
          {pending === "loading" && <LoadingBlock rows={4} label="Загружаем аналитику" />}
          {pending !== null && pending !== "loading" && <p className="muted" role="status">{NUMBERS_WAIT.setup} {!support && <Link to={pending.to}>{pending.label}</Link>}</p>}
          {filters && tab === "overview" && <Overview period={shownPeriod} range={range} system={system} scope={support ? "site" : scope} google={shown} support={support} noGoogle={noGoogle} openTab={go} />}
          {tab === "overview" && <WeeklyReportList />}
          {filters && tab === "sources" && <Sources period={shownPeriod} range={range} system={system} />}
          {filters && tab === "pages" && <Pages period={shownPeriod} range={range} week={selection.choice === "7"} support={support} />}
          {tab === "indexing" && <Indexing />}
          {tab === "months" && <MonthlyReportList />}
        </div>
      </div>
    </>
  );
}
