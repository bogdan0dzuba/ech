import { atLeast, hasUnnamed, UNNAMED_WHY } from "../../unnamed";
import { useState } from "react";
import "../../styles/analytics.css";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AnalyticsPeriod, ArticlesContribution, ChartMarkers, ContributionTop, DateRange, MetricPeriods, TrafficSources } from "../../api/types";
import { useSessionOptional, useSiteOff } from "../../auth/session";
import { isSeat } from "../../roles";
import { deltaView } from "../../change";
import { errorText } from "../../errors";
import { DayChart } from "../../ui/DayChart";
import { Hint, Section } from "../../ui/Hint";
import { DeltaChip, KpiRow, KpiTile } from "../../ui/KpiTile";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, sentence, useAsync, type Async } from "../../ui/kit";
import { SortTable, type SortColumn } from "../../ui/SortTable";
import { fmtValue, NO_DATA, WHY_BELOW, periodLabel, periodNotes, periodRange, trafficBlocked, type System } from "../analyticsModel";
import { useSetupWhy, useStopWhy } from "../setupWhy";
import { needsConnectLink } from "../siteHealthModel";
import { FreshNow } from "../FreshNow";
import { SearchSplitNow } from "../SearchSplitLines";
import { ConnectLink, useSeatText } from "../ConnectLink";
import { WhatChanged } from "../WhatChanged";
import {
  BASELINE_REASON, baselineRows, chartMarkers, compareLine, contribReason, ENGINE_ROW, saidByTiles, scopeTiles, SCOPE_LABEL, seriesOf, siteTile, siteTileDefs, yandexScopeNotes,
  type GoogleShown, type Scope, type SiteSource, type SourceNote, type TileDef, type TileModel,
} from "./overviewModel";

type Load<T> = Async<T> & { retry: () => void };
export type OverviewTab = "sources" | "pages";

/**
 * «Аналитика» → «Обзор» по согласованному прототипу (Issue 865): ряд плиток, график выбранной плитки, источники
 * визитов и лучшие статьи. Все блоки берут один период, одну систему и один охват; что фильтр не поддерживает,
 * сказано прямо, данные другой системы не подставляются.
 */
