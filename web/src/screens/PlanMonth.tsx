import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { StrategyPlanItem, StrategyState, StrategyTopic } from "../api/types";
import { Badge, fmtDate, plural } from "../ui/kit";
import { safeHttps } from "./ManualPublishing";
import { dateCaption, NOTE_MAX, PATH_STEPS, scheduleText, STAGE, stageText } from "./planMonthModel";
import { DECISION } from "./strategyModel";

type Act = (fn: () => Promise<StrategyState>) => void;
type Panel = { key: string; kind: "swap" | "note" } | null;

/** В сохраненном плане статус не должен звучать как задание или обещание продолжить работу. */
const HELD_STAGE: Partial<Record<StrategyPlanItem["stage"], string>> = {
  topic: "Тема в плане",
  queued: "Тема согласована",
  preparing: "Подготовка статьи",
  review: "Статья на согласовании",
  revision: "Запрошены правки",
  approved: "Статья утверждена",
  awaiting: "Публикация отправлена",
  withdrawn: "Статья снята",
};

/** Путь темы: тема, статья, публикация и текущий этап словами (сервер сообщает этап по фактам статей и публикаций). */
function StagePath({ item, held }: { item: StrategyPlanItem | undefined; held: boolean }) {
  if (!item) return <span className="muted small">нет данных</span>;
  const s = STAGE[item.stage];
  const page = safeHttps(item.url);
  return (
    <div data-stage={item.stage}>
      <ol className="small" style={{ display: "flex", gap: 4, flexWrap: "wrap", listStyle: "none", margin: 0, padding: 0 }} aria-label="Путь темы до опубликованной страницы">
        {PATH_STEPS.map((name, i) => (
          <li key={name} data-state={s.path[i]} aria-current={s.path[i] === "now" ? "step" : undefined}>
            <Badge tone={s.path[i] === "done" ? "ok" : s.path[i] === "now" ? "accent" : undefined} plain={s.path[i] === "todo"}>
              {name}
            </Badge>
          </li>
        ))}
      </ol>
      <div className="small" style={{ marginTop: 4 }}>
        {(held && HELD_STAGE[item.stage]) || stageText(item)}
      </div>
      {item.article_id && item.stage !== "published" && (
        <Link className="small" to={`/articles/${item.article_id}`}>
          Открыть статью
        </Link>
      )}
      {item.stage === "published" && item.article_id && (
        <div className="small">
          <Link to={`/articles/${item.article_id}`}>Статья</Link>
          {page && (
            <>
              {" · "}
              <a href={page} target="_blank" rel="noopener noreferrer">
                Страница на сайте
              </a>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function Why({ t, services }: { t: StrategyTopic; services: string | null }) {
  const linked = t.reasons.some((r) => r.startsWith("связана с услугами"));
  return (
    <div className="small">
      {t.asset ? (
        <div>
          <strong>Чем статья будет полезна:</strong> {t.asset}
        </div>
      ) : (
        <div className="muted">Чем статья будет полезна: не указано</div>
      )}
      <div className="muted">{t.decision_reason}</div>
      {/* какую страницу обновим, называем здесь: без колонки «Похожая страница» план не согласовывают вслепую */}
      {t.decision === "update" && t.nearest && (
        <div data-nearest="1">
          {safeHttps(t.nearest.url) ? (
            <a href={safeHttps(t.nearest.url) ?? undefined} target="_blank" rel="noopener noreferrer">
              {t.nearest.title ?? t.nearest.url}
            </a>
          ) : (
            <>{t.nearest.title ?? t.nearest.url ?? (t.nearest.slug ? `статья ${t.nearest.slug}` : "без заголовка")}</>
          )}
        </div>
      )}
      <ul className="muted" style={{ margin: "4px 0 0", paddingLeft: 16 }}>
        {t.reasons.map((r) => (
          <li key={r}>{r}</li>
        ))}
      </ul>
      {linked && services && <div className="muted">Продвигает вашу услугу: {services.length > 140 ? `${services.slice(0, 140)}…` : services}</div>}
    </div>
  );
}

function SwapPanel({ topic, reserve, auto, busy, onSwap, onClose }: { topic: StrategyTopic; reserve: StrategyTopic[]; auto: boolean; busy: boolean; onSwap: (withKey: string) => void; onClose: () => void }) {
  const [pick, setPick] = useState<string>("");
  return (
    <div className="stack" data-testid="swap-panel">
      <p className="small">
        Заменить «{topic.query}» темой из резерва. Выбранная тема встанет на то же место, а замененная будет отклонена. План после этого соберется заново, и выбранная тема войдет в него только после того, как {auto ? "новый план будет согласован: это мы сделаем сами" : "вы согласуете новый план"}.
      </p>
      {reserve.length === 0 ? (
        <p className="small muted">В резерве нет тем: допущенных тем не больше, чем влезает в план.</p>
      ) : (
        <fieldset style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="small muted">Тема из резерва</legend>
          {reserve.map((r) => (
            <label key={r.key} className="small" style={{ display: "block", margin: "4px 0" }}>
              <input type="radio" name={`swap-${topic.key}`} value={r.key} checked={pick === r.key} onChange={() => setPick(r.key)} /> <strong>{r.query}</strong>
              <span className="muted"> · {r.intent_text}</span>
              {r.asset && <span className="muted"> · {r.asset}</span>}
            </label>
          ))}
        </fieldset>
      )}
      <div className="row">
        <button className="btn primary sm" disabled={busy || !pick} onClick={() => onSwap(pick)}>
          Заменить тему
        </button>
        <button className="btn ghost sm" onClick={onClose}>
          Не менять
        </button>
      </div>
    </div>
  );
}

function NotePanel({ topic, busy, onSave, onClose }: { topic: StrategyTopic; busy: boolean; onSave: (text: string) => void; onClose: () => void }) {
  const [text, setText] = useState(topic.note?.text ?? "");
  const over = text.length > NOTE_MAX;
  return (
    <div className="stack" data-testid="note-panel">
      <label className="small" htmlFor={`note-${topic.key}`}>
        Комментарий к теме «{topic.query}»
      </label>
      <textarea id={`note-${topic.key}`} rows={3} value={text} onChange={(e) => setText(e.target.value)} aria-describedby={`note-hint-${topic.key}`} style={{ width: "100%" }} />
      <p className="small muted" id={`note-hint-${topic.key}`}>
        Комментарий не отклоняет тему и не меняет план. Его увидит команда Echo AI. Не пишите в нем пароли и персональные данные. {text.length} из {NOTE_MAX} знаков.
      </p>
      <div className="row">
        <button className="btn primary sm" disabled={busy || over} onClick={() => onSave(text)}>
          Сохранить комментарий
        </button>
        {topic.note && (
          <button className="btn ghost sm" disabled={busy} onClick={() => onSave("")}>
            Удалить комментарий
          </button>
        )}
        <button className="btn ghost sm" onClick={onClose}>
          Закрыть
        </button>
      </div>
      {over && <p className="small">Комментарий длиннее {NOTE_MAX} знаков: сократите.</p>}
    </div>
  );
}

/** План месяца: тема, зачем она, плановая дата, где она на пути до страницы; комментарий и замена из резерва. Данные дат и этапов
 * приходят с сервера (strategy.plan): на экране ничего не считается и не придумывается. */
export default function PlanMonth({ data, owner, act, busy, held = false }: {
  data: StrategyState; owner: boolean; act: Act; busy: boolean; held?: boolean;
}) {
  const api = useApi();
  const [panel, setPanel] = useState<Panel>(null);
  const s = data.strategy;
  if (!s) return null;
  const r = s.result;
  const byKey = new Map(r.topics.map((t) => [t.key, t]));
  const topics = r.month_plan.topics.map((k) => byKey.get(k)).filter((t): t is StrategyTopic => !!t);
  const plan = s.plan ?? null;
  const items = new Map((plan?.items ?? []).map((i) => [i.key, i]));
  const reserve = (plan?.reserve ?? []).map((k) => byKey.get(k)).filter((t): t is StrategyTopic => !!t);
  const services = r.goals.services?.value ?? null;
  const canSwap = owner && !!plan?.swap && reserve.length > 0;
  const close = () => setPanel(null);
  const swap = (key: string, withKey: string) => {
    close();
    // замена делает версию устаревшей: сразу собираем новую, чтобы клиент увидел итоговый план, а его могли согласовать
    act(() => api.swapStrategyTopic(key, withKey).then(() => api.buildStrategy().catch(() => api.getStrategy())));
  };
  return (
    <div className="stack" data-testid="plan-month">
      {services && (
        <p className="small" data-testid="plan-services">
          <strong>Что продвигаем (из вашей анкеты):</strong> {services}
        </p>
      )}
      {plan && !held && (
        <p className="small muted" data-testid="plan-schedule" data-basis={plan.schedule.basis ?? "none"}>
          {scheduleText(plan.schedule, fmtDate)}
        </p>
      )}
      <div className="table-wrap cards-sm">
        <table className="t t-cards" aria-label="План месяца">
          <thead>
            <tr>
              <th>Когда</th>
              <th>Тема и запрос</th>
              <th>Зачем эта тема</th>
              <th>Что с ней сейчас</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {topics.map((t) => {
              const item = items.get(t.key);
              const d = DECISION[t.decision];
              const open = panel?.key === t.key ? panel.kind : null;
              return (
                <Fragment key={t.key || t.query}>
                  <tr data-topic={t.key} data-decision={t.decision} data-vetoed={t.vetoed_now ? "1" : "0"} data-stage={item?.stage ?? "none"}>
                    <td className="small" data-label="Когда">
                      {item?.date ? (
                        <>
                          <strong>{fmtDate(item.date)}</strong>
                          <div className={item.late && !held ? "" : "muted"}>
                            {held && item.date_kind === "plan" ? "плановая дата" : dateCaption(item)}
                          </div>
                        </>
                      ) : (
                        <span className="muted">нет данных</span>
                      )}
                    </td>
                    <td className="wide" data-label="Тема и запрос">
                      <strong>{t.query}</strong>
                      <div className="small muted">{t.intent_text}</div>
                      <Badge tone={d.tone}>{d.label}</Badge>
                      {t.pinned && (
                        <div className="small" data-testid="pinned">
                          Вы выбрали эту тему вместо «{t.pinned.replaces ?? "другой"}»
                        </div>
                      )}
                      {t.note && (
                        <div className="small" data-testid="note">
                          Ваш комментарий: {t.note.text}
                        </div>
                      )}
                    </td>
                    <td className="wide" data-label="Зачем эта тема">
                      <Why t={t} services={services} />
                    </td>
                    <td className="wide" data-label="Что с ней сейчас">
                      <StagePath item={item} held={held} />
                    </td>
                    <td className="wide" data-label="Действия">
                      {t.vetoed_now ? (
                        <>
                          <Badge tone="crit">Отклонена</Badge>
                          {t.vetoed_now.reason && <div className="small muted">{t.vetoed_now.reason}</div>}
                          {owner && (
                            <button className="btn ghost sm" disabled={busy} onClick={() => act(() => api.restoreStrategyTopic(t.key))}>
                              Вернуть
                            </button>
                          )}
                        </>
                      ) : (
                        owner && (
                          <div className="stack">
                            <button className="btn ghost sm" disabled={busy} onClick={() => act(() => api.rejectStrategyTopic(t.key, ""))}>
                              Отклонить
                            </button>
                            {canSwap && !(data.auto_approve && item?.article_id) && (
                              <button className="btn ghost sm" disabled={busy} aria-expanded={open === "swap"} onClick={() => setPanel(open === "swap" ? null : { key: t.key, kind: "swap" })}>
                                Заменить
                              </button>
                            )}
                            <button className="btn ghost sm" disabled={busy} aria-expanded={open === "note"} onClick={() => setPanel(open === "note" ? null : { key: t.key, kind: "note" })}>
                              {t.note ? "Изменить комментарий" : "Комментарий"}
                            </button>
                          </div>
                        )
                      )}
                    </td>
                  </tr>
                  {open && (
                    <tr data-panel={open}>
                      <td colSpan={5} className="wide">
                        {open === "swap" ? (
                          <SwapPanel topic={t} reserve={reserve} auto={data.auto_approve === true} busy={busy} onSwap={(w) => swap(t.key, w)} onClose={close} />
                        ) : (
                          <NotePanel
                            topic={t}
                            busy={busy}
                            onClose={close}
                            onSave={(text) => {
                              close();
                              act(() => api.noteStrategyTopic(t.key, text));
                            }}
                          />
                        )}
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      {plan && r.month_plan.status === "ok" && (
        <details className="card" data-testid="reserve">
          <summary>
            Резерв тем ({reserve.length}) <span className="muted">· не вошли в план из-за числа статей в месяц</span>
          </summary>
          <div className="stack" style={{ marginTop: 12 }}>
            {reserve.length === 0 ? (
              <p className="small muted">Допущенных тем сверх плана нет.</p>
            ) : (
              <>
                <p className="small muted">
                  {plural(reserve.length, "Эта тема допущена", "Эти темы допущены", "Эти темы допущены")}, но в план месяца не вошли.{" "}
                  {owner && (plan.swap ? "Любую можно поставить вместо темы плана кнопкой «Заменить»." : data.auto_approve ? "Заменить тему можно, когда версия плана актуальна: соберите стратегию заново." : "Заменить тему можно до согласования плана, когда версия актуальна.")}
                </p>
                <ul className="small" style={{ margin: 0, paddingLeft: 16 }}>
                  {reserve.map((t) => (
                    <li key={t.key}>
                      <strong>{t.query}</strong> <span className="muted">· {t.intent_text}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        </details>
      )}
    </div>
  );
}
