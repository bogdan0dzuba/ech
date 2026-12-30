import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AiBots, ArticleAiItem, AiQuestionRow, AiResults, AiSystemRow, TrafficAi, TrafficAiRow } from "../api/types";
import { useMe, useSeat } from "../auth/session";
import { errorText } from "../errors";
import { isTeam } from "../roles";
import { Hint } from "../ui/Hint";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { articlesAiNote, articlesAiText, botsEmptyText, botsTotals, flagText, headlines, hitsText, missing, modelText, notNamed, noteText, otherQuestions, pct, regionText, safeHref, systemTitle, trafficReasonText } from "./aiVisibilityModel";
import { SourceCard } from "./SiteHealth";
import { ConnectLink } from "./ConnectLink";
import { HEALTH_STATUS, needsConnectLink, setupReason } from "./siteHealthModel";
import "../styles/ai.css";
import "./connections-screen.css";

/**
 * Раздел «Нейросети» (Issue #610, B14.14, решение 159). Слои видимости в ИИ отдельно, ни один не складывается с другим
 * (docs/AI-VISIBILITY.md): генеративный поиск Google из Search Console и контрольные вопросы к нейросетям.
 * Люди из нейросетей (#613, переходы по ссылке из ответа, Метрика) и роботы на статьях (#611, журнал нашего Caddy) своими
 * блоками, тоже отдельно: переход человека и визит робота не цитирование и не рекомендация.
 */
export default function AiVisibility() {
  const me = useMe();
  return (
    <>
      <PageHead title="Нейросети" />
      <div className="stack-lg ai-page">
        <People support={!!me.support} />
        <Probes support={!!me.support} />
        <GoogleGenai support={!!me.support} />
        {isTeam(me) && <Robots support={!!me.support} blogPlace={me.site?.blog_place ?? null} blogUrl={me.site?.blog_url ?? null} />}
      </div>
    </>
  );
}

function GoogleGenai({ support }: { support: boolean }) {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  const genai = res.status === "ready" ? res.data.sources.find((s) => s.key === "google_genai") : undefined;
  const quiet = genai && setupReason(genai) === "google_not_connected";
  const none = genai && genai.reason === "google_no_rows" && genai.items.length === 0; // Google ответил, показов у сайта нет
  if (res.status === "ready" && !genai) return null;
  return (
    <section className="card stack" aria-labelledby="ai-search">
      <h2 id="ai-search">Ответы ИИ в поиске</h2>
      {res.status === "loading" && <LoadingBlock rows={2} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <>
          {/* пустое место без чисел занимает строку, а не карточку */}
          {genai && !quiet && !none && <SourceCard s={genai} />}
          {none && <p className="small muted" data-source="google_genai">Показов в ответах ИИ Google пока не видно. Проверяем раз в сутки.</p>}
          {quiet && (
            <ul className="ai-lines">
              <li data-source="google_genai">
                <b>Google, генеративный поиск</b>
                <span className="small muted">Google не подключен, это по желанию</span>
                <Link className="btn sm" to="/connect?step=google">Подключить</Link>
              </li>
            </ul>
          )}
          {/* режиму поддержки сервер этих чисел не отдает (решение 110) */}
          {genai && !quiet && !support && <GoogleArticles />}
        </>
      )}
    </section>
  );
}

const FIRST_ARTICLES = 10;

