import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { googleAvailable, googleVisible } from "../google";
import type { AnalyticsPeriod, DateRange, MetricPeriod, TrafficLine } from "../api/types";
import { errorText } from "../errors";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { LineChart } from "../ui/LineChart";
import { ScrollTabs } from "../ui/ScrollTabs";
import { Segmented, type SegOption } from "../ui/Segmented";
import { Overview } from "./analytics/Overview";
import { Pages } from "./analytics/Pages";
import { ENGINE_ROW, SCOPE_LABEL, type GoogleShown, type Scope } from "./analytics/overviewModel";
import { SourceCard } from "./SiteHealth";
import { needsConnectLink } from "./siteHealth";
import {
  blockedText, PERIOD_LABEL, periodLabel, SYSTEM_LABEL, fmtValue, hasNumbers, indexingLines, indexingNotes, lineChangeText, periodRange, trafficBlocked, trafficNotes,
  type System,
} from "./analytics";

type Tab = "overview" | "sources" | "pages" | "indexing";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Обзор" },
  { id: "sources", label: "Источники и заявки" },
  { id: "pages", label: "Страницы и статьи" },
  { id: "indexing", label: "Индексация" },
];
const isTab = (v: string | null): v is Tab => TABS.some((t) => t.id === v);

type PeriodChoice = AnalyticsPeriod | "week";
const PERIOD_OPTIONS: SegOption<PeriodChoice>[] = [
  { id: "week", label: "7 дней" },
  ...(["28", "90", "start"] as MetricPeriod[]).map((id) => ({ id, label: PERIOD_LABEL[id], short: id === "start" ? "С начала" : undefined })),
  { id: "custom", label: "Свои даты", short: "Свои" },
];

/** Сегодня по Москве YYYY-MM-DD: позже сервер даты не принимает (bad_range). */
const todayMsk = () => new Date(Date.now() + 3 * 3_600_000).toISOString().slice(0, 10);
/** Последние семь закрытых дней: источники с задержкой три дня, календарь Москвы. */
export function closedWeek(today = todayMsk()): DateRange {
  const midnight = Date.parse(`${today}T00:00:00Z`);
  const back = (days: number) => new Date(midnight - days * 86_400_000).toISOString().slice(0, 10);
  return { from: back(9), to: back(3) };
}
const MAX_DAYS = 366;
/** Проверка своего диапазона как у сервера (analytics_scope.parse_range): текст ошибки или null. */
export function rangeError(from: string, to: string, today = todayMsk()): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) return "Укажите обе даты.";
  if (from > to) return "Первая дата позже второй.";
  if (to > today) return "Даты в будущем еще нет данных: выберите не позже сегодняшнего дня.";
  const days = Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1;
  if (days > MAX_DAYS) return `Диапазон длиннее ${MAX_DAYS} дней: выберите короче.`;
  return null;
}

/** Выбор своих дат: применяется кнопкой, неверный диапазон не отправляется (сервер ответил бы 422). */
function RangePicker({ value, onApply }: { value: DateRange | null; onApply: (r: DateRange) => void }) {
  const [from, setFrom] = useState(value?.from ?? "");
  const [to, setTo] = useState(value?.to ?? "");
  const [tried, setTried] = useState(false);
  const err = rangeError(from, to);
  const today = todayMsk();
  const bad = tried && Boolean(err);
  return (
    <form
      className="an-range"
      aria-label="Свои даты"
      // своя проверка как у сервера: встроенная проверка браузера (min, max) показывала бы подсказку на языке браузера
      // вместо наших текстов и не давала дойти до onSubmit
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (!err) onApply({ from, to });
      }}
    >
      <label>
        <span className="small muted">С</span>
        <input type="date" value={from} max={to || today} aria-invalid={bad || undefined} aria-describedby={bad ? "an-range-err" : undefined} onChange={(e) => setFrom(e.target.value)} />
      </label>
      <label>
        <span className="small muted">По</span>
        <input type="date" value={to} min={from || undefined} max={today} aria-invalid={bad || undefined} aria-describedby={bad ? "an-range-err" : undefined} onChange={(e) => setTo(e.target.value)} />
      </label>
      <button type="submit" className="btn sm">Показать</button>
      {bad && <p className="small an-range-err" id="an-range-err" role="alert">{err}</p>}
    </form>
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
  if (blocked) {
    return (
      <EmptyState title="Нет данных об источниках визитов" action={needsConnectLink({ status: t.status, reason: t.reason }) ? <Link className="btn sm" to="/connect">Открыть «Подключения»</Link> : undefined}>
        {blocked}
      </EmptyState>
    );
  }
  const notes = trafficNotes(t, fmtDate);
  // при «Яндекс» и «Google» только строка поиска этой системы (решение 879): данные другой системы не показываем
  const engine = system === "all" ? null : ENGINE_ROW[system];
  const rows = engine ? t.rows.filter((r) => r.key === engine) : t.rows;
  return (
    <>
      <p className="small muted">
        {engine ? `Только визиты из поиска ${system === "google" ? "Google" : "Яндекса"} по Метрике: это визиты на сайт, а не показы в поиске. Остальные источники при «Все системы». ` : ""}
        Источник: Яндекс Метрика, визиты без роботов. Период: {t.period ? periodRange(t.period, fmtDate) : "нет данных"}
        {t.previous_period ? `; прошлый период: ${periodRange(t.previous_period, fmtDate)}` : ""}.
      </p>
      <div className="table-wrap">
        <table className="t an-table">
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
  const notes = indexingNotes(src, lines, fmtDate);
  return (
    <div className="stack-lg">
      {health.status === "loading" && <LoadingBlock rows={4} label="Загружаем индексацию" />}
      {health.status === "error" && <ErrorState title="Не удалось загрузить индексацию" hint={errorText(health.error)} onRetry={health.retry} />}
      {health.status === "ready" && (src ? <SourceCard s={src} /> : <EmptyState title="Нет данных об индексации">Источник индексации пока не передал данных.</EmptyState>)}
      {health.status === "ready" && notes.card && <p className="small" data-role="indexing-note">{notes.card}</p>}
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
            {notes.chart && <p className="small" data-role="indexing-chart-note">{notes.chart}</p>}
            <p className="small muted">Точка ряда это состояние на этот день (не сумма за период). День без сбора оставлен пропуском. Источник: Яндекс Вебмастер.</p>
          </>
        )}
      </section>
    </div>
  );
}