export function Overview({ period, range, system, scope, google, support, noGoogle, openTab }: { period: AnalyticsPeriod; range: DateRange | null; system: System; scope: Scope; google: GoogleShown; support: boolean; noGoogle: boolean; openTab: (t: OverviewTab) => void }) {
  const api = useApi();
  // свой диапазон (решение 879): даты идут в каждый запрос; ключ дат в зависимостях, чтобы смена дат перезапрашивала
  const r = period === "custom" && range ? range : undefined;
  const rk = r ? `${r.from}/${r.to}` : "";
  const opt = r ? { range: r } : undefined;
  // каждый источник запрашивается один раз на период: плитки и график читают один ответ (Issue #808); Google и GA4 без
  // показа не запрашиваются (режим поддержки, решение 110; GA4 по согласию, решение 802)
  const search = useAsync<MetricPeriods | null>(() => api.getMetricPeriods("search", period, opt), [api, period, rk]);
  const goals = useAsync<MetricPeriods | null>(() => api.getMetricPeriods("goals", period, opt), [api, period, rk]);
  const gsearch = useAsync<MetricPeriods | null>(() => (google.gsc ? api.getMetricPeriods("google_search", period, opt) : Promise.resolve(null)), [api, period, rk, google.gsc]);
  const gtraffic = useAsync<MetricPeriods | null>(() => (google.ga4 ? api.getMetricPeriods("google_traffic", period, opt) : Promise.resolve(null)), [api, period, rk, google.ga4]);
  // За свои даты сервер считает вклад суммой дней. Поддержке сервер скрывает числа Google.
  const contrib = useAsync<ArticlesContribution | null>(() => api.getArticlesContribution(period, r), [api, period, rk]);
  // Яндекс по адресам статей под фильтром групп (решение 879): сервер сам говорит, считается ли группа
  const yscope = useAsync<MetricPeriods | null>(
    () => (scope === "site" || support ? Promise.resolve(null) : api.getMetricPeriods("search", period, { ...opt, scope: scope === "echo" ? "echo" : "rest" })),
    [api, period, rk, scope, support],
  );
  // отметки графика (решение 879): выход статей и проверенные правки; поддержке маршрут открыт
  const marks = useAsync<ChartMarkers | null>(() => api.getChartMarkers(period, r), [api, period, rk]);
  const states: Record<SiteSource, Load<MetricPeriods | null>> = { search, goals, google_search: gsearch, google_traffic: gtraffic };
  const sources = <SourcesMini period={period} range={r ?? null} system={system} scope={scope} openTab={openTab} />;
  const markers = marks.status === "ready" ? marks.data : null;
  const off = useSiteOff();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const seat = me !== null && isSeat(me);
  const own = useSeatText();
  // Ни один источник не отдает ни чисел, ни дней ряда, а причина у всех одна: говорим ее один раз сверху, а не в каждом
  // блоке. Так у кабинета, который ведет сотрудник, и пока не указан сам сайт. Разные причины показываем по отдельности.
  const asked = [search, goals, ...(google.gsc ? [gsearch] : []), ...(google.ga4 ? [gtraffic] : [])];
  const closed = asked.flatMap((st) => (st.status === "ready" && st.data && st.data.status !== "ok" && !st.data.days?.some((d) => d.state === "ok") && !["history_short", "incomplete_period"].includes(st.data.reason ?? "") ? [st.data] : []));
  const said = [...new Set(closed.map((p) => periodNotes(p).blocked))];
  if (scope === "site" && !off && closed.length === asked.length && said.length === 1 && said[0] && (seat || closed.every((p) => p.reason === "site_missing"))) {
    return (
      <EmptyState title="Чисел пока нет" action={<ConnectLink className="btn sm" />}>
        {sentence(own(said[0]))}
      </EmptyState>
    );
  }
  return (
    <div className="stack-lg">
      {scope === "site" ? (
        <SiteOverview period={period} range={r ?? null} system={system} google={google} states={states} markers={markers} sources={sources} />
      ) : (
        <ScopeOverview scope={scope} period={period} system={system} google={google} support={support} contrib={contrib} yandex={yscope} markers={markers} />
      )}
      {scope !== "site" && sources}
      {scope !== "site" ? (
        <p className="small muted" data-role="wc-note">«Что изменилось» считается по всему сайту: блок виден при «Весь сайт».</p>
      ) : (
        <WhatChanged period={period} range={range} system={noGoogle ? "yandex" : system} />
      )}
      {scope === "site" && <SearchSplitNow system={system} />}
      {scope === "site" && !off && (
        <Section title="Сейчас на сайте">
          <FreshNow system={system} google={google} />
        </Section>
      )}
      <TopArticles system={system} scope={scope} google={google} support={support} contrib={contrib} />
    </div>
  );
}