/** Какие статьи Google показал в ответах ИИ (Issue #2036). Причину закрытого доступа уже назвала карточка выше. */
function GoogleArticles() {
  const api = useApi();
  const res = useAsync(() => api.getArticlesAi(), [api]);
  if (res.status === "loading") return <LoadingBlock rows={2} />;
  if (res.status === "error") return <ErrorState title="Не удалось загрузить статьи" hint={errorText(res.error)} onRetry={res.retry} />;
  const d = res.data;
  const text = articlesAiText(d);
  if (!text) return null;
  const rest = d.items.slice(FIRST_ARTICLES);
  return (
    <div className="stack" data-block="articles-ai" data-status={d.status}>
      <h3>Статьи в ответах ИИ Google</h3>
      <p>{text}</p>
      {articlesAiNote(d) && <p className="small muted">{articlesAiNote(d)}</p>}
      {d.items.length > 0 && <ArticleAiTable items={d.items.slice(0, FIRST_ARTICLES)} />}
      {rest.length > 0 && (
        <details>
          <summary>Остальные статьи: {rest.length}</summary>
          <ArticleAiTable items={rest} />
        </details>
      )}
    </div>
  );
}

function ArticleAiTable({ items }: { items: ArticleAiItem[] }) {
  return (
    <div className="table-wrap">
      <table className="t ai-probes">
        <thead>
          <tr>
            <th>Статья</th>
            <th className="r">Показы</th>
            <th className="r">Переходы</th>
          </tr>
        </thead>
        <tbody>
          {items.map((i) => {
            const href = safeHref(i.url);
            const name = i.title || i.url;
            return (
              <tr key={i.publication_id}>
                <td>{href ? <a href={href} target="_blank" rel="noopener noreferrer">{name}</a> : name}</td>
                <td className="r" data-label="Показы">{nf.format(i.impressions)}</td>
                <td className="r" data-label="Переходы">{nf.format(i.clicks)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Probes({ support }: { support: boolean }) {
  return (
    <section className="card stack" aria-labelledby="ai-probes">
      <div className="hint-h"><h2 id="ai-probes">Что отвечают нейросети</h2><Hint label="Как спрашиваем">Задаем нейросетям контрольные вопросы через их сервис для разработчиков. В приложении у человека ответ может быть другим.</Hint></div>
      {support ? <p className="small muted">В режиме поддержки не показываются.</p> : <ProbeResults />}
    </section>
  );
}

function ProbeResults() {
  const api = useApi();
  const res = useAsync(() => api.getAiResults(), [api]);
  if (res.status === "loading") return <LoadingBlock rows={3} />;
  if (res.status === "error") return <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />;
  const data: AiResults = res.data;
  if (data.panel_version === null) {
    return (
      <div className="stack" data-probe="preparing">
        <p className="small muted">Замер пока не запущен. После запуска здесь будет видно, называют ли вас нейросети в ответах о вашей нише.</p>
      </div>
    );
  }
  const general = data.questions.filter((q) => q.kind === "general");
  const branded = data.questions.filter((q) => q.kind === "branded");
  return (
    <>
      {data.systems.length === 0 ? (
        <div className="stack" data-probe="preparing">
          <p className="small muted">Вопросы готовы, первого замера еще не было.</p>
        </div>
      ) : (
        <>
          <Headline data={data} />
          <ProbeTable systems={data.systems} current={data.panel_version} next={data.next_planned} />
        </>
      )}
      <QuestionList title="Вопросы о вашей нише" questions={general} />
      <QuestionList title="Вопросы о компании" questions={branded} />
    </>
  );
}

/** Итог и действие над таблицей (Issue #906): называют ли вас, как было и что с этим делать. */
function Headline({ data }: { data: AiResults }) {
  const lines = headlines(data.systems, data.panel_version);
  const { missed, asked, systems, allNamed } = missing(data);
  if (lines.length === 0) return <p data-role="ai-headline">Пока неясно, называют ли вас нейросети: полного замера еще не было.</p>;
  return (
    <div className="stack" data-role="ai-headline">
      <ul className="ai-headline">
        {lines.map((l) => (
          <li key={l.key}>
            <b>{l.title}</b> называет вас в {l.named} из {l.total} ответов
            {l.was && `, было в ${l.was.named} из ${l.was.total}`}
            {l.olderDate && ` (замер ${fmtDate(l.olderDate)})`}
            {l.oldQuestions && ", по прежнему списку вопросов"}.
          </li>
        ))}
      </ul>
      {missed > 0 && (
        <p className="small" data-role="ai-next">
          Вопросы о нише, где вас {systems > 1 ? "назвали не все нейросети" : "не назвали"}: {missed} из {asked}. Проверьте, есть ли эти темы в <Link to="/strategy">плане статей</Link>.
        </p>
      )}
      {allNamed && <p className="small" data-role="ai-next">Вас называют во всех ответах о нише. Делать ничего не нужно.</p>}
    </div>
  );
}

/** Замеры одной таблицей: строка на систему, пояснение под ее названием, модель и прошлые замеры раскрываются. */
function ProbeTable({ systems, current, next }: { systems: AiSystemRow[]; current: number | null; next: string | null }) {
  return (
    <div className="stack">
      <div className="table-wrap">
        <table className="t ai-probes">
          <thead>
            <tr>
              <th>Нейросеть</th>
              <th className="r">Упоминают вас</th>
              <th className="r">Ссылаются на сайт</th>
              <th className="r">Ссылка в ответах о компании</th>
            </tr>
          </thead>
          <tbody>
            {systems.map((s) => {
              const [last] = s.history;
              const why = noteText(last);
              return (
                <tr key={`${s.system}-${s.kind}`} data-system={s.system}>
                  <td>
                    <b>{systemTitle(s)}</b>
                    <div className="small muted">
                      Замер {fmtDate(last.measured_on)}.
                      {current !== null && last.panel_version !== current && " Замер по прежнему списку вопросов."}
                      {why && ` ${why}`}
                    </div>
                  </td>
                  <td className="r" data-label="Упоминают вас">{pct(last.mention_share)}</td>
                  <td className="r" data-label="Ссылаются на сайт">{pct(last.link_share)}</td>
                  <td className="r" data-label="Ссылка в ответах о компании">{!last.branded.total ? "не спрашивали" : last.branded.answered > 0 ? `${last.branded.linked} из ${last.branded.answered}` : "нет данных"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {next && <p className="small muted">Следующий замер: около {fmtDate(next)}.</p>}
      {systems.map((s) => <ProbeDetails key={`${s.system}-${s.kind}`} s={s} />)}
    </div>
  );
}

function ProbeDetails({ s }: { s: AiSystemRow }) {
  const rest = s.history.slice(1);
  const region = regionText(s.region_applied);
  const about = [modelText(s.model, s.model_version), region && `регион ${region}`].filter(Boolean).join(", ");
  if (!about && rest.length === 0) return null;
  const other = otherQuestions(s.history);
  return (
    <details className="small" data-past={s.system}>
      <summary>Подробнее о замерах: {systemTitle(s)}</summary>
      {about && <p className="muted">{about.charAt(0).toUpperCase() + about.slice(1)}.</p>}
      {rest.length > 0 && <div className="table-wrap">
        <table className="t">
          <thead>
            <tr>
              <th>Дата</th>
              <th className="r">Упоминают</th>
              <th className="r">Ссылаются</th>
            </tr>
          </thead>
          <tbody>
            {/* каждый замер по другой версии вопросов, чем верхний, помечен: сравнивать с ним нельзя */}
            {rest.map((h, i) => (
              <tr key={`${h.planned_for}-${h.panel_version}-${i}`}>
                <td>
                  {fmtDate(h.measured_on)}
                  {other[i + 1] ? <span className="muted"> (другие вопросы)</span> : null}
                </td>
                <td className="r">{pct(h.mention_share)}</td>
                <td className="r">{pct(h.link_share)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
    </details>
  );
}

function QuestionList({ title, questions }: { title: string; questions: AiQuestionRow[] }) {
  const [all, setAll] = useState(false);
  if (questions.length === 0) return null;
  // сначала вопросы, где вас не назвали; нет таких (или ответов еще нет): сразу все
  const gaps = questions.filter(notNamed);
  const cut = !all && gaps.length > 0 && gaps.length < questions.length;
  return (
    <details className="v10-questions">
      <summary><h3>{title}</h3> <span className="muted small">{questions.length}</span></summary>
      <div className="stack">
        {cut && (
          <div className="row">
            <span className="small muted">Где вас не назвали: {gaps.length}</span>
            <button type="button" className="btn sm" onClick={() => setAll(true)}>Все {questions.length}</button>
          </div>
        )}
        {(cut ? gaps : questions).map((q) => (
          <Question key={q.key} q={q} />
        ))}
      </div>
    </details>
  );
}

function Question({ q }: { q: AiQuestionRow }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="help-q" data-question={q.key} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>
        <span>
          {q.text}{" "}
          {q.answers.map((a) => {
            const f = flagText(a);
            return (
              <Badge key={`${a.system}-${a.kind}`} tone={f.tone} plain={!f.tone}>
                {systemTitle(a)}: {f.label}
              </Badge>
            );
          })}
        </span>
      </summary>
      {open && (q.answers.length > 0 ? <Answers qkey={q.key} /> : <p className="small muted">Ответов еще нет.</p>)}
    </details>
  );
}

function Answers({ qkey }: { qkey: string }) {
  const api = useApi();
  const res = useAsync(() => api.getAiAnswers(qkey), [api, qkey]);
  if (res.status === "loading") return <LoadingBlock rows={2} />;
  if (res.status === "error") return <ErrorState title="Не удалось загрузить ответы" hint={errorText(res.error)} onRetry={res.retry} />;
  return (
    <div className="stack">
      {res.data.answers.map((a) => (
        <div key={`${a.system}-${a.kind}`} className="stack" data-answer={a.system}>
          <p className="small muted">
            {systemTitle(a)}, {fmtDate(a.measured_on)}
          </p>
          {a.text ? (
            <p style={{ whiteSpace: "pre-wrap" }}>{a.text}</p>
          ) : (
            <p className="small muted">{a.purged ? "Текст удален: срок хранения 400 дней." : "Ответа нет."}</p>
          )}
          {a.sources.length > 0 && (
            <ul className="small">
              {a.sources.map((src) => {
                const href = safeHref(src);
                return (
                  <li key={src}>
                    {href ? (
                      <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                        {src}
                      </a>
                    ) : (
                      src
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}

const nf = new Intl.NumberFormat("ru-RU");

function People({ support }: { support: boolean }) {
  return (
    <section className="card stack" aria-labelledby="ai-people">
      <div className="hint-h"><h2 id="ai-people">Люди из нейросетей</h2><Hint>Переходы по ссылке из ответа нейросети. Яндекс Метрика, без роботов. Считаются только переходы, у которых видно, с какого сайта пришел человек, а если сайт не виден, в ссылке есть метка нейросети. Сравнение двух периодов не доказывает, что изменение вызвала наша работа.</Hint></div>
      {support ? <p className="small muted">В режиме поддержки не показываются.</p> : <PeopleData />}
    </section>
  );
}

function PeopleData() {
  const api = useApi();
  const res = useAsync(() => api.getTrafficAi(), [api]);
  if (res.status === "loading") return <LoadingBlock rows={3} />;
  if (res.status === "error") return <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />;
  const d = res.data;
  const st = HEALTH_STATUS[d.status];
  const why = trafficReasonText(d);
  return (
    <div className="stack" data-block="people" data-status={d.status}>
      {d.status !== "ok" && <Badge tone={st.tone}>{st.label}</Badge>}
      {why && <p className="small">{why}</p>}
      {!d.total && !why && <p className="small muted">Нет данных: чисел за период пока нет.</p>}
      {d.total && <PeopleNumbers d={d} total={d.total} />}
      {needsConnectLink({ status: d.status, reason: d.reason }) && (
        <div>
          <ConnectLink className="btn sm" />
        </div>
      )}
    </div>
  );
}

function PeopleNumbers({ d, total }: { d: TrafficAi; total: TrafficAiRow }) {
  const seat = useSeat();
  const leadsOk = d.leads === "ok" && total.leads !== null;
  return (
    <>
      <p className="small muted">
        {d.period ? `Период: ${fmtDate(d.period.from)} - ${fmtDate(d.period.to)} (${d.days} дн.). ` : ""}
        {d.fetched_at ? `Данные получены ${fmtDate(d.fetched_at)}.` : ""}
      </p>
      {d.data_from && <p className="small muted">Визиты в счетчике есть с {fmtDate(d.data_from)}: за более ранние дни периода данных нет.</p>}
      {total.visits === 0 && d.status === "ok" && !d.reason ? (
        <>
          <p className="small">За период переходов из нейросетей по ссылке не было. Это не значит, что нейросети о вас не знают: ответ может называть вас без ссылки.</p>
          {total.previous && total.previous.visits > 0 && d.previous_period && (
            <p className="small">
              В прежний период ({fmtDate(d.previous_period.from)} - {fmtDate(d.previous_period.to)}) переходов было {nf.format(total.previous.visits)}.
            </p>
          )}
        </>
      ) : (
        <dl className="health-items v10-ai-totals">
          <div className="health-item">
            <dt className="small muted">Переходов из нейросетей</dt>
            <dd>{nf.format(total.visits)}</dd>
            {total.previous && d.previous_period && (
              <dd className="small muted ai-was">было {nf.format(total.previous.visits)} за {fmtDate(d.previous_period.from)} - {fmtDate(d.previous_period.to)}</dd>
            )}
          </div>
          <div className="health-item">
            <dt className="small muted">Заявок после таких переходов</dt>
            <dd>{leadsOk ? nf.format(total.leads as number) : "нет данных"}</dd>
          </div>
        </dl>
      )}
      {!leadsOk && d.leads_text && (
        <p className="small muted">
          {d.leads_text}.
          {d.leads === "not_chosen" && !seat && (
            <>
              {" "}Отметить, какие цели Метрики считать заявками, можно в <Link to="/settings#lead-goals">«Настройках»</Link>, строка «Заявки с сайта».
            </>
          )}
        </p>
      )}
      {d.systems.length > 0 && (total.visits > 0 || (total.previous?.visits ?? 0) > 0) && (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Нейросеть</th>
                <th className="r">Переходов</th>
                {leadsOk && <th className="r">Заявок</th>}
                {d.previous_period && <th className="r">Было</th>}
              </tr>
            </thead>
            <tbody>
              {d.systems.map((r) => (
                <tr key={r.key} data-system={r.key}>
                  <td>{r.label}
                    {total.visits > 0 && <div aria-hidden="true" className="v10-ai-share">
                      <span style={{ width: `${Math.min(100, 100 * r.visits / total.visits)}%` }} />
                    </div>}
                  </td>
                  <td className="r">{nf.format(r.visits)}</td>
                  {leadsOk && <td className="r">{r.leads === null ? "нет данных" : nf.format(r.leads)}</td>}
                  {d.previous_period && <td className="r">{r.previous ? nf.format(r.previous.visits) : "нет данных"}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d.notes.length > 0 && (
        <details className="small">
          <summary>Как считаем</summary>
          <ul>
            {d.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function Robots({ support, blogPlace, blogUrl }: { support: boolean; blogPlace: string | null; blogUrl: string | null }) {
  return (
    <section className="card stack" aria-labelledby="ai-robots">
      <div className="hint-h"><h2 id="ai-robots">Роботы на ваших статьях</h2><Hint>Заходы роботов на статьи блога на нашем поддомене. Считаем по журналу сервера, поэтому только там.</Hint></div>
      {support ? <p className="small muted">В режиме поддержки не показываются.</p> : <RobotsData blogPlace={blogPlace} blogUrl={blogUrl} />}
    </section>
  );
}

function RobotsData({ blogPlace, blogUrl }: { blogPlace: string | null; blogUrl: string | null }) {
  const api = useApi();
  const res = useAsync(() => api.getAiBots(), [api]);
  if (res.status === "loading") return <LoadingBlock rows={3} />;
  if (res.status === "error") return <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />;
  const b = res.data;
  return (
    <div className="stack" data-block="robots" data-state={b.state}>
      {b.state === "ok" ? <RobotsNumbers b={b} /> : <p className="small">{botsEmptyText(b.state, blogPlace, blogUrl)}</p>}
    </div>
  );
}

function RobotsNumbers({ b }: { b: AiBots }) {
  const { ai, search } = botsTotals(b);
  const shown = b.families.filter((f) => f.hits > 0);
  return (
    <>
      <p className="small muted">
        {b.host ? `Блог ${b.host}. ` : ""}
        {b.since && b.until ? `Период: ${fmtDate(b.since)} - ${fmtDate(b.until)} (${b.days} дн.). ` : ""}
        {b.fresh === false ? `Подсчет давно не обновлялся${b.flushed_at ? ` (последняя запись ${fmtDate(b.flushed_at)})` : ""}.` : ""}
      </p>
      {b.fresh === false && ai + search === 0 ? (
        <p className="small">Нет данных: пока подсчет стоял, заходы не записывались, поэтому нулю верить нельзя.</p>
      ) : ai + search === 0 ? (
        <p className="small">За период заходов роботов пока нет.</p>
      ) : (
        <>
          {ai === 0 && b.fresh !== false && <p className="small">За период заходов роботов нейросетей пока нет.</p>}
          {b.fresh === false && <p className="small">Заходы после последней записи не учтены: числа ниже могут быть неполными.</p>}
          <p className="small" data-role="robots-total">{[["Роботы нейросетей", ai] as const, ["Поисковые системы", search] as const].filter(([, n]) => n > 0).map(([name, n], i) => <span key={name}>{i > 0 && ", "}{i > 0 ? name.toLowerCase() : name}: <b>{hitsText(n)}</b></span>)}. Числа показывают минимум. Визит робота не цитирование и не рекомендация.</p>
        </>
      )}
      {b.fake_hits > 0 && <p className="small">Еще {hitsText(b.fake_hits)} выдавали себя за робота, но пришли с чужих адресов. В числа выше они не входят.</p>}
      {ai + search > 0 && (
        <details className="small">
          <summary>Кто заходил и что читал</summary>
          <div className="stack">
            <div className="table-wrap">
              <table className="t">
                <thead>
                  <tr>
                    <th>Кто заходил</th>
                    <th className="r">Заходов</th>
                    <th className="r">Из них проверено</th>
                  </tr>
                </thead>
                <tbody>
                  {b.classes
                    .filter((c) => c.hits > 0)
                    .map((c) => (
                      <tr key={c.class} data-class={c.class}>
                        <td>{c.label}</td>
                        <td className="r">{nf.format(c.hits)}</td>
                        <td className="r">{nf.format(c.confirmed)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <p className="muted">Пока подсчет не работал, заходы не записывались, поэтому числа показывают минимум. Проверено значит, что адрес принадлежит владельцу робота: по опубликованному им списку адресов или по записи DNS. У части роботов списка нет, список мог устареть или DNS не ответил.</p>
            {shown.length > 0 && (
              <div>
                <b>По роботам</b>
                <ul>
                  {shown.map((f) => (
                    <li key={f.family}>
                      {f.family}
                      {f.publisher ? ` (${f.publisher})` : ""}: {hitsText(f.hits)}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {b.top_paths.length > 0 && (
              <div>
                <b>Какие страницы читали роботы нейросетей</b>
                <ul>
                  {b.top_paths.map((p) => (
                    <li key={p.path}>
                      {p.path}: {hitsText(p.hits)}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </details>
      )}
    </>
  );
}
