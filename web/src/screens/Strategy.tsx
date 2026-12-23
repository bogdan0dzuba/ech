import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { StrategyState, StrategyTopic } from "../api/types";
import { isAdmin, useSessionOptional } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead } from "../ui/kit";
import { safeHttps } from "./ManualPublishing";
import PlanMonth from "./PlanMonth";
import { promotionHold } from "./home/PromotionHome";
import { briefEmpty, DECISION, fmtNumber, generationText, nearestMissingText, noDataText, pagesText, planEmptyText, PRIORITY, staleText, strategyErrorText } from "./strategyModel";

type Act = (fn: () => Promise<StrategyState>) => void;

function Demand({ t }: { t: StrategyTopic }) {
  if (!t.demand) return <span className="muted">нет данных</span>;
  const d = t.demand;
  return (
    <>
      {fmtNumber(d.count)} в месяц
      {d.phrase && <div className="small">по запросу «{d.phrase}»</div>}
      <div className="small muted">
        Вордстат, {d.month}
        {d.region ? `, ${d.region}` : ""}, снято {d.checked_at}
      </div>
    </>
  );
}

type PagesState = { status: string; checked: number };

/** compact: таблица плана месяца для владельца бизнеса (тема, польза, что предлагаем). Полная карточка темы в «Все темы по группам».
 * pages: состояние списка страниц сайта (r.pages). Без полного списка «не нашли» было бы догадкой: «нет данных» (E2E #558).
 * Не передано: «нет данных» (отказ в безопасную сторону). */
