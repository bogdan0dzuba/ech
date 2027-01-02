import "../styles/analytics.css";
import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useParams, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type WeeklyReport, type MonthTrafficLine } from "../api/types";
import { useSessionOptional, useSiteOff, useTeam } from "../auth/session";
import { SITE_URL } from "../brand";
import { decodeHost } from "../domain";
import { errorText, projectErrorText } from "../errors";
import { googleVisible } from "../google";
import { GOOGLE_HIDDEN } from "../roles";
import { atLeast, hasUnnamed, UNNAMED_WHY } from "../unnamed";
import { Section } from "../ui/Hint";
import { DeltaChip, KpiRow, KpiTile } from "../ui/KpiTile";
import { withContact } from "../ui/contact";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { noteText, systemTitle } from "./aiVisibilityModel";
import { contribReason, pct } from "./analytics/overviewModel";
import { fmtValue, periodRange } from "./analyticsModel";
import { articlesYandexText, failedText, isWeekKey, noteFor, pendingText, ruleTitle, signalText, systemName, weekBlock, weekDelta, weekLabel, weekReason } from "./weeklyReportModel";

const LIST = "/analytics";
const SHOWN = 4;

/** «Аналитика» → «Обзор»: отчеты по неделям (Issue #723, docs/WEEKLY-REPORT.md, раздел 7.1). */
export function WeeklyReportList() {
  const api = useApi();
  const q = useAsync(async () => api.listWeeklyReports(), [api]);
  const [all, setAll] = useState(false);
  // отключенному сайту отчеты не собираются: сроков не обещаем
  const off = useSiteOff();
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем отчеты по неделям" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить отчеты по неделям" hint={errorText(q.error)} onRetry={q.retry} />;
  const { weeks, project_id } = q.data;
  const pending = off ? null : q.data.pending;
  if (!weeks.length) {
    // у нового сайта сервер называет прошлую неделю, даже если она раньше первой собираемой: неделю и день не называем
    const first = off
      ? "Пока сайт отключен, новые отчеты не собираются."
      : pending && pending.reason !== "no_data_yet"
        ? pendingText(pending)
        : "Первый отчет появится после первой полной недели с числами, обычно в среду после нее.";
    return (
      <Section title="Отчеты по неделям">
        <p className="small" data-role="weekly-empty">Отчетов по неделям пока нет. {withContact(first)}</p>
      </Section>
    );
  }
  const search = project_id ? `?project=${encodeURIComponent(project_id)}` : "";
  return (
    <Section title="Отчеты по неделям" className="mr-list">
      <p className="small muted">Что было за каждую неделю: поиск, визиты и заявки, наши статьи и нейросети.</p>
      <ul className="mr-months">
        {(all ? weeks : weeks.slice(0, SHOWN)).map((w) => (
          <li key={w.week_start}>
            {w.status === "skipped" ? <span>{weekLabel(w.week_start)}</span> : <Link to={`/analytics/weeks/${w.week_start}${search}`}>{weekLabel(w.week_start)}</Link>}
            <span className="small muted">
              {w.status === "skipped" ? "неделя пропущена" : `готов ${fmtDate(w.built_at)}${w.late ? ", позже обычного" : ""}${w.signals_new ? `, новых наблюдений: ${w.signals_new}` : ""}`}
            </span>
          </li>
        ))}
      </ul>
      {!all && weeks.length > SHOWN && <button type="button" className="btn sm" onClick={() => setAll(true)}>Показать все</button>}
      {pending && <p className="small" data-role="weekly-pending">{withContact(pendingText(pending))}</p>}
    </Section>
  );
}

/** Адреса переходов по ссылке с проектом, которые уже открыли: смена сайта пересоздает экран, а ссылка остается. */
const opened = new Set<string>();

