import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import type { PlanChannel, PlanChannelState, StrategyPlanItem, StrategyState, StrategyTopic } from "../api/types";
import { Badge, fmtDate } from "../ui/kit";
import { ArticleCard } from "./ArticleView";
import { channelLabel } from "./articles/Announcements";
import { safeHttps } from "./ManualPublishing";
import { dateCaption, NOTE_MAX, scheduleText, stageText } from "./planMonthModel";
import { DECISION, topicsByKey } from "./strategyModel";

type Act = (fn: () => Promise<StrategyState>) => void;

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

/** Текущий этап темы одной строкой (сервер сообщает этап по фактам статей и публикаций). */
function StageLine({ item, held }: { item: StrategyPlanItem | undefined; held: boolean }) {
  if (!item) return <span className="muted small">нет данных</span>;
  const page = safeHttps(item.url);
  return (
    <div className="small" data-stage={item.stage}>
      {item.date_kind !== "published" && <div>{(held && HELD_STAGE[item.stage]) || stageText(item)}</div>}
      {item.article_id && item.stage !== "published" && (
        <Link to={`/articles/${item.article_id}`}>
          Открыть статью
        </Link>
      )}
      {item.stage === "published" && item.article_id && (
        <div>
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

/** Польза статьи видна сразу, основания темы по нажатию: одинаковые у всех строк, они прятали сам план. */
function Why({ t }: { t: StrategyTopic }) {
  return (
    <div className="small">
      {t.asset && <div className="muted">{t.asset}</div>}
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
      <details className="muted">
        <summary>Почему эта тема</summary>
        <div>{t.intent_text}. {t.decision_reason}</div>
        <ul style={{ margin: "4px 0 0", paddingLeft: 16 }}>
          {t.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      </details>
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

const STATE: Record<PlanChannelState, { label: string; tone?: "ok" | "warn" | "crit" }> = {
  waits: { label: "Ждет «Утвердить»", tone: "warn" },
  failed: { label: "Не вышло", tone: "crit" },
  approved: { label: "Утверждено", tone: "ok" },
  auto: { label: "Утверждать не нужно" },
  sent: { label: "Отправлено, ждем выхода" },
  out: { label: "Вышло", tone: "ok" },
};

/** Каналы статьи по состояниям: слово, а не только цвет. */
function Channels({ list }: { list: PlanChannel[] }) {
  return (
    <span className="plan-marks">
      {(Object.keys(STATE) as PlanChannelState[]).map((state) => {
        const names = list.filter((c) => c.state === state).map(channelLabel);
        return names.length > 0 && <Badge key={state} tone={STATE[state].tone}>{STATE[state].label}: {names.join(", ")}</Badge>;
      })}
    </span>
  );
}

function When({ item, held }: { item: StrategyPlanItem | undefined; held: boolean }) {
  if (!item?.date) return <span className="small muted">{item ? "без даты" : "нет данных"}</span>;
  return (
    <span className="small">
      <strong>{fmtDate(item.date)}</strong> <span className={item.late && !held ? "" : "muted"}>{held && item.date_kind === "plan" ? "плановая дата" : dateCaption(item)}</span>
    </span>
  );
}

/** Тема целиком: зачем она, что с ней сейчас и, если статья готова, сама статья по каналам. */
function Topic({ t, item, data, owner, act, busy, held, reserve, canSwap, onChange }: {
  t: StrategyTopic; item: StrategyPlanItem | undefined; data: StrategyState; owner: boolean; act: Act; busy: boolean; held: boolean;
  reserve: StrategyTopic[]; canSwap: boolean; onChange: () => void;
}) {
  const api = useApi();
  const [open, setOpen] = useState<"swap" | "note" | null>(null);
  const close = () => setOpen(null);
  const toggle = (kind: "swap" | "note") => setOpen(open === kind ? null : kind);
  const d = DECISION[t.decision];
  const mayAct = owner && !t.vetoed_now && item?.stage !== "published";
  return (
    <>
      <section className="card stack" aria-label={`Тема «${t.query}»`}>
        <div>
          <When item={item} held={held} />
          <h2>{item?.title || t.query}</h2>
          {item?.title && <p className="small muted">Тема: {t.query}</p>}
        </div>
        {t.decision !== "new" && <div><Badge tone={d.tone}>{d.label}</Badge></div>}
        <StageLine item={item} held={held} />
        <Why t={t} />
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
        {t.vetoed_now && (
          <div className="stack">
            <div><Badge tone="crit">Отклонена</Badge></div>
            {t.vetoed_now.reason && <div className="small muted">{t.vetoed_now.reason}</div>}
            {owner && (
              <div>
                <button className="btn ghost sm" disabled={busy} onClick={() => act(() => api.restoreStrategyTopic(t.key))}>
                  Вернуть
                </button>
              </div>
            )}
          </div>
        )}
        {mayAct && (
          <div className="row">
            <button className="btn ghost sm" disabled={busy} onClick={() => act(() => api.rejectStrategyTopic(t.key, ""))}>
              Отклонить тему
            </button>
            {canSwap && !(data.auto_approve && item?.article_id) && (
              <button className="btn ghost sm" disabled={busy} aria-expanded={open === "swap"} onClick={() => toggle("swap")}>
                Заменить
              </button>
            )}
            <button className="btn ghost sm" disabled={busy} aria-expanded={open === "note"} onClick={() => toggle("note")}>
              {t.note ? "Изменить комментарий" : "Комментарий"}
            </button>
          </div>
        )}
        {mayAct && open === "swap" && <SwapPanel topic={t} reserve={reserve} auto={data.auto_approve === true} busy={busy} onClose={close} onSwap={(withKey) => {
          close();
          act(async () => {
            const swapped = await api.swapStrategyTopic(t.key, withKey);
            try {
              return await api.buildStrategy();
            } catch {
              // замена уже сохранена: показываем ее состояние, экран сам скажет про устаревшую сборку
              return await api.getStrategy().catch(() => swapped);
            }
          });
        }} />}
        {mayAct && open === "note" && <NotePanel topic={t} busy={busy} onClose={close} onSave={(text) => { close(); act(() => api.noteStrategyTopic(t.key, text)); }} />}
      </section>
      {item?.article_id && <ArticleCard key={item.article_id} id={item.article_id} embedded onChange={onChange} />}
    </>
  );
}

/** Что открыть первым: где нужен клиент, иначе ближайшее невышедшее. */
const waitsClient = (i: StrategyPlanItem | undefined) => !!i && (i.needs_client || !!i.channels?.some((c) => c.state === "waits"));

/** План месяца: слева темы по датам, справа выбранная. Этапы, даты и метки каналов приходят с сервера (strategy.plan): на экране
 * ничего не считается и не придумывается. На телефоне виден сначала список, тема открывается вместо него. */
export default function PlanMonth({ data, owner, act, busy, held = false, onChange }: {
  data: StrategyState; owner: boolean; act: Act; busy: boolean; held?: boolean; onChange: () => void;
}) {
  const [params, setParams] = useSearchParams();
  const pane = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const first = useRef<string | null>(null); // открытая сама тема остается открытой и после «Утвердить»
  const asked = params.get("topic");
  // на телефоне список закрыт темой: чтение и клавиатура продолжаются с нее, а не с начала страницы
  useEffect(() => { if (asked && list.current && getComputedStyle(list.current).display === "none") pane.current?.focus(); }, [asked]);
  const s = data.strategy;
  if (!s) return null;
  const r = s.result;
  const byKey = topicsByKey(r.topics);
  const topics = r.month_plan.topics.map((k) => byKey.get(k)).filter((t): t is StrategyTopic => !!t);
  const plan = s.plan ?? null;
  const items = new Map((plan?.items ?? []).map((i) => [i.key, i]));
  const reserve = (plan?.reserve ?? []).map((k) => byKey.get(k)).filter((t): t is StrategyTopic => !!t);
  const canSwap = owner && !!plan?.swap && reserve.length > 0;
  const chosen = topics.find((t) => t.key === asked);
  const shown = chosen ?? topics.find((t) => t.key === first.current) ?? topics.find((t) => waitsClient(items.get(t.key)) && !t.vetoed_now)
    ?? topics.find((t) => items.get(t.key)?.stage !== "published" && !t.vetoed_now) ?? topics[0];
  first.current = shown?.key ?? null;
  // первый выбор остается в истории: на телефоне «Назад» возвращает к списку
  const go = (key: string | null) => setParams((p) => {
    if (key) p.set("topic", key); else p.delete("topic");
    p.delete("channel");
    return p;
  }, { replace: !!chosen });
  const schedule = plan ? scheduleText(plan.schedule) : "";
  return (
    <div className="stack">
      {schedule && !held && (
        <p className="small muted" data-testid="plan-schedule">
          {schedule}
        </p>
      )}
      <div className="plan-split" data-open={chosen ? "1" : "0"}>
        <ul className="plan-list card" aria-label="План месяца" ref={list}>
          {topics.map((t) => {
            const item = items.get(t.key);
            return (
              <li key={t.key || t.query} data-topic={t.key} data-decision={t.decision} data-vetoed={t.vetoed_now ? "1" : "0"} data-stage={item?.stage ?? "none"}>
                <button type="button" aria-current={t === shown ? "true" : undefined} onClick={() => go(t.key)}>
                  <When item={item} held={held} />
                  <strong>{item?.title || t.query}</strong>
                  {t.vetoed_now ? <Badge tone="crit">Отклонена</Badge>
                    : !held && item?.channels?.length ? <Channels list={item.channels} />
                      : item && item.date_kind !== "published" && <span className="small muted">{(held && HELD_STAGE[item.stage]) || stageText(item)}</span>}
                </button>
              </li>
            );
          })}
        </ul>
        {shown && (
          <div className="plan-pane stack" ref={pane} tabIndex={-1} data-testid="plan-topic">
            <button type="button" className="btn ghost sm plan-back" onClick={() => go(null)}>← К плану</button>
            <Topic key={shown.key || shown.query} t={shown} item={items.get(shown.key)} data={data} owner={owner} act={act} busy={busy} held={held} reserve={reserve} canSwap={canSwap} onChange={onChange} />
          </div>
        )}
      </div>
    </div>
  );
}