function SupportClosed() {
  return <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState>;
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
  const [period, setPeriod] = useState<PeriodChoice>("28");
  // свой диапазон применяется кнопкой; пока он не выбран, «Свои даты» показывают выбор, а числа прежнего периода
  const [range, setRange] = useState<DateRange | null>(null);
  const [lastFixed, setLastFixed] = useState<MetricPeriod | "week">("28");
  const active = period === "custom" && !range ? lastFixed : period;
  const shownPeriod: AnalyticsPeriod = active === "week" ? "custom" : active;
  const shownRange = active === "week" ? closedWeek() : active === "custom" ? range : null;
  const [picked, setSystem] = useState<System>("all");
  const [scope, setScope] = useState<Scope>("site");
  // без Google «Все системы» это только Яндекс; Google в переключателе выключен с причиной
  const system: System = anyGoogle ? picked : picked === "google" ? "all" : picked;
  const go = (id: Tab) => setParams(id === "overview" ? {} : { tab: id }, { replace: true });
  const googleWhy = support ? "В режиме поддержки числа Google не показываются." : "Google не подключен: подключите его в «Подключениях».";
  const systemOptions: SegOption<System>[] = (["all", "yandex", "google"] as System[]).map((id) => ({
    id, label: id === "all" ? "Все системы" : SYSTEM_LABEL[id], short: id === "all" ? "Все" : undefined, unsupported: id === "google" && !anyGoogle ? googleWhy : undefined,
  }));
  const scopeOptions: SegOption<Scope>[] = (["site", "echo", "rest"] as Scope[]).map((id) => ({
    id, label: SCOPE_LABEL[id], short: id === "site" ? "Весь сайт" : id === "echo" ? "Echo AI" : "Остальные", unsupported: id !== "site" && support ? "В режиме поддержки разделение по материалам не показывается." : undefined,
  }));
  const filters = tab === "overview" || tab === "sources" || tab === "pages";
  // сервер Google не предлагает (и это не режим поддержки): переключателя систем нет, только Яндекс
  const googleOffered = support || !me || googleVisible(me);
  return (
    <>
      <PageHead title="Аналитика" sub="У каждого числа источник и дата. Позиции и трафик не обещаем." />
      <div className="stack an-page">
        {filters && (
          <div className="an-toolbar" role="toolbar" aria-label="Фильтры аналитики">
            <Segmented<PeriodChoice> label="Период" value={period} options={PERIOD_OPTIONS} onChange={(v) => { setPeriod(v); if (v !== "custom") setLastFixed(v); }} />
            {googleOffered && tab !== "pages" && <Segmented label="Система" value={system} options={systemOptions} onChange={setSystem} />}
            {tab === "overview" && <Segmented label="Страницы" value={support ? "site" : scope} options={scopeOptions} onChange={setScope} />}
          </div>
        )}
        {filters && period === "custom" && <RangePicker value={range} onApply={setRange} />}
        {filters && active === "week" && period === "week" && <p className="small muted" data-role="range-shown">Показан период: {periodLabel("custom", shownRange)}. Прошлый период той же длины идет сразу перед ним.</p>}
        {filters && period === "custom" && !range && <p className="small muted" data-role="range-shown">Пока даты не выбраны, показан период «{lastFixed === "week" ? "7 дней" : periodLabel(lastFixed)}».</p>}
        {filters && period === "custom" && range && <p className="small muted" data-role="range-shown">Показан период: {periodLabel("custom", range)}. Прошлый период той же длины идет сразу перед ним.</p>}
        <ScrollTabs items={TABS} value={tab} onChange={go} label="Разделы аналитики" idPrefix="an-tab" controls="an-panel" />
        <div id="an-panel" role="tabpanel" aria-labelledby={`an-tab-${tab}`} className="stack-lg">
          {tab === "overview" && <Overview period={shownPeriod} range={shownRange} system={system} scope={support ? "site" : scope} google={shown} support={support} openTab={go} />}
          {/* режим поддержки: /api/published/results вне ALLOWED_GET (app/echo_api/support.py), сервер ответил бы 403; не
              запрашиваем и говорим прямо. /api/site/traffic-sources с PR 748 поддержке открыт, вкладку откроет Issue 761 */}
          {tab === "sources" && (support ? <SupportClosed /> : <Sources period={shownPeriod} range={shownRange} system={system} />)}
          {tab === "pages" && <Pages period={shownPeriod === "custom" ? (lastFixed === "week" ? "28" : lastFixed) : shownPeriod} custom={shownPeriod === "custom"} week={active === "week"} support={support} />}
          {tab === "indexing" && <Indexing />}
        </div>
      </div>
    </>
  );
}
