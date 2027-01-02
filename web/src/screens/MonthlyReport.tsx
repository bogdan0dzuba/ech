import "../styles/analytics.css";
import { Link, useParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type MonthlyReport, type MonthTrafficLine } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { SITE_URL } from "../brand";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { googleVisible } from "../google";
import { GOOGLE_HIDDEN } from "../roles";
import { Section } from "../ui/Hint";
import { DeltaChip, KpiRow, KpiTile } from "../ui/KpiTile";
import { EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, plural, useAsync } from "../ui/kit";
import { fmtValue, periodRange } from "./analyticsModel";
import { aiLine, articlesView, capital, isMonthKey, lineDelta, materialRows, monthBlock, monthLabel, monthReason, monthScale, nextText, topNumbers } from "./monthlyReportModel";
import { SearchSplitLines } from "./SearchSplitLines";
import { withContact } from "../ui/contact";

const LIST = "/analytics?tab=months";
const LATE = "собран позже срока";

/** «Аналитика» → «Отчеты по месяцам»: собранные отчеты и когда будет следующий (docs/MONTHLY-REPORT.md). */
export function MonthlyReportList() {
  const api = useApi();
  const q = useAsync(() => api.listMonthlyReports(), [api]);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем отчеты по месяцам" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить отчеты по месяцам" hint={errorText(q.error)} onRetry={q.retry} />;
  const { months, next } = q.data;
  if (!months.length) return <EmptyState title="Отчетов по месяцам пока нет">{next ? nextText(next) : "Первый отчет появится после первого полного месяца."}</EmptyState>;
  return (
    <Section title="Отчеты по месяцам" className="mr-list">
      <p className="small muted">Что вышло за месяц, что сделали статьи, сколько было визитов и заявок, откуда пришли люди и что отвечают нейросети.</p>
      <ul className="mr-months">
        {months.map((m) => (
          <li key={m.month}>
            <Link to={`/analytics/months/${m.month}`}>{capital(monthLabel(m.month))}</Link>
            <span className="small muted">готов {fmtDate(m.built_at)}{m.late ? `, ${LATE}` : ""}</span>
          </li>
        ))}
      </ul>
      {next && <p className="small" data-role="next-report">{withContact(nextText(next))}</p>}
    </Section>
  );
}