function Notes({ notes: raw }: { notes: SourceNote[] }) {
  const own = useSeatText();
  // одинаковая причина у нескольких источников одной строкой: «Поиск Яндекса, Яндекс Метрика: адрес сайта не указан»
  const notes: SourceNote[] = [];
  for (const note of raw) {
    const n = { ...note, text: own(note.text) };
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
          {(n.lead || n.connect) && (
            <>
              {" "}
              <ConnectLink lead={n.lead} />
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

const googleIsOff = (st: Load<MetricPeriods | null>) => st.status === "ready" && st.data?.reason === "google_not_connected";

const MARKS_TRUNCATED = "Отметок за период слишком много: на графике показаны не все.";

const SOURCE_TITLE: Record<SiteSource, string> = { search: "Поиск Яндекса", goals: "Яндекс Метрика", google_search: "Поиск Google", google_traffic: "Google Analytics 4" };

function SiteOverview({ period, range, system, google, states, markers: marks, sources }: { sources: React.ReactNode; period: AnalyticsPeriod; range: DateRange | null; system: System; google: GoogleShown; states: Record<SiteSource, Load<MetricPeriods | null>>; markers: ChartMarkers | null }) {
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
  const stops = used.map((s) => { const st = states[s]; return { key: s, reason: st.status === "ready" && st.data && periodNotes(st.data).blocked ? st.data.reason : null }; });
  const setupWhy = useSetupWhy(stops, true);
  // сайт отключен: у источника без чисел «нет данных» без причины, ссылки и срока (№1206, замечание 46)
  const off = useSiteOff();
  const notes: SourceNote[] = [];
  for (const s of off ? [] : used) {
    const st = states[s];
    if (st.status !== "ready" || !st.data) continue;
    const n = periodNotes(st.data);
    const lead = setupWhy(stops.find((x) => x.key === s)!);
    if (lead) notes.push({ source: SOURCE_TITLE[s], text: sentence(lead.note), connect: false, lead });
    else if (saidByTiles(defs.filter((d) => d.source === s), st.data)) continue;
    else if (n.blocked) notes.push({ source: SOURCE_TITLE[s], text: n.blocked, connect: needsConnectLink({ status: st.data.status, reason: st.data.reason }) });
    else if (n.compare) notes.push({ source: SOURCE_TITLE[s], text: n.compare, connect: false });
  }
  if (system !== "all") notes.push({ source: "Визиты и заявки", text: `Метрика считает их по всем источникам вместе, по системам они не делятся, поэтому видны при «Все системы». Визиты из поиска ${system === "google" ? "Google" : "Яндекса"} в блоке «Откуда пришли».`, connect: false });
  const p = sel ? states[sel.def.source] : null;
  const data = p && p.status === "ready" ? p.data : null;
  const ser = data && sel ? seriesOf(data, sel.def.key) : null;
  const hasPrev = period !== "start" && Boolean(ser?.previous.some((v) => v !== null));
  const markers = ser && marks ? chartMarkers(marks.markers, ser.days) : [];
  const fmt = sel?.def.kind === "dec" ? (v: number) => fmtValue(v, "dec") : undefined;
  // Google по желанию: пока он не подключен, плитки нет, о нем говорит строка под плитками
  const tiles = models.filter(({ def, state }) => !(def.source.startsWith("google_") && googleIsOff(state)));
  return (
    <>
      {tiles.length > 0 && <KpiRow label="Показатели за период">
        {tiles.map(({ def, m, state }, i) =>
          // закрытый источник одной плиткой, а не тремя «нет данных» подряд; только если закрыты все его плитки, иначе
          // плитка без дней остается на месте с «нет данных» (неполный период: часть показателей с числами)
          m?.blocked && models.every((x) => x.def.source !== def.source || x.m?.blocked) ? (
            models.findIndex((x) => x.def.source === def.source) === i ? (
              <KpiTile key={def.source} label={SOURCE_TITLE[def.source]} value={NO_DATA} foot={def.origin} warn={off ? undefined : WHY_BELOW} data={{ source: def.source, blocked: "true" }} />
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
              warn={state.status === "error" ? "не загрузилось" : off && m?.warn === WHY_BELOW ? undefined : m?.warn}
              selected={sel?.def.id === def.id}
              onSelect={m?.chartable ? () => setPicked(def.id) : undefined}
              data={{ source: def.source, metric: def.key }}
            />
          ),
        )}
      </KpiRow>}
      {failed.length > 0 && <ErrorState title="Часть чисел не загрузилась" hint={`Не загрузилось: ${failed.map((s) => SOURCE_TITLE[s]).join(", ")}.`} onRetry={() => failed.forEach((s) => states[s].retry())} />}
      <Notes notes={notes} />
      <div className="an-chart-pair">
      <Section
        title={sel ? `${sel.def.label} по дням` : "График по дням"}
        label="График"
        aside={
          <Hint>
            Точка: число одного дня из того же источника, что и плитка. Пунктир: прошлый период той же длины, день к дню.
            Штриховка: дни без данных, это не ноль. Плашка зеленая или красная только при заметном изменении вне обычных
            колебаний; при малой базе вместо процента «было N». {period === "start" ? "" : compareLine(period)} {sel?.def.lowerIsBetter ? "Позиция: чем меньше число, тем выше страница в выдаче." : ""}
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
              {sel.def.origin}{data?.current ? `, ${periodRange(data.current, fmtDate)}` : ""}.
              {period === "start" ? ` ${compareLine(period)}` : ""}
              {marks?.truncated ? ` ${MARKS_TRUNCATED}` : ""}
            </p>
          </>
        ) : (
          <p className="small" data-role="chart-empty">Чисел по дням за период «{periodLabel(period, range)}» нет{off ? "" : ": причина у источника выше"}.</p>
        )}
      </Section>
      {sources}
      </div>
      {period !== "start" && <BaselineBlock defs={defs} states={states} />}
    </>
  );
}

/**
 * Сравнение с исходным срезом на момент подключения (решение 85, 879, п. 3) для 28, 90 дней и своих дат: средний месяц
 * периода против среза. У «С начала работы» это уже плашки плиток, блок не повторяется. Только Яндекс и Метрика.
 */
function BaselineBlock({ defs, states }: { defs: TileDef[]; states: Record<SiteSource, Load<MetricPeriods | null>> }) {
  const groups = (["search", "goals"] as const)
    .filter((s) => defs.some((d) => d.source === s))
    .map((s) => {
      const st = states[s];
      const p = st.status === "ready" ? st.data : null;
      return { s, b: p?.baseline ?? null, rows: baselineRows(p?.baseline, defs.filter((d) => d.source === s)) };
    })
    .filter((g) => g.b);
  // сравнить нечего ни у одного источника: блок без чисел не занимает место
  if (!groups.some((g) => g.rows.length)) return null;
  return (
    <Section
      title="С момента подключения"
      label="Сравнение с исходным срезом"
      aside={<Hint>Числа сняты и сохранены до нашей первой статьи на сайте. Нынешние приведены к такому же среднему месяцу (30 дней).</Hint>}
    >
      <div className="an-base-pair">
      {groups.map(({ s, b, rows }) =>
        rows.length ? (
          <div key={s} className="stack" style={{ gap: 4 }} data-baseline={s}>
            <p className="small muted">
              {SOURCE_TITLE[s]}: в среднем за месяц{b!.from && b!.to ? `, сравниваем с ${periodRange({ from: b!.from, to: b!.to }, fmtDate)}, до нашей первой статьи на сайте` : ", сравниваем со временем до нашей первой статьи на сайте"}
            </p>
            <ul className="an-base">
              {rows.map((r) => {
                const def = defs.find((d) => d.source === s && d.key === r.key)!;
                return (
                  <li key={r.key} data-metric={r.key}>
                    <span>{r.label}</span>
                    <span className="num">{fmtValue(r.before, def.kind)} → {fmtValue(r.now, def.kind)}</span>
                    <DeltaChip
                      d={deltaView({
                        key: r.key, kind: def.kind, prev: r.before, cur: r.now, lowerIsBetter: def.lowerIsBetter,
                        // позиция сравнивается только при достаточных показах в обоих числах (как у плиток)
                        impressions: r.key === "avg_position" ? { prev: b!.values?.impressions ?? null, cur: b!.current?.impressions ?? null } : undefined,
                      })}
                    />
                  </li>
                );
              })}
            </ul>
          </div>
        ) : (
          <p key={s} className="small" data-baseline={s}>
            {SOURCE_TITLE[s]}: сравнения с исходным срезом нет, {BASELINE_REASON[b!.reason ?? ""] ?? "данных пока нет."}
          </p>
        ),
      )}
      </div>
      {/* оговорка видна без «?»: изменение рядом с «до нашей первой статьи» не должно читаться как наш результат (решение 134) */}
      <p className="small muted">Это наблюдение: изменение могло случиться и по другим причинам.</p>
    </Section>
  );
}

/** Яндекс по адресам статей (решение 154, 879): плитки показов и переходов группы «Материалы Echo AI». */
const yandexScopeTiles = (scope: Exclude<Scope, "site">): TileDef[] => {
  const [what, where] = scope === "echo" ? ["статей", "на статьи"] : ["остальных страниц", "на остальные страницы"];
  const origin = `Яндекс Вебмастер, запросы по адресам ${scope === "echo" ? "статей" : "остальных страниц"}`;
  return [
    { id: "yscope:impressions", source: "search", key: "impressions", label: `Показы ${what} в Яндексе`, kind: "int", system: "yandex", origin },
    { id: "yscope:clicks", source: "search", key: "clicks", label: `Переходы ${where} из Яндекса`, kind: "int", system: "yandex", origin },
  ];
};

function ScopeOverview({ scope, period, system, google, support, contrib, yandex, markers: marks }: { scope: Exclude<Scope, "site">; period: AnalyticsPeriod; system: System; google: GoogleShown; support: boolean; contrib: Load<ArticlesContribution | null>; yandex: Load<MetricPeriods | null>; markers: ChartMarkers | null }) {
  const [picked, setPicked] = useState<string | null>(null);
  const off = useSiteOff();
  if (contrib.status === "loading") return <LoadingBlock rows={3} label="Загружаем числа по материалам" />;
  if (contrib.status === "error") return <ErrorState title="Не удалось загрузить числа по материалам" hint={errorText(contrib.error)} onRetry={contrib.retry} />;
  const c = contrib.data;
  const { tiles, notes: why } = c ? scopeTiles(c, scope, system, support ? { gsc: false, ga4: false } : google) : { tiles: [] as TileModel[], notes: [] as SourceNote[] };
  // сайт отключен: строку закрытого источника не показываем, на плитке «нет данных»
  const closed = new Set(off ? tiles.filter((t) => t.blocked).map((t) => t.label) : []);
  const notes = why.filter((n) => !closed.has(n.source));
  if (c && c.status !== "ok" && c.reason && !c.google_search && !c.metrika && !off) notes.unshift({ source: SCOPE_LABEL[scope], text: contribReason(c.reason), connect: false });
  // свои даты начаты до выхода первой статьи: дни до нее не наши, суммы с первой статьи
  if (c?.data_from) notes.unshift({ source: SCOPE_LABEL[scope], text: `числа по статьям с ${fmtDate(c.data_from)}: со дня выхода первой статьи, раньше дни не наши.`, connect: false });
  // свои даты по «сегодня»: последние три дня сервисы еще уточняют, сумма по последний окончательный день (решение 934)
  if (c?.data_to) notes.unshift({ source: SCOPE_LABEL[scope], text: `числа по статьям по ${fmtDate(c.data_to)}: данные последних дней сервисы еще уточняют.`, connect: false });
  // Яндекс по адресам статей: ответ сервера под фильтром; не считается или нет данных: причина сервера словами
  const y = yandex.status === "ready" ? yandex.data : null;
  // у каждой статьи есть день вне охвата чтения (not_covered == articles): полной суммы нет, итог «нет данных», не 0;
  // прочитанные дни остаются на графике
  const noneCovered = Boolean(y?.scope?.articles && (y.scope.not_covered ?? 0) >= y.scope.articles);
  const yTiles = system !== "google" && y && y.status === "ok"
    ? yandexScopeTiles(scope).map((d) => {
        const m = siteTile(d, y);
        return { d, m: noneCovered ? { ...m, value: NO_DATA, delta: null, warn: "у всех статей есть дни вне охвата" } : m };
      })
    : [];
  if (system !== "google" && y && !(off && y.status !== "ok" && y.status !== "error")) notes.push(...yandexScopeNotes(y, fmtDate));
  const yLoading = system !== "google" && yandex.status === "loading";
  const yFailed = system !== "google" && yandex.status === "error" ? yandex : null;
  const chartable = yTiles.filter((t) => t.m.chartable);
  const sel = chartable.find((t) => t.d.id === picked) ?? chartable.find((t) => t.d.key === "clicks") ?? chartable[0] ?? null;
  const ser = sel && y ? seriesOf(y, sel.d.key) : null;
  const hasPrev = period !== "start" && Boolean(ser?.previous.some((v) => v !== null));
  const dm = ser && marks ? chartMarkers(marks.markers, ser.days) : [];
  return (
    <>
      {tiles.length + yTiles.length > 0 && (
        <KpiRow label={`${SCOPE_LABEL[scope]}: итоги периода`}>
          {yTiles.map(({ d, m }) => (
            <KpiTile key={d.id} label={d.label} value={m.value} delta={m.delta} spark={m.spark} foot={m.foot} warn={m.warn} selected={sel?.d.id === d.id} onSelect={m.chartable ? () => setPicked(d.id) : undefined} data={{ source: "search", metric: d.key, scope }} />
          ))}
          {tiles.map((t) => (
            <KpiTile key={t.id} label={t.label} value={t.value} foot={t.foot} warn={off && t.warn === WHY_BELOW ? null : t.warn} data={t.blocked ? { source: t.source, blocked: "true", scope } : { source: t.source, metric: t.metric, scope }} />
          ))}
        </KpiRow>
      )}
      {yLoading && <LoadingBlock rows={1} label="Загружаем числа Яндекса по статьям" />}
      {yFailed && <ErrorState title="Числа Яндекса по статьям не загрузились" hint={errorText(yFailed.error)} onRetry={yFailed.retry} />}
      <Notes notes={notes} />
      <Section title={sel ? `${sel.d.label} по дням` : "График по дням"} label="График">
        {sel && ser ? (
          <>
            <DayChart
              days={ser.days}
              current={ser.current}
              previous={hasPrev ? ser.previous : undefined}
              previousDays={hasPrev ? ser.previousDays : undefined}
              label={sel.d.label}
              ariaLabel={`${sel.d.label} по дням`}
              markers={dm}
              renderMarkerLink={(mk) => <Link to={mk.href!}>{mk.label}</Link>}
            />
            <p className="small muted an-foot" data-role="chart-note">
              {sel.d.origin}. Дни до выхода первой статьи не наши (пропуск, не ноль). Метрика и Google по статьям считаются итогом за период, их дней здесь нет.
              {period === "start" ? ` ${compareLine(period)}` : ""}
              {marks?.truncated ? ` ${MARKS_TRUNCATED}` : ""}
            </p>
          </>
        ) : (
          <p className="small" data-role="chart-unsupported">
            Для «{SCOPE_LABEL[scope]}» график по дням пока не строим: числа по страницам собираются итогом за период. Дни видны
            при «Весь сайт». Сравнения с прошлым периодом здесь тоже нет.
          </p>
        )}
      </Section>
    </>
  );
}

function SourcesMini({ period, range, system, scope, openTab }: { period: AnalyticsPeriod; range: DateRange | null; system: System; scope: Scope; openTab: (t: OverviewTab) => void }) {
  const api = useApi();
  const unsupported =
    scope !== "site" ? "Источники визитов есть только для всего сайта: по группам страниц они не делятся. Выберите «Весь сайт»." : null;
  const days: 28 | 90 = period === "90" ? 90 : 28;
  const r = period === "custom" ? range : null;
  const rk = r ? `${r.from}/${r.to}` : "";
  // система уходит на сервер (source=, решение 879): строка поиска этой системы и ее итог, чужих строк в ответе нет
  const q = useAsync<TrafficSources | null>(
    () => (unsupported ? Promise.resolve(null) : api.getTrafficSources(days, { range: r ?? undefined, source: system })),
    [api, days, rk, system, Boolean(unsupported)],
  );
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
  const lead = useStopWhy("goals", blocked ? t.reason : null);
  const off = useSiteOff();
  const own = useSeatText();
  if (off && !t.total) return <p className="small">Нет данных.</p>;
  if (lead) return <p className="small">{sentence(own(lead.note))} <ConnectLink lead={lead} /></p>;
  if (blocked && !off) return <p className="small">{own(blocked)}{needsConnectLink({ status: t.status, reason: t.reason }) && <> <ConnectLink /></>}</p>;
  // при «Яндекс» и «Google» только строка поиска этой системы (визиты по последнему переходу Метрики, решение 879)
  const engine = system === "all" ? null : ENGINE_ROW[system];
  const total = t.total?.visits ?? null;
  const rows = [...t.rows]
    .filter((r) => (engine ? r.key === engine : r.visits !== null && r.visits > 0))
    .sort((a, b) => (b.visits ?? 0) - (a.visits ?? 0))
    .slice(0, 6);
  if (!rows.length) return <p className="small">{total === 0 ? "За этот период визитов нет." : "Нет данных о распределении визитов по источникам."}</p>;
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
          ? `Яндекс Метрика: визиты людей из поиска ${system === "google" ? "Google" : "Яндекса"} (это визиты на сайт, а не показы в поиске). Остальные источники при «Все системы».`
          : `Яндекс Метрика, визиты людей${total !== null ? `, всего ${fmtValue(total)}` : ""}.`}{" "}
        {t.period ? periodRange(t.period, fmtDate) : ""}. Последний сбор: {fmtDate(t.fetched_at)}.
      </p>
    </>
  );
}

function TopArticles({ system, scope, google, support, contrib }: { system: System; scope: Scope; google: GoogleShown; support: boolean; contrib: Load<ArticlesContribution | null> }) {
  const off = useSiteOff();
  const own = useSeatText();
  const body = (() => {
    if (contrib.status === "loading") return <LoadingBlock rows={4} label="Загружаем статьи" />;
    if (contrib.status === "error") return <ErrorState title="Не удалось загрузить статьи" hint={errorText(contrib.error)} onRetry={contrib.retry} />;
    const c = contrib.data;
    if (!c) return null;
    if (c.status !== "ok") return <p className="small">{off ? "Нет данных." : own(contribReason(c.reason))}</p>;
    const g = !support && google.gsc && system !== "yandex" && c.google_search?.status === "ok";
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
      const why = off || !b || b.status === "ok" ? "" : ` ${own(contribReason(b.reason, src))}`;
      return <p className="small" data-role="unsupported">{system === "google" ? "Чисел Google по статьям нет." : "Чисел Метрики по статьям нет."}{why}</p>;
    }
    const part = (v: number | null, key: string) => (v === null ? NO_DATA : atLeast(fmtValue(v), c.metrika?.unnamed, key));
    const cols: SortColumn<ContributionTop>[] = [
      { key: "title", label: "Статья", value: (r) => r.title ?? r.url, render: (r) => <a href={r.url} target="_blank" rel="noreferrer">{r.title ?? r.url}</a> },
      { key: "published_on", label: "Вышла", value: (r) => r.published_on || null, render: (r) => (r.published_on ? fmtDate(r.published_on) : NO_DATA), firstDir: "desc" },
    ];
    if (g) cols.push({ key: "impressions", label: "Показы в Google", value: (r) => r.impressions, numeric: true }, { key: "clicks", label: "Переходы из Google", value: (r) => r.clicks, numeric: true });
    if (m) cols.push({ key: "visits", label: "Визиты из поиска", value: (r) => r.visits, render: (r) => part(r.visits, "visits"), numeric: true, title: "Визиты людей из поиска, вошедших на сайт через статью (Метрика)" }, { key: "leads", label: "Заявки", value: (r) => r.leads, render: (r) => part(r.leads, "leads"), numeric: true });
    const table = <SortTable rows={c.top} columns={cols} rowKey={(r) => r.publication_id} caption="Лучшие статьи Echo AI за период" initial={{ key: m ? "visits" : "clicks", dir: "desc" }} limit={5} empty="Чисел по статьям за этот период еще нет." />;
    const hidden = m && hasUnnamed(c.metrika?.unnamed, "visits") ? <p className="small muted" data-role="unnamed-note">{UNNAMED_WHY}, поэтому визитов и заявок у статей может быть больше.</p> : null;
    if (scope !== "rest") return hidden ? <>{table}{hidden}</> : table;
    // при «Остальных страницах» таблица остается про статьи: своей таблицы у остальных страниц нет, говорим это прямо
    return (
      <>
        <p className="small muted" data-role="scope-note">Здесь только статьи Echo AI: по остальным страницам таблицы пока нет.</p>
        {table}
        {hidden}
      </>
    );
  })();
  return (
    <Section title="Лучшие статьи Echo AI" className="an-top" aside={<Hint>Только то, что пришло через адреса наших статей: Google по странице статьи, Метрика по странице входа. Весь рост сайта статьям не приписываем.</Hint>}>
      {body}
    </Section>
  );
}
