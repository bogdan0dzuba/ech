import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMe } from "../../auth/session";
import { useApi } from "../../api/context";
import type { AnalyticsPeriod, DateRange, MetricPeriods } from "../../api/types";
import { DayChart } from "../../ui/DayChart";
import { KpiRow, KpiTile } from "../../ui/KpiTile";
import { neverCollected, NUMBERS_WAIT, periodReason, yandexState, type NumbersWait } from "../../home";
import { SumTile } from "./Summary";
import { fmtDate, sentence } from "../../ui/kit";
import { useSetupWhy } from "../setupWhy";
import { periodNotes, periodRange } from "../analyticsModel";
import { chartMarkers, saidByTiles, seriesOf, sinceTotal, siteTile, siteTileDefs, type GoogleShown, type SiteSource } from "../analytics/overviewModel";
import { V10Traffic } from "./V10Traffic";
import { BlockError, useBlock } from "./block";

/** Что показать вместо набора по умолчанию, когда чисел Яндекса нет. */
const GOOGLE_TILES = ["google_search:clicks", "google_search:impressions"];
/** Причины, тексты которых зовут в блок «Сейчас на сайте». */
const FRESH_REASONS = ["metrika_no_visits", "days_not_collected_yet"];

/** first_collect: первый сбор идет сейчас; google: подключенный Google ждет сбора, счетчик и Яндекс ему не нужны. */
export type FirstAnswer = "first_collect" | "google" | null;
export interface SourceDates { key: string; goals: DateRange | null; search: DateRange | null }