function TopicRow({ t, owner, act, compact = false, pages }: { t: StrategyTopic; owner: boolean; act: Act; compact?: boolean; pages?: PagesState }) {
  const api = useApi();
  const p = PRIORITY[t.priority];
  const d = DECISION[t.decision];
  return (
    <tr data-topic={t.key} data-decision={t.decision} data-vetoed={t.vetoed_now ? "1" : "0"}>
      <td>
        <strong>{t.query}</strong>
        <div className="small muted">{t.intent_text}</div>
      </td>
      <td className="small">{t.asset ?? <span className="muted">нет</span>}</td>
      {!compact && (
      <td className="small">
        {t.nearest ? (
          <>
            {t.nearest.title ?? "без заголовка"}
            {t.nearest.url ? (
              <div className="muted">
                {t.nearest.url}
                {t.nearest.noindex ? " (закрыта от индексации, но своя)" : ""}
              </div>
            ) : (
              t.nearest.slug && <div className="muted">статья {t.nearest.slug}, еще не вышла</div>
            )}
          </>
        ) : (
          <span className="muted">{nearestMissingText(pages)}</span>
        )}
      </td>
      )}
      {!compact && (
      <td className="small">
        <Demand t={t} />
      </td>
      )}
      <td>
        <Badge tone={d.tone}>{d.label}</Badge>
        {t.review?.applied && <div className="small">Решение Echo AI</div>}
        <div className="small muted">{t.decision_reason}</div>
        {/* В коротком плане колонки своей страницы нет: какую страницу обновим, называем здесь, чтобы план не согласовывали вслепую. */}
        {compact && t.decision === "update" && t.nearest && (
          <div className="small" data-nearest="1">
            {safeHttps(t.nearest.url) ? (
              <a href={safeHttps(t.nearest.url) ?? undefined} target="_blank" rel="noopener noreferrer">
                {t.nearest.title ?? t.nearest.url}
              </a>
            ) : (
              <>{t.nearest.title ?? t.nearest.url ?? (t.nearest.slug ? `статья ${t.nearest.slug}` : "без заголовка")}</>
            )}
          </div>
        )}
      </td>
      {!compact && (
      <td>
        <Badge tone={p.tone}>{p.label}</Badge>
        <ul className="small muted" style={{ margin: "4px 0 0", paddingLeft: 16 }}>
          {t.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      </td>
      )}
      <td>
        {t.vetoed_now ? (
          <>
            <Badge tone="crit">Отклонена</Badge>
            {t.vetoed_now.reason && <div className="small muted">{t.vetoed_now.reason}</div>}
            {owner && (
              <button className="btn ghost sm" onClick={() => act(() => api.restoreStrategyTopic(t.key))}>
                Вернуть
              </button>
            )}
          </>
        ) : (
          owner && (
            <button className="btn ghost sm" onClick={() => act(() => api.rejectStrategyTopic(t.key, ""))}>
              Отклонить
            </button>
          )
        )}
      </td>
    </tr>
  );
}

function TopicTable({ topics, owner, act, label, compact = false, pages }: { topics: StrategyTopic[]; owner: boolean; act: Act; label: string; compact?: boolean; pages?: PagesState }) {
  return (
    <div className="table-wrap">
      <table className="t" aria-label={label}>
        <thead>
          <tr>
            <th>Что ищут люди и зачем</th>
            <th>Чем статья будет полезна</th>
            {!compact && <th>Похожая страница на вашем сайте</th>}
            {!compact && <th>Сколько ищут</th>}
            <th>Что предлагаем</th>
            {!compact && <th>Насколько важно и почему</th>}
            <th />
          </tr>
        </thead>
        <tbody>
          {topics.map((t) => (
            <TopicRow key={t.key || t.query} t={t} owner={owner} act={act} compact={compact} pages={pages} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Body({ data, owner, team, act, busy, held }: {
  data: StrategyState; owner: boolean; team: boolean; act: Act; busy: boolean; held: boolean;
}) {
  const api = useApi();
  const s = data.strategy;
  if (!s) return null;
  const r = s.result;
  const byKey = new Map(r.topics.map((t) => [t.key, t]));
  const planTopics = r.month_plan.topics.map((k) => byKey.get(k)).filter((t): t is StrategyTopic => !!t);
  const auto = data.auto_approve === true;
  const waits = !s.approved && data.stale.length === 0 && r.month_plan.status === "ok";
  const noBrief = briefEmpty(r.goals);
  return (
    <div className="stack-lg">
      {data.stale.length > 0 && (
        <Banner kind="warn">
          После сборки версии {s.version}: {staleText(data.stale)}.{owner && (auto && !team ? " План обновит команда Echo AI, от вас ничего не нужно." : auto ? " Соберите стратегию заново, чтобы увидеть актуальный план: согласуем его сами." : " Соберите стратегию заново, чтобы увидеть и согласовать актуальный план.")}
        </Banner>
      )}
      {noBrief && !held && (
        <Banner kind="warn">
          <span data-testid="brief-empty">
            Анкета не заполнена: цели, регионы, аудитория, услуги и конкуренты пустые, без них темы статей подобрать не на что.{" "}
            {owner ? <Link to="/brief">Заполнить анкету в «Настройках», вкладка «О компании»</Link> : "Анкету заполняет владелец проекта."}
          </span>
        </Banner>
      )}
      <details className="card" data-testid="goals">
        <summary>Цели и текущее состояние</summary>
        <div className="stack" style={{ marginTop: 12 }}>
        <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
          {Object.entries(r.goals).map(([k, g]) => (
            <li key={k}>
              {g.label}: {g.value ?? <span className="muted">нет данных ({g.reason ?? "не заполнено"})</span>}
            </li>
          ))}
        </ul>
        <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
          {r.state.map((x) => (
            <li key={x.key} data-source={x.key} data-status={x.status}>
              {x.title}
              {x.origin ? ` (${x.origin})` : ""}:{" "}
              {x.status === "not_connected" ? (
                <span className="muted">не подключено</span>
              ) : x.items.length === 0 ? (
                <span className="muted">нет данных: {noDataText(x.reason)}</span>
              ) : (
                <>
                  {x.items.map((i) => `${i.label}: ${i.value === null ? i.text ?? "нет данных" : fmtNumber(i.value)}${i.unit ? " " + i.unit : ""}`).join("; ")}
                  {x.observed_at && <span className="muted">, данные от {fmtDate(x.observed_at)}</span>}
                </>
              )}
            </li>
          ))}
        </ul>
        </div>
      </details>
      {/* «Что сделать на сайте» это работа команды (план оптимизации в «Работе по сайту»): клиенту во вкладке «План месяца» не показываем */}
      {team && <section className="card stack" data-testid="site-actions">
        <h3>Что сделать на сайте до статей</h3>
        {r.site_actions.status !== "ok" ? (
          <p className="small muted">Нет данных: {noDataText(r.site_actions.reason)}.</p>
        ) : r.site_actions.items.length === 0 ? (
          <p className="small">Срочных замечаний план оптимизации не нашел.</p>
        ) : (
          <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
            {r.site_actions.items.map((i) => (
              <li key={i.id}>
                {i.title} ({i.count} из {i.of})
              </li>
            ))}
          </ul>
        )}
        <Link to="/plan" className="small">
          Открыть «План оптимизации»
        </Link>
      </section>}
      <section className="stack" data-testid="month-plan">
        <h3>План месяца</h3>
        {r.month_plan.status !== "ok" ? (
          <Banner kind="info">{held ? "В этой версии нет плана месяца." : planEmptyText(r.month_plan.reason, noBrief)}</Banner>
        ) : (
          <>
            <p className="small">
              Тем в плане: {planTopics.length}
              {r.month_plan.month_articles !== null ? ` (не больше ${r.month_plan.month_articles} в месяц; это потолок, а не цель)` : ""}.
              {/* заметка сервера начинается со строчной: здесь она отдельное предложение (Issue #696) */}
              {r.month_plan.reason ? ` ${r.month_plan.reason.charAt(0).toUpperCase()}${r.month_plan.reason.slice(1)}.` : ""}
            </p>
            {owner && <p className="small muted">
              Лишнюю тему уберите кнопкой «Отклонить», вместо нее можно взять тему из резерва («Заменить»), а свое замечание к теме оставьте в «Комментарии»: он ничего не отклоняет. {auto ? "Согласовывать план не нужно, это мы делаем сами." : "Согласуйте план кнопкой под таблицей."} Выходят ли статьи после проверок сами или после вашего согласования, видно в разделе «Статьи», до выхода статью можно вернуть на правки. Статьи о медицине, праве, финансах и безопасности ждут вашего решения. Спрос и похожие страницы: в «Все темы по группам» ниже.
            </p>}
            {held && <p className="small muted">Сохраненный план доступен для просмотра. Даты в нем могут измениться.</p>}
            <PlanMonth key={owner ? "edit" : "read"} data={data} owner={owner} held={held} act={act} busy={busy} />
          </>
        )}
        {s.approved ? (
          <Banner kind="info">
            <span data-generation={s.generation?.state ?? "none"}>
              План версии {s.version} согласован {s.approved_by_system ? "автоматически " : ""}{fmtDate(s.approved_at)}. {!held && generationText(s.generation, fmtDate(s.generation?.handed_at ?? null))}
            </span>
          </Banner>
        ) : (
          waits && auto ? (
            !held && (
              <Banner kind="info">
                <span data-testid="auto-approve">Этот план согласуем сами, от вас ничего не нужно. Обычно это занимает несколько часов; анкета «О компании» должна быть подтверждена.</span>
              </Banner>
            )
          ) : (
            waits && owner && (
              <div className="row">
                <button className="btn primary" onClick={() => act(() => api.approveStrategy(s.version, s.plan_sha))}>
                  Согласовать план месяца
                </button>
              </div>
            )
          )
        )}
      </section>
      <details className="card">
        <summary>
          Все темы по группам ({r.topics.length})
          {r.pages.status !== "ok" && <span className="muted"> · {pagesText(r.pages)}</span>}
        </summary>
        <div className="stack" style={{ marginTop: 12 }}>
          {r.clusters.map((c) => (
            <div key={c.name} className="stack" data-cluster={c.name}>
              <p className="small">
                <strong>{c.name}</strong> {c.priority ? <Badge tone={PRIORITY[c.priority].tone}>{PRIORITY[c.priority].label}</Badge> : null}{" "}
                <span className="muted">{c.reason}</span>
              </p>
              <TopicTable topics={r.topics.filter((t) => t.cluster === c.name)} owner={owner} act={act} label={`Кластер ${c.name}`} pages={r.pages} />
            </div>
          ))}
        </div>
      </details>
      <p className="small muted">
        Версия {s.version} от {fmtDate(s.built_at)}. {r.note}
      </p>
    </div>
  );
}

export default function Strategy() {
  const api = useApi();
  const session = useSessionOptional();
  const owner = !!session && session.state.status === "ready" && isOwner(session.state.me);
  const hold = session?.state.status === "ready" ? promotionHold(session.state.me) : null;
  const team = !!session && session.state.status === "ready" && (isAdmin(session.state.me.platform_role) || Boolean(session.state.me.support));
  const [view, setView] = useState<{ status: "loading" } | { status: "error"; error: Error } | { status: "ready"; data: StrategyState }>({ status: "loading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    return api.getStrategy().then(
      (data) => setView({ status: "ready", data }),
      (e) => setView({ status: "error", error: e as Error }),
    );
  }, [api]);

  useEffect(() => {
    let alive = true;
    void api.getStrategy().then(
      (data) => alive && setView({ status: "ready", data }),
      (e) => alive && setView({ status: "error", error: e as Error }),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  const act: Act = (fn) => {
    setBusy(true);
    setError(null);
    fn().then(
      (data) => setView({ status: "ready", data }),
      (e) => setError(strategyErrorText(e)),
    ).finally(() => setBusy(false));
  };

  const data = view.status === "ready" ? view.data : null;
  return (
    <>
      <PageHead
        title="Стратегия продвижения"
      />
      {view.status === "loading" && <LoadingBlock rows={4} />}
      {view.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(view.error)} onRetry={() => void load()} />}
      {data && (
        <div className="stack-lg" aria-busy={busy}>
          {error && <Banner kind="crit">{error}</Banner>}
          {data.site === null ? (
            <EmptyState
              title="Адрес сайта не указан"
              action={!hold && (
                <Link className="btn primary" to="/connect">
                  Открыть «Подключения»
                </Link>
              )}
            >
              {!hold && "Стратегия строится для сайта: сначала сохраните его адрес."}
            </EmptyState>
          ) : (
            <div className="card stack">
              <p className="small">
                Сайт: <strong>{data.site}</strong>.{data.topic_set || hold ? "" : " Темы готовит команда Echo AI."}
              </p>
              {!owner && !hold && <Banner kind="info">{data.auto_approve ? "Собирать план и менять темы может только владелец проекта." : "Собирать, отклонять темы и согласовывать план может только владелец проекта."}</Banner>}
              {/* план собирается и согласуется сам: клиенту собирать нечего */}
              {owner && !hold && (team || !data.auto_approve) && (
                <div className="row">
                  <button className="btn primary" disabled={busy || data.builds_left === 0} onClick={() => act(() => api.buildStrategy())}>
                    {data.strategy ? "Собрать заново" : "Собрать стратегию"}
                  </button>
                </div>
              )}
              {owner && !hold && data.auto_approve !== undefined && (
                <label className="check-row">
                  <input type="checkbox" checked={data.auto_approve} disabled={busy} onChange={(e) => {
                    const auto = e.target.checked;
                    act(() => api.setStrategyApprovalMode(auto));
                  }} />
                  <span>
                    Согласовывать планы месяца автоматически
                    <span className="hint" style={{ display: "block" }}>
                      {data.auto_approve
                        ? "Новый план начинает действовать без вашего участия. Лишнюю тему можно отклонить: если статью по ней еще не начали готовить, писать ее не будем."
                        : "Новый план ждет вашей кнопки «Согласовать план месяца», все темы согласуются одним нажатием. До этого статьи по нему не готовятся."}
                    </span>
                  </span>
                </label>
              )}
            </div>
          )}
          {data.site !== null && !data.strategy && (
            <EmptyState title="Стратегия еще не собиралась">{hold
              ? {
                scheduled: "Ее можно будет собрать после начала работ.",
                paused: "Ее можно будет собрать после возобновления работ.",
                setup: "Сборка стратегии доступна после подключения продвижения.",
                awaiting_payment: "Сборка стратегии пока недоступна.",
                completed: "За завершенный период стратегии нет.",
              }[hold]
              : owner && (data.auto_approve ? `Соберем ее сами, когда будут готовы темы.${team ? " Можно не ждать и нажать «Собрать стратегию»." : ""}` : "Нажмите «Собрать стратегию».")}</EmptyState>
          )}
          <Body data={data} owner={owner && !hold} held={!!hold} team={team} act={act} busy={busy} />
        </div>
      )}
    </>
  );
}
