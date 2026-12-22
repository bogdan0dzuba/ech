import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AiBots, AiQuestionRow, AiResults, AiSystemRow, TrafficAi, TrafficAiRow } from "../api/types";
import { useMe } from "../auth/session";
import { errorText } from "../errors";
import { isTeam } from "../roles";
import { Hint } from "../ui/Hint";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { botsEmptyText, botsTotals, flagText, hitsText, modelText, noteText, otherQuestions, pct, regionText, safeHref, systemTitle, trafficReasonText } from "./aiVisibilityModel";
import { SourceCard } from "./SiteHealth";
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
        <GoogleGenai />
        {isTeam(me) && <Robots support={!!me.support} blogPlace={me.site?.blog_place ?? null} blogUrl={me.site?.blog_url ?? null} />}
      </div>
    </>
  );
}

function GoogleGenai() {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  const genai = res.status === "ready" ? res.data.sources.find((s) => s.key === "google_genai") : undefined;
  const quiet = genai && setupReason(genai) === "google_not_connected";
  return (
    <section className="stack" aria-labelledby="ai-search">
      <h2 id="ai-search">Ответы ИИ в поиске</h2>
      {res.status === "loading" && <LoadingBlock rows={2} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <>
          {genai && !quiet && <SourceCard s={genai} />}
          {/* пустое место без чисел занимает строку, а не карточку */}
          <ul className="card ai-lines">
            {genai && quiet && (
              <li data-source="google_genai">
                <b>Google, генеративный поиск</b>
                <span className="small muted">Google не подключен, это по желанию</span>
                <Link className="btn sm" to="/connect?step=google">Подключить</Link>
              </li>
            )}
            <li data-source="yandex_alice">
              <b>Алиса AI в поиске Яндекса</b>
              <span className="small muted">Готовим: подключим, когда появится доступ</span>
            </li>
          </ul>
        </>
      )}
    </section>
  );
}

function Probes({ support }: { support: boolean }) {
  return (
    <section className="stack" aria-labelledby="ai-probes">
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
        <p className="small">
          <Badge plain>Готовим</Badge> Вопросы еще не составлены. Их готовит команда Echo AI.
        </p>
        <p className="small muted">После утверждения вопросов проведем первый замер.</p>
      </div>
    );
  }
  const general = data.questions.filter((q) => q.kind === "general");
  const branded = data.questions.filter((q) => q.kind === "branded");
  return (
    <>
      {data.systems.length === 0 ? (
        <div className="stack" data-probe="preparing">
          <p className="small">
            <Badge plain>Готовим</Badge> Замеров еще не было: вопросы утверждены, замеры пока не запущены.
          </p>
          <p className="small muted">Результаты появятся после первого замера.</p>
        </div>
      ) : (
        <>
          <ProbeTable systems={data.systems} current={data.panel_version} next={data.next_planned} />
        </>
      )}
      <QuestionList title="Вопросы о вашей нише" questions={general} />
      <QuestionList title="Вопросы о компании" questions={branded} />
    </>
  );
}

/** Замеры одной таблицей: строка на систему, пояснение под ее названием, прошлые замеры раскрываются. */
function ProbeTable({ systems, current, next }: { systems: AiSystemRow[]; current: number | null; next: string | null }) {
  const past = systems.filter((s) => s.history.length > 1);
  return (
    <div className="card stack">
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
              const model = modelText(s.model, s.model_version);
              const region = regionText(s.region_applied);
              return (
                <tr key={`${s.system}-${s.kind}`} data-system={s.system}>
                  <td>
                    <b>{systemTitle(s)}</b>
                    <div className="small muted">
                      Замер {fmtDate(last.measured_on)}
                      {model ? `, ${model}` : ""}
                      {region ? `, регион ${region}` : ""}.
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
      {past.map((s) => <PastProbes key={`${s.system}-${s.kind}`} s={s} />)}
    </div>
  );
}

function PastProbes({ s }: { s: AiSystemRow }) {
  const rest = s.history.slice(1);
  const other = otherQuestions(s.history);
  return (
    <details className="small" data-past={s.system}>
      <summary>Прошлые замеры: {systemTitle(s)}</summary>
      <div className="table-wrap">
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
      </div>
    </details>
  );
}

function QuestionList({ title, questions }: { title: string; questions: AiQuestionRow[] }) {
  if (questions.length === 0) return null;
  return (
    <details className="card v10-questions">
      <summary><h3>{title}</h3> <span className="muted small">{questions.length}</span></summary>
      <div className="stack">
        {questions.map((q) => (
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
    <section className="stack" aria-labelledby="ai-people">
      <div className="hint-h"><h2 id="ai-people">Люди из нейросетей</h2><Hint>Переходы по ссылке из ответа нейросети. Яндекс Метрика, без роботов. Считаются только переходы, у которых видно, с какого сайта пришел человек. Сравнение двух периодов не доказывает, что изменение вызвала наша работа.</Hint></div>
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
    <div className="card stack" data-block="people" data-status={d.status}>
      {d.status !== "ok" && <Badge tone={st.tone}>{st.label}</Badge>}
      {why && <p className="small">{why}</p>}
      {!d.total && !why && <p className="small muted">Нет данных: чисел за период пока нет.</p>}
      {d.total && <PeopleNumbers d={d} total={d.total} />}
      {needsConnectLink({ status: d.status, reason: d.reason }) && (
        <div>
          <Link className="btn sm" to="/connect">
            Открыть «Подключения»
          </Link>
        </div>
      )}
    </div>
  );
}

function PeopleNumbers({ d, total }: { d: TrafficAi; total: TrafficAiRow }) {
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
          {d.leads === "not_chosen" && (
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
    <section className="stack" aria-labelledby="ai-robots">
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
    <div className="card stack" data-block="robots" data-state={b.state}>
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
