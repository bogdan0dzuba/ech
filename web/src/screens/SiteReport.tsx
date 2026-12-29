import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type ReportGroupLink, type SiteReport as Report, type SiteReportChat } from "../api/types";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { saveBlob } from "../saveBlob";
import { fmtDate } from "../ui/kit";
import { type ChannelState, useChannelState } from "./channelState";
import { siteHost } from "./siteSearch";
import "./SiteReport.css";

const WAITING: Record<string, string> = {
  no_sources: "Отчет появится после первой полной недели с данными Яндекса.",
  waiting: "Отчет еще собирается.",
  error: "Отчет за прошлую неделю не собрался, мы разбираемся.",
};
const ERRORS: Record<string, string> = {
  already_sent: "Отчет за эту неделю в этот чат уже уходил.",
  already_queued: "Отчет уже в очереди на отправку.",
  chat_paused: "Чат на паузе. Снимите ее в «Уведомлениях» сайта.",
  chat_stopped: "Бот больше не может писать в этот чат. Привяжите его заново в «Уведомлениях».",
  bot_not_configured: "Telegram-бот еще не подключен.",
  service_hold: "Работа по сайту остановлена, отчет не отправляем.",
  report_changed: "Собрался отчет за новую неделю. Посмотрите его и повторите.",
  no_report: "Отчета с числами пока нет.",
  group_busy: "В этой группе уже подключен другой сайт. Для каждого сайта нужна своя группа.",
  chat_moved: "Группа только что изменилась в Telegram. Повторите.",
  rate_limited: "Слишком много ссылок за час. Попробуйте позже.",
  chat_limit: "К сайту уже привязано 5 чатов. Отвяжите лишний.",
  topic_link_bad: "Это не похоже на ссылку темы. Нужна ссылка вида t.me/c/1234567890/77.",
  topic_other_group: "Ссылка ведет в другую группу. Скопируйте ссылку темы из этой группы.",
  topic_not_found: "Такой темы в группе нет. Скопируйте ссылку самой темы, а не сообщения из общего чата.",
  topic_closed: "Эта тема закрыта. Откройте ее в Telegram или выберите другую.",
  topic_refused: "Бот не может писать в эту тему. Проверьте, что он в группе и ему разрешены сообщения.",
  no_topics: "В этой группе темы не включены. Их включает владелец группы в ее настройках в Telegram.",
  too_often: "Повторите через 10 секунд.",
  telegram_unavailable: "Telegram не ответил. Тема не изменилась, посмотрите группу и повторите.",
  not_found: "Этого чата уже нет. Откройте отчет заново.",
};
const SENT: Record<string, string> = { sent: "Отправлен", unknown: "Отправка не подтверждена, проверьте чат", pending: "В очереди", sending: "Отправляется" };
/** Точно не дошло: можно отправить снова. */
const FAILED = ["cancelled", "failed", "skipped"];

const POLL_MS = 4000;
const receives = (c: SiteReportChat) => c.weekly || c.monthly;
const live = (c: SiteReportChat) => receives(c) && c.state === "active";

function reportError(e: unknown): string {
  return (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(ERRORS, e.code) && ERRORS[e.code]) || errorText(e);
}

export function reportChatTitle(c: Pick<SiteReportChat, "type" | "title">): string {
  if (c.type === "private") return "Личный чат с ботом";
  const kind = c.type === "channel" ? "Канал" : "Группа";
  return c.title ? `${kind} «${c.title}»` : kind;
}

const readable = (address: string) => decodeHost(siteHost(address) ?? address);