export default function WeeklyReportPage() {
  const { week = "" } = useParams();
  const [params] = useSearchParams();
  const { key } = useLocation();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const current = me?.client?.id ?? null;
  const want = params.get("project");
  const other = Boolean(want && current && want !== current);
  const visit = `${key}:${week}:${want}`;
  const [lost, setLost] = useState(false);
  const left = other && (lost || opened.has(visit));
  const [failed, setFailed] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const asked = useRef<string | null>(null);
  const switchProject = session?.switchProject;
  const support = Boolean(me?.support);
  useEffect(() => {
    if (want && want === current) opened.add(visit);
  }, [want, current, visit]);
  useEffect(() => {
    if (!other || left || support || !want || !switchProject || asked.current === `${want}:${attempt}`) return;
    asked.current = `${want}:${attempt}`;
    // false: пока переключали, человек выбрал другой сайт
    void switchProject(want).then((done) => { if (!done) setLost(true); }, setFailed);
  }, [other, left, support, want, switchProject, attempt]);
  // человек сам переключил сайт: отчет остался у прежнего, уходим к списку нынешнего
  if (left) return <Navigate to={LIST} replace />;
  const title = isWeekKey(week) ? `Отчет за неделю ${weekLabel(week)}` : "Отчет за неделю";
  const back = <Link className="btn sm" to={LIST}>Все отчеты</Link>;
  if (other) {
    // без переключения открылась бы та же неделя другого сайта
    const denied = failed instanceof ApiRequestError && failed.code === "project_not_found";
    return (
      <>
        <PageHead title={title}>{back}</PageHead>
        {support
          ? <EmptyState title="Нет доступа к этому отчету">Он относится к другому сайту. Режим поддержки открыт только для этого.</EmptyState>
          : denied
            ? <EmptyState title="Нет доступа к этому отчету">{projectErrorText(failed)}</EmptyState>
            : failed
              ? <ErrorState title="Не удалось открыть отчет" hint={projectErrorText(failed)} onRetry={() => { setFailed(null); setAttempt((n) => n + 1); }} />
              : <LoadingBlock rows={6} label="Открываем нужный сайт" />}
      </>
    );
  }
  return <Report key={`${current}:${week}`} week={week} title={title} back={back} />;
}

