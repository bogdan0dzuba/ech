import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AiBots, AiQuestionRow, AiResults, AiSystemRow, TrafficAi, TrafficAiRow } from "../api/types";
import { useMe } from "../auth/session";
import { errorText } from "../errors";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { botsEmptyText, botsTotals, flagText, hitsText, modelText, noteText, otherQuestions, pct, regionText, safeHref, systemTitle, trafficReasonText } from "./aiVisibility";
import { SourceCard } from "./SiteHealth";
import { HEALTH_STATUS, needsConnectLink } from "./siteHealth";
import "../styles/ai.css";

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
      <PageHead title="Нейросети" sub="Каждый замер отдельно, со своей датой. Чего еще нет, подписано «Готовим»: это не ноль и не результат." />
      <div className="stack-lg ai-page">
        <GoogleGenai />
        <Probes support={!!me.support} />
        <People support={!!me.support} />
        <Robots support={!!me.support} blogPlace={me.site?.blog_place ?? null} blogUrl={me.site?.blog_url ?? null} />
      </div>
    </>
  );
}

function GoogleGenai() {
  const api = useApi();
  const res = useAsync(() => api.getSiteHealth(), [api]);
  const genai = res.status === "ready" ? res.data.sources.find((s) => s.key === "google_genai") : undefined;
  return (
    <section className="stack" aria-labelledby="ai-search">
      <h2 id="ai-search">Ответы ИИ в поиске</h2>
      {res.status === "loading" && <LoadingBlock rows={2} />}
      {res.status === "error" && <ErrorState title="Не удалось загрузить" hint={errorText(res.error)} onRetry={res.retry} />}
      {res.status === "ready" && (
        <div className="health-grid">
          {genai && <SourceCard s={genai} />}
          <article className="card stack" data-source="yandex_alice" style={{ alignContent: "start" }}>
            <h3>
              Алиса AI в поиске Яндекса <Badge plain>Готовим</Badge>
            </h3>
            <p className="small muted">Нет данных: доступа к этим данным у нас пока нет, поэтому числа не показываем.</p>
            <p className="small muted">Дальше: подключим, когда доступ появится. От вас ничего не нужно.</p>
          </article>
        </div>
      )}
    </section>
  );
}

function Probes({ support }: { support: boolean }) {
  return (
    <section className="stack" aria-labelledby="ai-probes">
      <h2 id="ai-probes">Контрольные вопросы</h2>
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
        <p className="small muted">Дальше: утвердим список вопросов, затем сделаем первый замер. От вас ничего не нужно.</p>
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
          <p className="small muted">Дальше: результаты появятся здесь после первого замера, дату мы не обещаем. От вас ничего не нужно.</p>
        </div>
      ) : (
        <>
          <p className="small muted">Вопросы задаем нейросетям через их сервис для разработчиков. В приложении у человека ответ может быть другим.</p>
          <div className="health-grid">
            {data.systems.map((s) => (
              <SystemCard key={`${s.system}-${s.kind}`} s={s} current={data.panel_version} />
            ))}
          </div>
          {data.next_planned && <p className="small muted">Следующий замер: около {fmtDate(data.next_planned)}.</p>}
        </>
      )}
      <QuestionList title="Вопросы о вашей нише" questions={general} />
      <QuestionList title="Вопросы о компании" questions={branded} />
    </>
  );
}

function SystemCard({ s, current }: { s: AiSystemRow; current: number | null }) {
  const [last, ...rest] = s.history;
  const why = noteText(last);
  const other = otherQuestions(s.history);
  const model = modelText(s.model, s.model_version);
  const region = regionText(s.region_applied);
  const id = `ai-sys-${s.system}-${s.kind}`;
  return (
    <article className="card stack" aria-labelledby={id} data-system={s.system}>
      <h3 id={id}>{systemTitle(s)}</h3>
      <p className="small muted">
        Замер {fmtDate(last.measured_on)}
        {model ? `, ${model}` : ""}
        {region ? `, регион ${region}` : ""}.
      </p>
      {current !== null && last.panel_version !== current && <p className="small">Замер по прежнему списку вопросов.</p>}
      <dl className="health-items">
        <div className="health-item">
          <dt className="small muted">Упоминают вас</dt>
          <dd>{pct(last.mention_share)}</dd>
        </div>
        <div className="health-item">
          <dt className="small muted">Ссылаются на сайт</dt>
          <dd>{pct(last.link_share)}</dd>
        </div>
        {last.branded.total > 0 && (
          <div className="health-item">
            <dt className="small muted">Ссылка на сайт в ответах о компании</dt>
            <dd>{last.branded.answered > 0 ? `${last.branded.linked} из ${last.branded.answered}` : "нет данных"}</dd>
          </div>
        )}
      </dl>
      {why && <p className="small">{why}</p>}
      {rest.length > 0 && (
        <details className="small">
          <summary>Прошлые замеры</summary>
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
      )}
    </article>
  );
}

