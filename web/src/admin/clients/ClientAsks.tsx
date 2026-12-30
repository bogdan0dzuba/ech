import { useEffect, useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type ClientAsk, type ClientAsks as Asks, type ClientAsksGroup } from "../../api/types";
import { errorText } from "../../errors";
import { saveBlob } from "../../saveBlob";
import { fmtDate } from "../../ui/kit";
import "./ClientAsks.css";

const ERRORS: Record<string, string> = {
  asks_changed: "Пока экран был открыт, список изменился. Посмотрите новый и повторите.",
  already_sent: "Это уже отправляли в эту группу меньше суток назад. Отметьте только то, чего клиент еще не получал.",
  facts_asked: "О фактах этого клиента уже спрашивали, ждем ответа. Снимите эту галочку. Ответ впишите в «О компании».",
  too_long: "Для одного сообщения это слишком длинно. Снимите часть галочек и отправьте по очереди.",
  group_busy: "К этой группе подключен и другой сайт. Для каждого сайта нужна своя группа.",
  chat_moved: "Группа только что изменилась в Telegram. Повторите.",
  chat_paused: "Группа на паузе. Снимите ее в «Уведомлениях» сайта.",
  chat_stopped: "Бот больше не может писать в эту группу. Подключите ее заново.",
  chat_refused: "Telegram не принял сообщение. Проверьте, что бот в группе и ему разрешено писать.",
  topic_not_found: "Темы, куда пишет бот, в группе больше нет. Выберите другую в «Группа Telegram для отчета».",
  topic_closed: "Тема, куда пишет бот, закрыта. Откройте ее в Telegram.",
  topic_refused: "Бот не может писать в свою тему. Проверьте, что ему разрешены сообщения.",
  bot_not_configured: "Telegram-бот еще не подключен.",
  telegram_unavailable: "Telegram не ответил, сообщение не ушло. Повторите чуть позже.",
  service_hold: "Работа по сайту остановлена, клиенту не пишем.",
  owner_only: "Отправляет тот, кто ведет сайт. Скачайте файл или скопируйте текст.",
};
const said = (e: unknown) => (e instanceof ApiRequestError && Object.hasOwn(ERRORS, e.code) && ERRORS[e.code]) || errorText(e);

export const askLines = (a: ClientAsk): string[] => [a.title, a.why, ...a.steps.map((s, n) => `${n + 1}. ${s}`), ...(a.forward ? ["Текст для пересылки:", a.forward] : [])];
/** То же, что пришлет бот, простым текстом: для другого чата или письма. */
export const asksText = (d: Asks, items: ClientAsk[]): string => [d.head, d.intro, ...items.flatMap((a) => ["", ...askLines(a)]), "", d.outro].join("\n");

const NOTHING = {
  ok: "Сейчас просить клиента не о чем: остальное делаем сами.",
  held: "Работа по сайту остановлена, клиента ни о чем не просим.",
  no_data: "Свежей проверки сайта Яндексом пока нет, поэтому подсказать нечего. Нужен подключенный Яндекс Вебмастер.",
};
/** Ответа нет, а сообщение могло уйти: «повторите» привело бы к двум одинаковым. */
const lost = (e: unknown) => e instanceof ApiRequestError && (e.code === "network" || e.status >= 500) && !Object.hasOwn(ERRORS, e.code);
const groupName = (g: ClientAsksGroup) => (g.title ? `«${g.title}»` : "без названия");
/** В Москве вечер или ночь: сообщение все равно уйдет сразу, об этом говорим до нажатия. */
export const lateInMoscow = (at: Date): boolean => { const h = (at.getUTCHours() + 3) % 24; return h < 9 || h >= 20; };

