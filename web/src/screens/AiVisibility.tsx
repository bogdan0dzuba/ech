import { useState } from "react";
import { useApi } from "../api/context";
import type { AiQuestionRow, AiResults, AiSystemRow } from "../api/types";
import { useMe } from "../auth/session";
import { errorText } from "../errors";
import { Badge, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { flagText, noteText, pct, safeHref, shortName, systemTitle } from "./aiVisibility";
import { SourceCard } from "./SiteHealth";

/**
 * Раздел «Нейросети» (Issue #610, B14.14, решение 159). Слои видимости в ИИ отдельно, ни один не складывается с другим
 * (docs/AI-VISIBILITY.md): генеративный поиск Google из Search Console и контрольные вопросы к нейросетям.
 * Люди из нейросетей (#613) и роботы на статьях (#611) добавятся своими блоками после их сборщиков.
 */
export default function AiVisibility() {
  const me = useMe();
  return (
    <>
      <PageHead title="Нейросети" sub="Каждый замер отдельно, со своей датой." />
      <div className="stack-lg">
        <GoogleGenai />
        <Probes support={!!me.support} />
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
            <h3>Алиса AI в поиске Яндекса</h3>
            <p className="small muted">Нет данных.</p>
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
  if (data.panel_version === null) return <p className="small muted">Вопросы еще не составлены.</p>;
  const general = data.questions.filter((q) => q.kind === "general");
  const branded = data.questions.filter((q) => q.kind === "branded");
  return (
    <>
      {data.systems.length === 0 ? (
        <p className="small muted">
          Замеров еще не было.{data.next_planned ? ` Первый: ${fmtDate(data.next_planned)}.` : ""}
        </p>
      ) : (
        <>
          <p className="small muted">Ответы программного доступа систем: в приложении у человека ответ может быть другим.</p>
          <div className="health-grid">
            {data.systems.map((s) => (
              <SystemCard key={`${s.system}-${s.kind}`} s={s} />
            ))}
          </div>
          {data.next_planned && <p className="small muted">Следующий замер: {fmtDate(data.next_planned)}.</p>}
        </>
      )}
      <QuestionList title="Вопросы о вашей нише" questions={general} />
      <QuestionList title="Вопросы о компании" questions={branded} />
    </>
  );
}

function SystemCard({ s }: { s: AiSystemRow }) {
  const [last, ...rest] = s.history;
  const why = noteText(last);
  const id = `ai-sys-${s.system}-${s.kind}`;
  return (
    <article className="card stack" aria-labelledby={id} data-system={s.system}>
      <h3 id={id}>{systemTitle(s)}</h3>
      <p className="small muted">
        Замер {fmtDate(last.planned_for)}
        {s.model ? `, модель ${s.model}` : ""}
        {s.region_applied ? `, регион ${s.region_applied}` : ""}.
      </p>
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
          <table className="t">
            <thead>
              <tr>
                <th>Дата</th>
                <th className="r">Упоминают</th>
                <th className="r">Ссылаются</th>
              </tr>
            </thead>
            <tbody>
              {/* смена списка вопросов отмечается у более нового замера: сравнивать через нее нельзя */}
              {s.history.slice(1).map((h, i) => (
                <tr key={h.planned_for}>
                  <td>
                    {fmtDate(h.planned_for)}
                    {s.history[i].series_break ? <span className="muted"> (другие вопросы)</span> : null}
                  </td>
                  <td className="r">{pct(h.mention_share)}</td>
                  <td className="r">{pct(h.link_share)}</td>
                </tr>
              ))}
            </tbody>
          </table>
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
                {shortName(a)}: {f.label}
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
            {systemTitle(a)}, {fmtDate(a.planned_for)}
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