function QuestionList({ title, questions }: { title: string; questions: AiQuestionRow[] }) {
  if (questions.length === 0) return null;
  return (
    <div className="card stack">
      <h3>{title}</h3>
      {questions.map((q) => (
        <Question key={q.key} q={q} />
      ))}
    </div>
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
      <h2 id="ai-people">Люди из нейросетей</h2>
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
      <p className="small muted">
        Сколько людей пришло на сайт по ссылке из ответа нейросети, по данным Яндекс Метрики, без роботов. Считаем только переходы, у которых видно, с какого сайта пришел человек.
      </p>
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
        <dl className="health-items">
          <div className="health-item">
            <dt className="small muted">Переходов из нейросетей</dt>
            <dd>{nf.format(total.visits)}</dd>
          </div>
          {total.previous && d.previous_period && (
            <div className="health-item">
              <dt className="small muted">Прежний период ({fmtDate(d.previous_period.from)} - {fmtDate(d.previous_period.to)})</dt>
              <dd>{nf.format(total.previous.visits)}</dd>
            </div>
          )}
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
              {" "}Отметить, какие цели Метрики считать заявками, можно в <Link to="/settings">«Настройках»</Link>, блок «Заявки на сайте».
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
                {d.previous_period && <th className="r">Прежний период</th>}
              </tr>
            </thead>
            <tbody>
              {d.systems.map((r) => (
                <tr key={r.key} data-system={r.key}>
                  <td>{r.label}</td>
                  <td className="r">{nf.format(r.visits)}</td>
                  {leadsOk && <td className="r">{r.leads === null ? "нет данных" : nf.format(r.leads)}</td>}
                  {d.previous_period && <td className="r">{r.previous ? nf.format(r.previous.visits) : "нет данных"}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {total.previous && d.previous_period && <p className="small muted">Сравнение двух периодов не доказывает, что изменение вызвала наша работа.</p>}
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
      <h2 id="ai-robots">Роботы на ваших статьях</h2>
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
      <p className="small muted">
        Заходили ли роботы нейросетей читать статьи вашего блога. Визит робота не цитирование и не рекомендация: робот прочитал страницу, но это не значит, что нейросеть покажет или посоветует вас. Считаем только блог на нашем поддомене.
      </p>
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
          <p className="small muted">
            Проверено значит, что адрес принадлежит владельцу робота: по опубликованному им списку адресов или по записи DNS. Остальные заходы проверить не удалось: у части роботов списка нет, список мог устареть или DNS не ответил. Числа показывают минимум: пока подсчет не работал, заходы не записывались.
          </p>
        </>
      )}
      {b.fake_hits > 0 && <p className="small">Еще {hitsText(b.fake_hits)} выдавали себя за робота, но пришли с чужих адресов. В числа выше они не входят.</p>}
      {shown.length > 0 && (
        <details className="small">
          <summary>По роботам</summary>
          <ul>
            {shown.map((f) => (
              <li key={f.family}>
                {f.family}
                {f.publisher ? ` (${f.publisher})` : ""}: {hitsText(f.hits)}
              </li>
            ))}
          </ul>
        </details>
      )}
      {b.top_paths.length > 0 && (
        <details className="small">
          <summary>Какие страницы читали роботы нейросетей</summary>
          <ul>
            {b.top_paths.map((p) => (
              <li key={p.path}>
                {p.path}: {hitsText(p.hits)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}