/** Готовое объяснение клиенту: видно целиком, лишнее снимается галочкой, дальше бот в группу, файл или текст. */
export function ClientAsks({ id, name, onSent, onGroup, onClose }: { id: string; name: string; /** Сообщение ушло: строка списка перечитывается. */ onSent: () => void; onGroup: () => void; onClose: () => void }) {
  const api = useApi();
  const [data, setData] = useState<Asks | null>(null);
  const [off, setOff] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    api.getClientAsks(id).then((d) => { if (active) { setData(d); setOff(d.items.filter((a) => a.recent).map((a) => a.code)); } }).catch((e: unknown) => { if (active) setError(said(e)); });
    return () => { active = false; };
  }, [api, id, attempt]);

  async function act(run: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await run();
    } catch (e) {
      setError(said(e));
      if (e instanceof ApiRequestError && ["asks_changed", "chat_moved"].includes(e.code)) setAttempt((n) => n + 1);
    } finally {
      setBusy(false);
    }
  }

  const items = data?.items ?? [], chosen = items.filter((a) => !off.includes(a.code)), codes = chosen.map((a) => a.code);
  const live = data?.groups.filter((g) => g.state === "active") ?? [], dead = data?.groups.filter((g) => g.state !== "active") ?? [];
  const nothing = busy || chosen.length === 0;
  const send = (g: ClientAsksGroup) => act(async () => {
    const r = await api.sendClientAsks(id, g.id, codes, data!.version).catch((e: unknown) => {
      if (lost(e)) return { result: "unknown" as const };
      throw e;
    });
    setDone(r.result === "sent" ? `Отправлено в группу ${groupName(g)}.` : `Отправка не подтверждена. Посмотрите в группе ${groupName(g)}, пришло ли сообщение.`);
    setAttempt((n) => n + 1);
    onSent();
  });
  const copy = async () => {
    try { await navigator.clipboard.writeText(asksText(data!, chosen)); setDone("Текст скопирован."); setError(null); } catch { setError("Скопировать не вышло: браузер не дал доступ к буферу. Скачайте файл."); }
  };

  return (
    <section className="site-plan cl-asks" aria-label={`Что отправить клиенту ${name}`}>
      {!data && !error && <p role="status">Смотрим, чего не хватает…</p>}
      {data && items.length === 0 && <p className="small">{NOTHING[data.nothing ?? "ok"]}</p>}
      {data && items.length > 0 && <>
        <p className="small muted">Клиент получит этот текст. Лишнее снимите галочкой.</p>
        <div className="cl-asks-text">
          <b>{data.head}</b>
          <p>{data.intro}</p>
          {items.map((a) => (
            <article key={a.code} className={off.includes(a.code) ? "cl-ask cl-ask-off" : "cl-ask"}>
              <label><input type="checkbox" checked={!off.includes(a.code)} disabled={busy} onChange={(e) => setOff(e.target.checked ? off.filter((c) => c !== a.code) : [...off, a.code])} /> <b>{a.title}</b>{a.sent_at && <small className="muted">{a.confirmed ? "отправляли" : "отправка не подтверждена,"} {fmtDate(a.sent_at)}</small>}</label>
              <p>{a.why}</p>
              <ol>{a.steps.map((s) => <li key={s}>{s}</li>)}</ol>
              {a.forward && <blockquote><small className="muted">Текст для пересылки</small>{a.forward}</blockquote>}
            </article>
          ))}
          <p>{data.outro}</p>
        </div>
        {data.can_send && !data.bot && <p className="small muted">{ERRORS.bot_not_configured}</p>}
        {!data.can_send && <p className="small muted">{ERRORS.owner_only}</p>}
        {data.can_send && live.length > 0 && lateInMoscow(new Date()) && <p className="small">В Москве сейчас не рабочее время, а сообщение придет сразу.</p>}
        <div className="row">
          {live.map((g) => <button key={g.id} type="button" className="btn primary sm" disabled={nothing || !data.bot} onClick={() => void send(g)}>Отправить в группу {groupName(g)}</button>)}
          {data.can_send && live.length === 0 && <button type="button" className="btn primary sm" disabled={busy || !data.bot} onClick={onGroup}>Подключить группу клиента</button>}
          <button type="button" className="btn sm" disabled={nothing} onClick={() => void act(async () => saveBlob(await api.clientAsksPdf(id, codes, data.version), `chto-nuzhno-${name.replace(/[^\p{L}\p{N}.-]/gu, "_")}.pdf`))}>Скачать PDF</button>
          <button type="button" className="btn ghost sm" disabled={nothing} onClick={() => void copy()}>Скопировать текст</button>
          <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
        </div>
        {dead.length > 0 && <p className="small muted">{dead.map((g) => `Группа ${groupName(g)}: ${g.state === "paused" ? "на паузе" : "бот не может писать"}`).join(". ")}.</p>}
      </>}
      {done && <p className="small" role="status">{done}</p>}
      {error && <div className="err" role="alert">{error}</div>}
      {data && <p className="xs muted">Данных Google здесь нет: клиент видит их только в своем кабинете, в «Аналитике».</p>}
      {data && items.length === 0 && <div className="row"><button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button></div>}
      {error && !data && <div className="row"><button type="button" className="btn sm" onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Повторить</button></div>}
    </section>
  );
}