export default function MonthlyReportPage() {
  const { month = "" } = useParams();
  const api = useApi();
  const known = isMonthKey(month);
  const q = useAsync<MonthlyReport | null>(() => (known ? api.getMonthlyReport(month) : Promise.resolve(null)), [api, month, known]);
  const title = known ? `Отчет за ${monthLabel(month)}` : "Отчет за месяц";
  const back = <Link className="btn sm" to={LIST}>Все отчеты</Link>;
  const missing = q.status === "error" && q.error instanceof ApiRequestError && q.error.status === 404;
  if (q.status === "loading") return (<><PageHead title={title}>{back}</PageHead><LoadingBlock rows={6} label="Загружаем отчет" /></>);
  if (missing || (q.status === "ready" && !q.data)) {
    return (<><PageHead title={title}>{back}</PageHead><EmptyState title="Такого отчета нет">Он еще не собран, или ссылка неверна. Когда будет следующий отчет, написано в списке.</EmptyState></>);
  }
  if (q.status === "error") return (<><PageHead title={title}>{back}</PageHead><ErrorState title="Не удалось загрузить отчет" hint={errorText(q.error)} onRetry={q.retry} /></>);
  const r = q.data!;
  const host = r.site ? decodeHost(r.site.replace(/^https?:\/\//, "").replace(/\/.*$/, "")) : null;
  return (
    <>
      <PageHead title={title} sub={[host, r.period && periodRange(r.period, fmtDate), `собран ${fmtDate(r.built_at)}${r.late ? ", позже срока" : ""}`].filter(Boolean).join(" · ")}>{back}</PageHead>
      <div className="stack-lg">
        {r.outlook && <p className="small" data-role="outlook">На конец месяца. {r.outlook}</p>}
        <Materials r={r} />
        <Articles r={r} />
        <Numbers r={r} />
        <SearchSplitLines split={r.search_split} />
        <Traffic r={r} />
        <AiAnswers r={r} />
        <Notes r={r} />
      </div>
    </>
  );
}

const SHOWN_TOPICS = 5;
/** Что изучили перед выбором тем, статьи из поиска и записи каналов: площадки не называем, в отметках их нет (docs/TOPIC-RESEARCH.md). */
function researchText({ materials, topics }: { materials: number; topics: string[] }): string {
  const rest = topics.length - SHOWN_TOPICS;
  return `Перед выбором тем изучили ${plural(materials, "свежий материал", "свежих материала", "свежих материалов")} других авторов по вашей теме. ` +
    `В список тем добавили: ${topics.slice(0, SHOWN_TOPICS).map((t) => `«${t}»`).join(", ")}${rest > 0 ? ` и еще ${rest}` : ""}.`;
}

function Materials({ r }: { r: MonthlyReport }) {
  const rows = materialRows(r.materials.items);
  const { package: pkg, site_total: total, date_unknown: unknown } = r.materials;
  return (
    <Section title="Что вышло" aside={rows.length ? <span className="small muted">{plural(rows.length, "материал", "материала", "материалов")}</span> : undefined}>
      {rows.length ? (
        <ul className="mr-items">
          {rows.map((m, i) => (
            <li key={`${m.title}${i}`}>
              <span className="mr-title">{m.title}</span>
              <span className="mr-places small">
                {m.places.map((p) => (
                  <span key={p.channel} data-channel={p.channel}>
                    {p.url ? <a href={p.url} target="_blank" rel="noopener noreferrer" aria-label={`${p.label}: ${m.title}`}>{p.label}</a> : p.label}
                    <span className="muted"> {fmtDate(p.day)}</span>
                  </span>
                ))}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p>В этом месяце материалы не выходили.</p>
      )}
      <p className="small muted" data-role="materials-total">
        На конец месяца на сайте {plural(total, "статья", "статьи", "статей")} от Echo AI.
        {pkg ? ` По пакету с ${fmtDate(pkg.started_on)} вышло ${pkg.published} из ${pkg.articles}, срок до ${fmtDate(pkg.ends_on)}.` : ""}
        {unknown ? ` Еще у ${plural(unknown, "материала", "материалов", "материалов")} дата выхода неизвестна, в список месяца они не попали.` : ""}
      </p>
      {r.materials.research && <p className="small muted" data-role="research" style={{ overflowWrap: "anywhere" }}>{researchText(r.materials.research)}</p>}
    </Section>
  );
}

/** Числа по страницам наших статей (Issue #2081). У отчетов, собранных раньше, этой части нет. */
function Articles({ r }: { r: MonthlyReport }) {
  if (!r.articles) return null;
  const { tiles, notes, from } = articlesView(r.articles, r.period);
  const { top, metrika } = r.articles;
  return (
    <Section title="Что сделали наши статьи" aside={tiles.length ? <span className="small muted">{from ? `с ${fmtDate(from)}, когда вышла первая статья` : "все статьи Echo AI на сайте"}</span> : undefined}>
      {tiles.length > 0 && (
        <KpiRow label="Что сделали наши статьи">
          {tiles.map((t) => <KpiTile key={t.metric} label={t.label} value={t.value} foot={t.foot} warn={t.warn} data={{ source: "articles", metric: t.metric }} />)}
        </KpiRow>
      )}
      {top.length > 0 && (
        <div className="mr-top">
          <h3>Лучшие статьи месяца</h3>
          <ol className="mr-items">
            {top.map((a) => (
              <li key={a.url}>
                <a className="mr-title" href={a.url} target="_blank" rel="noopener noreferrer">{a.title || a.url}</a>
                <span className="small muted">{topNumbers(a, metrika.unnamed)}</span>
              </li>
            ))}
          </ol>
        </div>
      )}
      {notes.length > 0 && <ul className={tiles.length ? "an-notes mr-notes" : "an-notes"}>{notes.map((n) => <li key={n}>{n}</li>)}</ul>}
    </Section>
  );
}

/** Замеры ответов нейросетей за месяц: без вопросов и чужих названий, как в разделе «Нейросети». */
function AiAnswers({ r }: { r: MonthlyReport }) {
  if (!r.ai_answers) return null;
  return (
    <Section title="Что отвечают нейросети">
      {r.ai_answers.length ? (
        <>
          <p className="small muted">Задаем нейросетям вопросы о ваших услугах, не называя компанию, и смотрим, советуют ли они вас.</p>
          <ul className="mr-items mr-ai">
            {r.ai_answers.map((s) => {
              const { title, text } = aiLine(s);
              return (
                <li key={`${s.system}-${s.kind}`} data-system={s.system}>
                  <span className="mr-title"><strong>{title}</strong> <span className="small muted">замер {fmtDate(s.measured_on)}</span></span>
                  <span>{text}</span>
                </li>
              );
            })}
          </ul>
        </>
      ) : r.ai_enabled === false ? (
        <p>Когда собирали этот отчет, замер ответов нейросетей не был включен. После включения в новых отчетах будет видно, называют ли нейросети вашу компанию.</p>
      ) : (
        <p>В этом месяце мы не замеряли ответы нейросетей, поэтому сказать, называют ли они компанию, нельзя.</p>
      )}
    </Section>
  );
}

function Numbers({ r }: { r: MonthlyReport }) {
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const scale = monthScale(r.period, r.previous);
  const yandex = monthBlock(r.yandex, "yandex", scale);
  const google = monthBlock(r.google, "google", scale);
  // сервер Google не предлагает и чисел за месяц нет: блока нет, «подключите» не пишем
  const offered = !me || googleVisible(me) || google.tiles.length > 0;
  return (
    <>
      <Block title="Визиты, заявки и поиск Яндекса" b={yandex} previous={r.previous} />
      {r.google_hidden ? (
        <Section title="Поиск Google"><p className="small">{GOOGLE_HIDDEN}</p></Section>
      ) : offered ? (
        <Block title="Поиск Google" b={google} previous={r.previous} />
      ) : null}
    </>
  );
}

function Block({ title, b, previous }: { title: string; b: ReturnType<typeof monthBlock>; previous: MonthlyReport["previous"] }) {
  if (!b.tiles.length && !b.notes.length) return null;
  const compare = !b.tiles.length ? null : b.tiles.some((t) => t.delta) ? previous && `сравнение с ${periodRange(previous, fmtDate)}` : "сравнить с прошлым месяцем пока нельзя";
  return (
    <Section title={title} aside={compare ? <span className="small muted">{compare}</span> : undefined}>
      {b.tiles.length > 0 && (
        <KpiRow label={title}>
          {b.tiles.map((t) => <KpiTile key={t.id} label={t.label} value={t.value} delta={t.delta} foot={t.origin} data={{ source: t.source, metric: t.metric }} />)}
        </KpiRow>
      )}
      {b.notes.length > 0 && (
        <ul className="an-notes mr-notes">
          {b.notes.map((n) => <li key={n.source}><strong>{n.source}:</strong> {n.text}</li>)}
        </ul>
      )}
    </Section>
  );
}

function Cell({ l, k, scale }: { l: MonthTrafficLine; k: "visits" | "leads"; scale: number }) {
  const d = l[k] === null ? null : lineDelta(l, k, scale);
  return <td className="r" data-col={k} data-label={k === "visits" ? "визиты" : "заявки"}><span className="mr-num">{fmtValue(l[k])}</span>{d ? <> <DeltaChip d={d} /></> : null}</td>;
}

function Traffic({ r }: { r: MonthlyReport }) {
  const t = r.traffic;
  if (t.status !== "ok" || !t.total) {
    return <Section title="Откуда пришли люди"><p className="small">{monthReason(t.reason) ?? "Данных за месяц нет. Это не ноль."}</p></Section>;
  }
  const leads = t.leads === "ok";
  const scale = monthScale(r.period, r.previous);
  const row = (l: MonthTrafficLine, cls?: string) => (
    <tr key={l.key} data-row={l.key} className={cls}><td>{l.label}</td><Cell l={l} k="visits" scale={scale} />{leads && <Cell l={l} k="leads" scale={scale} />}</tr>
  );
  const compare = monthReason(t.previous_reason);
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
        {compare && <p className="small">{compare}</p>}
      </div>
    </Section>
  );
}

function Notes({ r }: { r: MonthlyReport }) {
  if (!r.notes.length && !r.updates.length) return null;
  return (
    <Section title="Как читать эти числа">
      <ul className="an-notes">{r.notes.map((n) => <li key={n}>{n}</li>)}</ul>
      {r.updates.length > 0 && (
        <ul className="an-notes mr-notes" aria-label="Обновления поиска за месяц">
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