function Report({ week, title, back }: { week: string; title: string; back: React.ReactNode }) {
  const api = useApi();
  const known = isWeekKey(week);
  const q = useAsync<WeeklyReport | null>(() => (known ? api.getWeeklyReport(week) : Promise.resolve(null)), [api, week, known]);
  const missing = q.status === "error" && q.error instanceof ApiRequestError && q.error.status === 404;
  if (q.status === "loading") return (<><PageHead title={title}>{back}</PageHead><LoadingBlock rows={6} label="Загружаем отчет" /></>);
  if (missing || (q.status === "ready" && !q.data)) {
    return (<><PageHead title={title}>{back}</PageHead><EmptyState title="Такого отчета нет">Он еще не собран, или ссылка неверна.</EmptyState></>);
  }
  if (q.status === "error") return (<><PageHead title={title}>{back}</PageHead><ErrorState title="Не удалось загрузить отчет" hint={errorText(q.error)} onRetry={q.retry} /></>);
  const r = q.data!;
  const host = r.site ? decodeHost(r.site.replace(/^https?:\/\//, "").replace(/\/.*$/, "")) : null;
  if (r.skipped) {
    return (<><PageHead title={title}>{back}</PageHead><EmptyState title="Эта неделя пропущена">Отчет за нее не собирался. Это не значит, что на сайте ничего не происходило.</EmptyState></>);
  }
  return (
    <>
      <PageHead title={title} sub={[host, `по данным на ${fmtDate(r.built_at)}`, r.late && "собран позже обычного"].filter(Boolean).join(" · ")}>{back}</PageHead>
      <div className="stack-lg">
        {failedText(r.failed) && <p className="card" role="status" data-role="weekly-failed">{failedText(r.failed)}</p>}
        <Numbers r={r} />
        <Articles r={r} />
        <Indexing r={r} />
        <Traffic r={r} />
        <Ai r={r} />
        <Start r={r} />
        <Signals r={r} />
        <Notes r={r} />
        <Team r={r} />
      </div>
    </>
  );
}

function Numbers({ r }: { r: WeeklyReport }) {
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const yandex = weekBlock(r.yandex, "yandex");
  const google = weekBlock(r.google, "google");
  // сервер Google не предлагает и чисел за неделю нет: блока нет, «подключите» не пишем
  const offered = !me || googleVisible(me) || google.tiles.length > 0;
  return (
    <>
      <Block title="Весь сайт: Яндекс" b={yandex} previous={r.previous_week} />
      {r.google_hidden ? (
        <Section title="Весь сайт: Google"><p className="small">{GOOGLE_HIDDEN}</p></Section>
      ) : offered ? (
        <Block title="Весь сайт: Google" b={google} previous={r.previous_week} />
      ) : null}
    </>
  );
}

function Block({ title, b, previous }: { title: string; b: ReturnType<typeof weekBlock>; previous: WeeklyReport["previous_week"] }) {
  if (!b.tiles.length && !b.notes.length) return null;
  return (
    <Section title={title} aside={previous && b.tiles.some((t) => t.delta) ? <span className="small muted">сравнение с {periodRange(previous, fmtDate)}</span> : undefined}>
      {b.tiles.length > 0 && (
        <KpiRow label={title}>
          {b.tiles.map((t) => <KpiTile key={t.id} label={t.label} value={t.value} delta={t.delta} foot={t.origin} data={{ source: t.source, metric: t.metric }} />)}
        </KpiRow>
      )}
      {b.tiles.some((t) => t.delta?.title.includes("мало данных")) && <p className="small muted mr-notes">Где прошлая неделя мала, вместо процента показано «было»: мало данных для процентов.</p>}
      {b.notes.length > 0 && (
        <ul className="an-notes mr-notes">
          {b.notes.map((n) => <li key={n.text}><strong>{n.source}:</strong> {n.text}</li>)}
        </ul>
      )}
    </Section>
  );
}

function Articles({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  const a = r.articles;
  if (!a) return null;
  const { metrika, google } = a;
  const yandex = articlesYandexText(a.yandex, team, fmtDate);
  const was = (key: string) => { const v = a.metrika_previous[key]; return v === null || v === undefined ? "" : `, неделей раньше ${fmtValue(v)}`; };
  const tiles: { metric: string; label: string; value: string; foot: string }[] = [];
  if (metrika?.status === "ok") {
    for (const [metric, label, basis] of [["visits", "Визиты из поиска через статьи", "визитов из поиска"], ["leads", "Заявки в этих визитах", "заявок из поиска"]] as const) {
      if (metric === "leads" && metrika.leads_reason === "not_chosen") continue;
      const v = metrika.values[metric] ?? null, share = metrika.share[metric] ?? null;
      const part = v !== null && share !== null ? `${atLeast(pct(share), metrika.unnamed, metric)} от ${fmtValue(metrika.site[metric] ?? null)} ${basis}` : "Яндекс Метрика";
      tiles.push({ metric, label, value: v === null ? fmtValue(v) : atLeast(fmtValue(v), metrika.unnamed, metric), foot: `${part}${was(metric)}` });
    }
  }
  if (google?.status === "ok") {
    tiles.push({ metric: "google_impressions", label: "Показы статей в Google", value: fmtValue(google.values.impressions ?? null), foot: "Google Search Console" });
    tiles.push({ metric: "google_clicks", label: "Переходы на статьи из Google", value: fmtValue(google.values.clicks ?? null), foot: "Google Search Console" });
  }
  return (
    <Section title="Статьи Echo AI">
      <p>
        За неделю вышло {plural(a.published_week, "статья", "статьи", "статей")}, всего на сайте {a.published_total}.
        {a.package ? ` По пакету вышло ${a.package.published} из ${a.package.obligation}.` : ""}
      </p>
      {tiles.length > 0 && (
        <div className="mr-notes">
          <KpiRow label="Статьи Echo AI">
            {tiles.map((t) => <KpiTile key={t.metric} label={t.label} value={t.value} foot={t.foot} data={{ source: "articles", metric: t.metric }} />)}
          </KpiRow>
        </div>
      )}
      {metrika && metrika.status !== "ok" && <p className="small mr-notes">Яндекс Метрика по статьям: {metrika.reason === "days_missing" ? "за часть дней чисел нет. Это не ноль." : contribReason(metrika.reason, "metrika")}</p>}
      {google && google.status !== "ok" && !["not_connected", "no_permission", "action_required", "no_site", "site_missing"].includes(google.reason ?? "") && <p className="small mr-notes">Google по статьям: {google.reason === "days_missing" ? "за часть дней чисел нет. Это не ноль." : contribReason(google.reason, "google_search")}</p>}
      {metrika?.status === "ok" && hasUnnamed(metrika.unnamed, "visits") && <p className="small muted mr-notes">{UNNAMED_WHY}, поэтому у статей их может быть больше.</p>}
      {yandex && <p className="small mr-notes" data-role="articles-yandex">{yandex}</p>}
      {a.young > 0 && <p className="small muted">Статей младше 28 дней: {a.young}. Судить по их числам рано.</p>}
    </Section>
  );
}

const INDEX_ROWS = [
  ["articles_published", "Статей опубликовано"],
  ["articles_in_search", "Из них в поиске"],
  ["articles_not_in_search_14d", "Не в поиске дольше 14 дней"],
  ["pages_in_search", "Страниц сайта в поиске"],
] as const;

/** Состояние индексации: рабочая часть команды, как вкладка «Индексация». */
function Indexing({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  const idx = r.indexing;
  if (!team || !idx) return null;
  return (
    <Section title="Индексация в Яндексе" aside={<span className="small muted">на {fmtDate(idx.day)}</span>}>
      <KpiRow label="Индексация в Яндексе">
        {INDEX_ROWS.map(([k, label]) => {
          const was = idx.previous[k];
          return <KpiTile key={k} label={label} value={fmtValue(idx.values[k] ?? null)} foot={was === null || was === undefined ? "Яндекс Вебмастер" : `неделей раньше ${fmtValue(was)}`} data={{ source: "indexing", metric: k }} />;
        })}
      </KpiRow>
    </Section>
  );
}

function Cell({ l, k }: { l: MonthTrafficLine; k: "visits" | "leads" }) {
  const c = l[k] === null ? null : l.change?.[k];
  const d = c && !(c.now === 0 && c.before === 0) ? weekDelta(k, "int", c) : null;
  return <td className="r" data-col={k} data-label={k === "visits" ? "визиты" : "заявки"}><span className="mr-num">{fmtValue(l[k])}</span>{d ? <> <DeltaChip d={d} /></> : null}</td>;
}

function Traffic({ r }: { r: WeeklyReport }) {
  const t = r.traffic;
  if (!t) return null;
  if (t.status !== "ok" || !t.total) {
    return <Section title="Откуда пришли люди"><p className="small">{weekReason(t.status, t.reason, "goals")}</p></Section>;
  }
  const leads = t.leads === "ok";
  const row = (l: MonthTrafficLine, cls?: string) => (
    <tr key={l.key} data-row={l.key} className={cls}><td>{l.label}</td><Cell l={l} k="visits" />{leads && <Cell l={l} k="leads" />}</tr>
  );
  return (
    <Section title="Откуда пришли люди" aside={<span className="small muted">Яндекс Метрика</span>}>
      <div className="table-wrap">
        <table className="t mr-table">
          <thead><tr><th>Источник</th><th className="r">Визиты</th>{leads && <th className="r">Заявки</th>}</tr></thead>
          <tbody>
            {row(t.total, "mr-total")}
            {t.lines.map((l) => row(l))}
          </tbody>
        </table>
      </div>
      <div className="stack mr-notes" style={{ gap: 4 }}>
        {t.ai.length > 0 && <p className="small">Из нейросетей: {t.ai.map((l) => `${l.label} ${fmtValue(l.visits)}`).join(", ")}. Эти визиты уже входят в строку «Нейросети».</p>}
        {t.leads === "not_chosen" && <p className="small">Заявок в таблице нет: не выбраны цели Метрики, которые считать заявками. Их выбирают в «Настройках».</p>}
        {t.leads === "no_data" && <p className="small">Заявок в таблице нет: за часть дней они не посчитаны по выбранным целям. Это не ноль.</p>}
        {t.data_from && <p className="small">Визиты есть с {fmtDate(t.data_from)}: раньше счетчик визитов не видел.</p>}
        {t.previous_reason && <p className="small">{weekReason("no_data", t.previous_reason, "goals")}</p>}
      </div>
    </Section>
  );
}

function Ai({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  const ai = r.ai;
  if (!ai) return null;
  const robots = team ? ai.robots : null;
  if (!ai.runs.length && !ai.last_measured_on && robots === null) return null;
  return (
    <Section title="Что отвечают нейросети">
      {ai.runs.length ? (
        <ul className="mr-items mr-ai">
          {ai.runs.map((s) => (
            <li key={`${s.system}-${s.kind}-${s.measured_on}`} data-system={s.system}>
              <span className="mr-title"><strong>{systemTitle(s)}</strong> <span className="small muted">замер {fmtDate(s.measured_on)}</span></span>
              <span>
                {s.mention_share === null
                  ? noteText({ conclusion: false, note: s.note, general_answered: 0, general_total: 0 })?.replace(/: 0 из 0/, "")
                  : s.mention_share ? `Компанию или ее сайт назвали в ${Math.round(s.mention_share * 100)}% ответов.` : "Компанию пока не назвали ни в одном ответе."}
              </span>
            </li>
          ))}
        </ul>
      ) : ai.last_measured_on ? (
        <p>На этой неделе ответы не замеряли. Последний замер: {fmtDate(ai.last_measured_on)}.</p>
      ) : null}
      {robots !== null && <p className="small muted" data-role="robots">Визитов роботов нейросетей на статьи блога: {robots}. Визит робота это не цитирование.</p>}
    </Section>
  );
}

/** Средний месяц с начала работы против месяца до нее: без контрольной группы, своей заслугой не называем. */
function Start({ r }: { r: WeeklyReport }) {
  const tiles = r.start.flatMap((s) => {
    const source = { key: s.source, title: s.title, origin: s.origin, status: "ok" as const, reason: null, values: s.current?.values ?? null, changes: {} };
    return weekBlock([source], s.source.startsWith("google_") ? "google" : "yandex").tiles.map((t) => {
      const was = s.previous?.values[t.metric] ?? null;
      return { ...t, foot: was === null ? "до начала работы чисел нет" : `до начала работы: ${fmtValue(was, t.metric === "avg_position" ? "dec" : "int")}` };
    });
  });
  if (!tiles.length) return null;
  return (
    <Section title="С начала работы" aside={<span className="small muted">в среднем за месяц, без контрольного сравнения</span>}>
      <KpiRow label="С начала работы">
        {tiles.map((t) => <KpiTile key={t.id} label={t.label} value={t.value} foot={t.foot} data={{ source: `start-${t.source}`, metric: t.metric }} />)}
      </KpiRow>
    </Section>
  );
}

function Signals({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  const s = r.signals;
  const notCounted = team ? s.not_counted : [];
  const quiet = s.built && !s.items.length && s.complete;
  const hidden = team ? s.google_counts.reduce((sum, g) => sum + g.count, 0) : 0;
  if (!s.items.length && !notCounted.length && !quiet && !hidden) return null;
  const sourceTitle = (key: string) => r.team.sources.find((x) => x.key === key)?.title || "Источник";
  return (
    <Section title="Что заметили">
      {hidden > 0 && <p className="small">Наблюдений по Google: {hidden}. Что в них, видит только тот, кто ведет сайт.</p>}
      {quiet && <p className="small">Правила за эту неделю ничего не заметили.</p>}
      {s.items.length > 0 && (
        <ul className="mr-items">
          {s.items.map((i) => (
            <li key={`${i.rule}-${i.system}-${i.subject}`} data-rule={i.rule}>
              <span className="mr-title">
                <strong>{ruleTitle(i.rule, i.numbers)}</strong> <span className="small muted">{systemName(i.system)}{i.is_new ? ", новое" : ""}{i.audience === "team" ? ", видит команда" : ""}</span>
              </span>
              {i.article && (i.article.url ? <a className="mr-title" href={i.article.url} target="_blank" rel="noopener noreferrer">{i.article.title}</a> : <span className="mr-title">{i.article.title}</span>)}
              {i.subject_kind === "query" && <span className="mr-title">{i.query ? `«${i.query}»` : "Запрос больше не в списке Яндекса, его текст не хранится."}</span>}
              <span>{signalText(i, sourceTitle)}</span>
            </li>
          ))}
        </ul>
      )}
      {notCounted.length > 0 && (
        <ul className="an-notes mr-notes" data-role="not-counted">
          {notCounted.map((x) => <li key={`${x.rule}-${x.system}`} className="muted">{ruleTitle(x.rule)}, {systemName(x.system)}: не считалось, {x.text}</li>)}
        </ul>
      )}
    </Section>
  );
}

function Notes({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  if (!r.notes.length && !r.updates.length) return null;
  return (
    <Section title="Как читать эти числа">
      <ul className="an-notes">{r.notes.map((n) => <li key={n.text}>{noteFor(n, team)}</li>)}</ul>
      {r.updates.length > 0 && (
        <ul className="an-notes mr-notes" aria-label="Обновления поиска за неделю">
          {r.updates.map((u) => (
            <li key={u.id}>
              <a href={`${SITE_URL}${u.link}`} target="_blank" rel="noopener noreferrer">{u.title}</a>, {u.end_date && u.end_date !== u.event_date ? periodRange({ from: u.event_date, to: u.end_date }, fmtDate) : fmtDate(u.event_date)}
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

const STATUS: Record<string, string> = { ok: "собран", no_data: "нет данных", stale: "устарел", error: "сбой", action_required: "нужен доступ", not_connected: "не подключен" };

/** Только команде: свежесть источников и сколько статей в каком состоянии. */
function Team({ r }: { r: WeeklyReport }) {
  const team = useTeam();
  const { sources, failed_parts, review } = r.team;
  if (!team || (!sources.length && !review.length && !failed_parts.length)) return null;
  return (
    <Section title="Для команды">
      {review.length > 0 && <p className="small">Разбор статей: {review.map((x) => `${x.text}: ${x.count}`).join(", ")}.</p>}
      {sources.length > 0 && (
        <ul className="an-notes" aria-label="Свежесть источников">
          {sources.map((s) => (
            <li key={s.key} data-source-state={s.key}>
              <strong>{s.title}:</strong> {STATUS[s.status] ?? "нет данных"}
              {s.last_day ? `, числа по ${fmtDate(s.last_day)}` : ""}
              {s.days_missing + s.days_empty ? `, дней без чисел в неделе: ${s.days_missing + s.days_empty}` : ""}
            </li>
          ))}
        </ul>
      )}
      {failed_parts.length > 0 && <p className="small">Не собрались по нашей ошибке части: {failed_parts.join(", ")}.</p>}
    </Section>
  );
}