/** Показатели сайта и график используют одни ответы, как в «Аналитике». */
export function V10Metrics({ period, range, google, support, onDates, onEmpty, wait }: { period: AnalyticsPeriod; range: DateRange | null; google: GoogleShown; support: boolean; onDates: (dates: SourceDates) => void; onEmpty: (empty: boolean, blank: boolean, first: FirstAnswer) => void; wait: NumbersWait | null }) {
  const api = useApi();
  const me = useMe();
  const defaults = ["goals:visits_no_robots", "search:clicks", "goals:leads", "search:impressions"];
  const storageKey = `echo.home.metrics.v1:${me.client.id}:${me.user.id}`;
  // null: человек свой набор не выбирал
  const [visible, setVisible] = useState<string[] | null>(() => {
    if (support) return null;
    try {
      const raw: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "null");
      return Array.isArray(raw) && raw.length > 0 && raw.length <= 4 && raw.every((v) => typeof v === "string") ? raw : null;
    } catch { return null; }
  });
  const rangeKey = range ? `${range.from}/${range.to}` : "";
  const opts = range ? { range } : undefined;
  const load = (source: "search" | "goals" | "google_search" | "google_traffic") =>
    opts ? api.getMetricPeriods(source, period, opts) : api.getMetricPeriods(source, period);
  const search = useBlock(() => load("search"), [api, period, rangeKey]);
  const goals = useBlock(() => load("goals"), [api, period, rangeKey]);
  const gs = useBlock(() => load("google_search"), [api, period, rangeKey], google.gsc);
  const gt = useBlock(() => load("google_traffic"), [api, period, rangeKey], google.ga4);
  const marks = useBlock(() => range ? api.getChartMarkers(period, range) : api.getChartMarkers(period), [api, period, rangeKey]);
  const searchData = search.status === "ready" && search.data.period === period ? search.data.current : null;
  const goalsData = goals.status === "ready" && goals.data.period === period ? goals.data.current : null;
  useEffect(() => {
    const dates = (v: DateRange | null) => v ? { from: v.from, to: v.to } : null;
    onDates({ key: `${period}:${rangeKey}`, goals: dates(goalsData), search: dates(searchData) });
  }, [onDates, period, rangeKey, goalsData, searchData]);
  const [picked, setPicked] = useState<string | null>(null);
  const [previous, setPrevious] = useState(false);
  const states = { search, goals, google_search: gs, google_traffic: gt };
  const defs = siteTileDefs("all", google);
  // На Главной сначала визиты, переходы, заявки и показы.
  const priority = ["goals:visits_no_robots", "search:clicks", "goals:leads", "search:impressions"];
  const own = (visible ?? []).filter((id) => defs.some((d) => d.id === id));
  // Набор по умолчанию весь из Яндекса. Чисел в нем нет, а у Google есть: показываем Google (Issue #1206, замечание 37).
  // Прежний ответ на время нового запроса действует, иначе набор мелькнет при смене периода.
  const dataOf = (s: (typeof states)[SiteSource]) => ((s.status === "ready" || s.status === "loading") && s.data ? s.data : null);
  const [gd, sd, gsc] = [dataOf(goals), dataOf(search), dataOf(gs)];
  // Итог периода; у неполного периода сервер отдает current без чисел, это не итог
  // у нового счетчика итог считается с даты начала чисел (замечание 44)
  const since = (d: MetricPeriods, key: string) => { const def = defs.find((x) => x.key === key); return def !== undefined && sinceTotal(def, d) !== null; };
  const total = (d: MetricPeriods, key: string) => (d.status === "ok" && d.current?.values[key] != null) || since(d, key);
  const byDay = (d: MetricPeriods, key: string) => seriesOf(d, key).current.some((v) => v !== null);
  const pick = (has: (d: MetricPeriods, key: string) => boolean) => ({
    yandex: defaults.some((id) => { const [src, key] = id.split(":"); const d = src === "goals" ? gd : sd; return d !== null && has(d, key); }),
    google: gsc ? GOOGLE_TILES.filter((id) => has(gsc, id.split(":")[1])) : [],
  });
  // Сначала смотрим итоги, и только если их нет ни у кого, числа по дням (замечание 38)
  const best = [pick(total), pick(byDay)].find((x) => x.yandex || x.google.length);
  const instead = !own.length && gd && sd && best && !best.yandex ? best.google : [];
  const shown = own.length ? own : instead.length ? instead : defaults;
  const [edited, setDraft] = useState<string[] | null>(null);
  const draft = edited ?? shown;
  const ordered = defs.filter((d) => shown.includes(d.id)).sort((a, b) => {
    const rank = (id: string) => priority.includes(id) ? priority.indexOf(id) : 100;
    return rank(a.id) - rank(b.id);
  });
  const models = ordered.map((def) => {
    const state = states[def.source];
    const data = state.status === "ready" ? state.data : null;
    return { def, state, data, model: data ? siteTile(def, data) : null };
  });
  const selectable = models.filter((m) => m.model?.chartable);
  const selected = selectable.find((m) => m.def.id === picked) ?? selectable[0];
  const series = selected ? seriesOf(selected.data, selected.def.key) : null;
  // Чисел периода нет ни у одного показателя: «Обзор» показывает свежие числа без раскрытия (решение 937).
  // пока идет запрос, прежний ответ не меняем: блок свежих чисел не прыгает и не запрашивается заново
  const loading = models.some((m) => m.state.status === "loading");
  // то же, когда причина на плитке отсылает к блоку «Сейчас на сайте»: ссылка не должна вести в свернутое
  const silent = instead.length ? [gd, sd] : [];
  const pointsToFresh = [...models.map((m) => m.data), ...silent].some((d) => FRESH_REASONS.includes(d?.reason ?? ""));
  const empty = !selected || pointsToFresh;
  // Чисел еще не было ни у одного источника: вместо пустых плиток и графика одна строка (Issue #1206).
  // Сбой, отказ или пустой период сюда не попадают: о них экран говорит как раньше
  const used = Object.values(states).filter((s) => s.status !== "off");
  // на время запроса другого периода прежний ответ остается, иначе пустые плитки мелькнут
  const answers = used.flatMap((s) => ((s.status === "ready" || s.status === "loading") && s.data ? [s.data] : []));
  const blank = yandexState(me) !== "broken" && used.length > 0 && answers.length === used.length && answers.every((d) => !d.current && neverCollected(d));
  const first: FirstAnswer = answers.some((d) => d.reason === "first_collect") ? "first_collect"
    : answers.some((d) => d.source.startsWith("google_") && d.reason === "not_collected_yet") ? "google" : null;
  const pending = used.some((s) => s.status === "loading");
  // Счетчик и сайт в Вебмастере может заводить настройка: тогда называем ее шаг, а не просим выбрать (Issue #1206).
  // Вместо пустых плиток стоит одна строка: ее слова дает «Обзор», ход настройки здесь не нужен.
  const stopOf = (d: { source: string; reason: string | null }) => ({ key: d.source, reason: d.reason });
  const setupWhy = useSetupWhy(blank ? [] : answers.filter((d) => !d.current).map(stopOf), true);
  const leadOf = (d: (typeof answers)[number]) => (d.current ? null : setupWhy(stopOf(d)));
  useEffect(() => {
    if (!loading && !pending) onEmpty(empty, blank, first);
  }, [onEmpty, loading, pending, empty, blank, first]);
  const knownDays = series?.current.filter((v) => v !== null && Number.isFinite(v)).length ?? 0;
  const collecting = models.some(({ data }) => data?.reason === "not_collected_yet" || data?.reason === "first_collect");
  const tileIds: Record<string, string> = {
    "search:clicks": "site_ya_clicks", "search:impressions": "site_ya_impressions", "google_search:clicks": "site_g_clicks",
    "goals:visits_no_robots": "site_visits", "goals:leads": "site_leads",
  };
  // вместо плиток Яндекса стоит Google: почему нет чисел Яндекса, говорит строка под плитками
  const sources = [...new Set<SiteSource>([...ordered.map((d) => d.source), ...(instead.length ? ["goals", "search"] as const : [])])];
  if (blank) return (
    <section className="v10-metrics" aria-label="Показатели сайта" data-testid="v10-metrics">
      {wait && <p className="muted" role="status" data-testid="v10-wait">{NUMBERS_WAIT[wait]}{wait === "choose" && <> <Link to="/connect?step=metrika">Выбрать счетчик</Link></>}</p>}
    </section>
  );
  return (
    <section className="v10-metrics stack-lg" aria-label="Показатели сайта" data-testid="v10-metrics">
      {!support && <details className="v10-metric-settings">
        <summary>Настроить показатели</summary>
        <fieldset>
          <legend>Выберите до четырех показателей</legend>
          {defs.map((d) => <label key={d.id}>
            <input type="checkbox" checked={draft.includes(d.id)}
              disabled={!draft.includes(d.id) && draft.filter((id) => defs.some((x) => x.id === id)).length >= 4}
              onChange={(e) => setDraft(e.target.checked ? [...draft, d.id] : draft.filter((id) => id !== d.id))} />
            {d.label}
          </label>)}
          <button type="button" className="btn sm" disabled={!draft.some((id) => defs.some((d) => d.id === id))}
            onClick={() => {
              const next = draft.filter((id) => defs.some((d) => d.id === id));
              setVisible(next);
              try { localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Настройка остается на время сеанса. */ }
            }}>Сохранить</button>
        </fieldset>
      </details>}
      <KpiRow label="Показатели сайта">
        {models.map(({ def, state, model, data }) => {
          const tile = tileIds[def.id];
          const missingLead = def.id === "goals:leads" && data?.status === "ok" && data.current && data.current.values.leads == null;
          const lead = data && !missingLead ? leadOf(data) : null;
          if ((tile || lead) && data && !model?.chartable && (data.status !== "ok" || !data.current || missingLead)) {
            const reason = missingLead ? { text: "Нет данных: цели-заявки не отмечены или изменились", link: "/settings#lead-goals" } : periodReason(data);
            if (lead) return <SumTile key={def.id} t={{ id: tile ?? def.id, label: def.label, value: null, foot: def.origin, why: { text: lead.note, link: lead.to, linkText: lead.label } }} />;
            return <SumTile key={def.id} t={{ id: tile, label: def.label, value: null, foot: def.origin, why: { text: reason.text, link: reason.link ?? undefined, linkText: missingLead ? "Цели" : "Подключения" } }} />;
          }
          return <KpiTile key={def.id} label={def.label} value={model?.value ?? "нет данных"}
            busy={state.status === "loading"} delta={model?.delta} spark={model?.spark}
            lowerIsBetter={def.lowerIsBetter} foot={`${model?.foot ?? def.origin}${data?.current && def.source.startsWith("google_") && !since(data, def.key) ? ` · ${periodRange(data.current, fmtDate)}` : ""}${period === "start" && data?.current ? ", без контрольного сравнения" : ""}`}
            warn={state.status === "error" ? "Не удалось загрузить" : model?.warn}
            selected={selected?.def.id === def.id}
            onSelect={model?.chartable ? () => setPicked(def.id) : undefined}
            data={{ source: def.source, metric: def.key, ...(tile ? { tile } : {}) }} />;
        })}
      </KpiRow>
      {sources.map((source: SiteSource) => {
        const state = states[source];
        if (state.status === "error") return <BlockError key={source} onRetry={state.retry} what="не удалось загрузить показатели" />;
        if (state.status !== "ready") return null;
        const lead = leadOf(state.data);
        // шаг настройки уже стоит в каждой плитке источника: под плитками его не повторяем
        if (lead && models.some((m) => m.def.source === source && !m.model?.chartable)) return null;
        if (saidByTiles(ordered.filter((d) => d.source === source), state.data)) return null;
        const textOf = (d: MetricPeriods) => { const l = leadOf(d); return l ? sentence(l.note) : periodNotes(d).blocked; };
        const note = textOf(state.data);
        // у плиток Яндекса ссылка была своя, вместо них ее дает строка
        const link = lead ? { to: lead.to, label: lead.label } : instead.length && periodReason(state.data).link ? { to: periodReason(state.data).link!, label: note?.includes("«Подключения»") ? "Открыть" : "Подключения" } : null;
        const twin = instead.length && (source === "goals" || source === "search") ? (source === "goals" ? sd : gd) : null;
        const same = note !== null && twin !== null && textOf(twin) === note; // одна причина на весь Яндекс: одна строка
        if (same && source === "search") return null;
        return note ? <p key={source} className="small muted" data-note={source}>{same ? (note.includes("Яндекс") ? "" : "Яндекс: ") : `${state.data.title}: `}{note}{link && <> <Link to={link.to}>{link.label}</Link></>}</p> : null;
      })}
      <div className="v10-chart-layout">
      <section className="sec v10-chart" aria-label="График" data-testid="v10-chart">
        <div className="panel-title">
          <h2>{selected ? `${selected.def.label} по дням` : "График по дням"}</h2>
          {selected && period !== "start" && <label className="v10-previous"><input type="checkbox" checked={previous} onChange={(e) => setPrevious(e.target.checked)} /> Предыдущий период</label>}
        </div>
        {selected && series ? <>
          <DayChart days={series.days} current={series.current} height={220}
            previous={period !== "start" && previous ? series.previous : undefined}
            previousDays={period !== "start" && previous ? series.previousDays : undefined}
            label={selected.def.label} ariaLabel={`${selected.def.label} по дням`}
            lowerIsBetter={selected.def.lowerIsBetter}
            markers={marks.status === "ready" ? chartMarkers(marks.data.markers, series.days) : []}
            renderMarkerLink={(m) => <Link to={m.href!}>{m.label}</Link>} />
          {knownDays > 0 && knownDays < 3 && <p className="small muted" role="status">
            {knownDays === 1 ? "Пока есть данные за один день." : "Пока есть данные за два дня."} Для оценки динамики нужно больше наблюдений.
          </p>}
        </> : <div className="v10-chart-empty" role="status">
          {models.some((m) => m.state.status === "loading") ? "Загружаем график…" : collecting ? <>
            <strong>Собираем первые данные</strong>
            <p>График появится, когда источник передаст статистику по дням.</p>
          </> : models.some(({ data }) => data && leadOf(data)) ? <>
            <strong>Графика пока нет</strong>
            <p>Он появится вместе с числами: чего они ждут, сказано в показателях выше.</p>
          </> : <>
            <strong>За этот период нет данных по дням</strong>
            <p>Выберите другой период или <Link to="/connect">проверьте подключения</Link>.</p>
          </>}
        </div>}
      </section>
      <V10Traffic period={period} range={range} support={support} />
      </div>
    </section>
  );
}