/** Недельный отчет сайта прямо в списке: вкладка на этот сайт не переключается. */
export function SiteReport({ projectId, host, owner, onSetup, onClose, onChats, onInvite, groupsOnly = false, onState }: { projectId: string; host: string; owner: boolean; onSetup?: () => void; onClose?: () => void; /** Только группы: без файла и других чатов, числа недели свернуты («Подключения», «Все клиенты»). */ groupsOnly?: boolean; onState?: (s: ChannelState) => void; /** Группу подключили или отвязали: строка списка перечитывает сводку. */ onChats?: () => void; /** Ссылку выдали: бота могут добавить и после закрытия отчета. */ onInvite?: () => void }) {
  const api = useApi();
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const onChatsRef = useRef(onChats);
  onChatsRef.current = onChats;
  const [attempt, setAttempt] = useState(0);
  const [invite, setInvite] = useState<ReportGroupLink | null>(null);
  const [topic, setTopic] = useState<{ chat: string; link: string } | null>(null);
  const [leaving, setLeaving] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    api.siteReport(projectId).then((r) => { if (active) { setReport(r); } })
      .catch((e: unknown) => { if (active) setError(reportError(e)); });
    return () => { active = false; };
  }, [api, projectId, attempt]);

  // Бота добавляют в Telegram: кабинет сам узнает, что стало со ссылкой
  useEffect(() => {
    if (!invite) return;
    let active = true, reading = false;
    const timer = setInterval(() => {
      if (reading) return;
      reading = true;
      api.reportGroupState(projectId, invite.id).then((r) => {
        if (!active || r.state === "waiting") return;
        setInvite(null);
        if (r.state === "connected") {
          setDone(`Подключено: ${reportChatTitle(r.chat ?? { type: "group", title: null })}.`);
          setAttempt((n) => n + 1);
          onChatsRef.current?.();
        } else {
          setError(r.state === "refused" ? "Не подключено: группа занята другим сайтом или к сайту уже привязано 5 чатов. Причину бот написал в группе."
            : "Ссылка устарела. Запросите новую.");
        }
      }).catch((e: unknown) => {
        // сбой одного чтения не прерывает ожидание; ссылки больше нет: ждать нечего
        if (active && e instanceof ApiRequestError && (e.status === 404 || e.status === 403)) { setInvite(null); setError(errorText(e)); }
      }).finally(() => { reading = false; });
    }, POLL_MS);
    return () => { active = false; clearInterval(timer); };
  }, [api, projectId, invite]);

  async function act(run: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await run();
    } catch (e) {
      setError(reportError(e));
      if (e instanceof ApiRequestError && e.code === "report_changed") setAttempt((n) => n + 1);
    } finally {
      setBusy(false);
    }
  }

  const week = report?.week_start;
  const expected = report?.waiting === "waiting" ? report.expected : null;
  const chats = report?.chats.filter((c) => !groupsOnly || c.type === "group" || c.type === "supergroup") ?? [];
  const group = chats.find(live) ?? chats.find(receives) ?? (groupsOnly ? chats[0] : undefined);
  // Есть группа, куда бот может писать: кнопка ниже добавит еще одну, прежнюю не снимает
  // Остановленной и заблокированной группе нужно подключение заново: это не «другая»
  const working = chats.filter((c) => (c.type === "group" || c.type === "supergroup") && (c.state === "active" || c.state === "paused"));
  const connected = working.length > 0;
  useChannelState(onState, report && (!group || !receives(group) ? "none" : group.state === "active" || group.state === "paused" ? "active" : "needs_action"), !error, !owner, group ? `${group.title ?? "Группа без названия"}${!receives(group) ? ", отчеты выключены" : group.state === "paused" ? ", на паузе" : ""}` : null, { url: group?.url });
  // Адрес сайта могли сменить после этой недели: числа в отчете тогда о прежнем адресе
  const line = report?.lines.find((l) => l.startsWith("Сайт: "));
  const site = line ? readable(line.slice("Сайт: ".length)) : readable(host);
  const send = (chat: SiteReportChat, seen: string) => act(async () => {
    const r = await api.sendSiteReport(projectId, chat.id, seen);
    // Сразу «В очереди», не дожидаясь перечитывания: иначе кнопка звала бы отправить тот же отчет еще раз (№1206).
    setReport((x) => x && x.week_start === seen ? { ...x, chats: x.chats.map((c) => (c.id === chat.id ? { ...c, sent: "pending" } : c)) } : x);
    setDone(r.now ? "Отчет поставлен в очередь, придет в чат в течение нескольких минут." : "Бот пишет с 10:00 до 20:00 по Москве: отчет придет в ближайшие 10:00.");
    setAttempt((n) => n + 1);
  });

  const sample = (chat: SiteReportChat) => act(async () => {
    const r = await api.sendReportSample(projectId, chat.id);
    setDone(r.now ? "Пример с вымышленными числами придет в чат в течение нескольких минут." : "Бот пишет с 10:00 до 20:00 по Москве: пример придет в ближайшие 10:00.");
  });
  const choose = (chat: SiteReportChat, choice: { weekly: boolean; monthly: boolean }) => act(async () => {
    await api.chooseReports(projectId, chat.id, choice);
    setReport((x) => x && { ...x, chats: x.chats.map((c) => (c.id === chat.id ? { ...c, ...choice } : c)) });
    setAttempt((n) => n + 1);
    onChats?.();
  });

  const toTopic = (chat: SiteReportChat, link: string) => act(async () => {
    const r = await api.chooseReportTopic(projectId, chat.id, link);
    setTopic(null);
    setReport((x) => x && { ...x, chats: x.chats.map((c) => (c.id === chat.id ? { ...c, ...r } : c)) });
    setDone(r.thread_id === null ? "Бот будет писать в общий чат группы." : r.thread_id === chat.thread_id ? "Бот уже пишет в эту тему." : "Тема сохранена, бот написал в нее.");
  });

  const connect = () => act(async () => {
    setInvite(await api.connectReportGroup(projectId));
    onInvite?.();
  });
  const leave = (chat: SiteReportChat) => act(async () => {
    await api.disconnectReportChat(projectId, chat.id);
    setLeaving(null);
    setReport((x) => x && { ...x, chats: x.chats.filter((c) => c.id !== chat.id) });
    setDone(`Отвязано: ${reportChatTitle(chat)}. Бот туда больше не пишет.`);
    onChats?.();
  });

  const period = week && `Неделя ${fmtDate(week)} - ${fmtDate(report.week_end)}`;
  const moved = site !== readable(host) && <p className="small">Числа прежнего адреса: {site}</p>;
  const numbers = <ul className="site-report-lines">{report?.lines.slice(1).filter((l) => !l.startsWith("Сайт: ")).map((l) => <li key={l}>{l}</li>)}</ul>;

  return (
    <section className="site-report stack" aria-label={`${groupsOnly ? "Группа для отчета" : "Отчет"} ${groupsOnly ? readable(host) : host}`}>
      {!report && !error && <p role="status">Загружаем отчет…</p>}
      {report && !week && <p>{expected ? `${expected.first ? "Первый отчет будет" : "Отчет"} за неделю ${fmtDate(expected.week_start)} - ${fmtDate(expected.week_end)}, ожидаем ${fmtDate(expected.ready_on)}.` : WAITING[report.waiting ?? ""] ?? "Отчета с числами пока нет."}</p>}
      {report && week && !groupsOnly && <>
        <h4>{period}</h4>
        {moved}
        {numbers}
      </>}
      {/* Отправляют только то, что можно посмотреть: неделя и прежний адрес видны сразу, числа по нажатию */}
      {report && week && groupsOnly && chats.length > 0 && <>
        <details className="site-report-week"><summary>{period}</summary>{numbers}</details>
        {moved}
      </>}
      {groupsOnly && report && !invite && chats.length === 0 && <p className="small muted">Бот пришлет в группу отчеты за неделю и месяц. Для каждого сайта нужна своя группа.</p>}
      {chats.map((c) => (
        <div className="site-report-chat" key={c.id}>
          <b>{reportChatTitle(c)}</b>
          {owner && c.state === "active" && (c.type === "group" || c.type === "supergroup") && (topic?.chat === c.id
            ? <form className="site-report-topic" onSubmit={(e) => { e.preventDefault(); void toTopic(c, topic.link.trim()); }}>
              <label>Ссылка на тему
                <input className="input" type="text" inputMode="url" autoComplete="off" spellCheck={false} autoFocus maxLength={300} placeholder="https://t.me/c/1234567890/77" value={topic.link} disabled={busy} onChange={(e) => setTopic({ chat: c.id, link: e.target.value })} /></label>
              <small>Где взять: в Telegram нажмите на любое сообщение в нужной теме и скопируйте ссылку на него.</small>
              <span className="row">
                <button type="submit" className="btn sm" disabled={busy || !topic.link.trim()}>Сохранить тему</button>
                {c.thread_id != null && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void toTopic(c, "")}>Писать в общий чат</button>}
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setTopic(null)}>Отмена</button>
              </span>
            </form>
            : <span className="site-report-topic row"><span>{c.thread_id == null ? "Бот пишет в общий чат группы" : `Бот пишет в тему № ${c.thread_id}`}</span>
              <button type="button" className="btn sm" disabled={busy || !report?.bot} onClick={() => setTopic({ chat: c.id, link: "" })}>{c.thread_id == null ? "Указать тему" : "Сменить тему"}</button></span>)}
          {owner && <span className="site-report-kinds">
            <label><input type="checkbox" checked={c.weekly} disabled={busy} onChange={(e) => void choose(c, { weekly: e.target.checked, monthly: c.monthly })} /> Недельный</label>
            <label><input type="checkbox" checked={c.monthly} disabled={busy} onChange={(e) => void choose(c, { weekly: c.weekly, monthly: e.target.checked })} /> Месячный</label>
          </span>}
          <small>{c.sent === "cancelled" ? "Прошлая отправка отменена. " : c.sent && FAILED.includes(c.sent) ? "Прошлая отправка не удалась. " : ""}Отчеты увидят все участники чата{week && !c.weekly ? "; «Отправить» включит и недельный" : ""}</small>
          <span className="row">
            {c.state !== "active" ? <span className="small muted">{c.state === "paused" ? "На паузе" : "Бот не может писать"}</span>
              : !week ? null
                : c.sent && !FAILED.includes(c.sent) ? <span className="small muted">{SENT[c.sent] ?? "Нет данных об отправке"}</span>
                  : <button type="button" className="btn sm" disabled={busy || !report.bot} onClick={() => void send(c, week)}>Отправить в Telegram</button>}
            {owner && c.state === "active" && leaving !== c.id && <button type="button" className="btn ghost sm" disabled={busy || !report?.bot} onClick={() => void sample(c)}>Прислать пример</button>}
            {owner && (leaving === c.id
              ? <><span className="small">Бот перестанет писать в этот чат совсем, вместе со сводками. Только отчеты выключаются галочками выше.</span>
                <button type="button" className="btn danger sm" disabled={busy} onClick={() => void leave(c)}>Да, отвязать</button>
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setLeaving(null)}>Оставить</button></>
              : <button type="button" className="btn ghost sm" disabled={busy} aria-label={`Отвязать: ${reportChatTitle(c)}`} onClick={() => setLeaving(c.id)}>Отвязать</button>)}
          </span>
        </div>
      ))}
      {invite && <div className="site-report-invite">
        <ol>
          <li>Откройте или создайте в Telegram группу, где ведете {readable(host)}.</li>
          <li><a className="btn primary sm" href={invite.link} target="_blank" rel="noreferrer">Добавить бота в группу</a></li>
        </ol>
        {working.some(receives) && <p className="small">Прежняя группа будет получать отчеты, пока вы ее не отвяжете.</p>}
        <p className="small muted" role="status">Ждем бота в группе. Ссылка на один раз, действует 30 минут. Включатся отчеты за неделю и за месяц, их увидят все участники группы.</p>
      </div>}
      {report && !report.bot && owner && <p className="small muted">{ERRORS.bot_not_configured}</p>}
      <div className="row">
        {week && !groupsOnly && <button type="button" className="btn sm" disabled={busy} onClick={() => void act(async () => saveBlob(await api.siteReportPdf(projectId, week), `${site} ${week}.pdf`))}>Скачать PDF</button>}
        {report && owner && !invite && <button type="button" className={`btn sm${groupsOnly ? "" : connected ? " ghost" : " primary"}`} disabled={busy || !report.bot} onClick={() => void connect()}>{connected ? "Подключить другую группу" : "Подключить группу"}</button>}
        {report && owner && onSetup && (!groupsOnly || error || chats.some((c) => c.state !== "active")) && <button type="button" className="btn ghost sm" onClick={onSetup}>Все уведомления</button>}
        {onClose && <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>}
      </div>
      {done && <p className="small" role="status">{done}</p>}
      {error && <div className="err" role="alert">{error}</div>}
      {error && !report && <div className="row"><button type="button" className="btn sm" onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Повторить</button></div>}
    </section>
  );
}
