import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteReport as Report, type SiteReportChat } from "../api/types";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { saveBlob } from "../saveBlob";
import { fmtDate } from "../ui/kit";
import { siteHost } from "./siteSearch";

const WAITING: Record<string, string> = {
  no_sources: "Отчет появится после первой полной недели с данными Яндекса.",
  waiting: "Отчет за прошлую неделю еще собирается, обычно он готов в среду.",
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
  not_found: "Этого чата уже нет. Откройте отчет заново.",
};
const SENT: Record<string, string> = { sent: "Отправлен", unknown: "Отправка не подтверждена, проверьте чат", pending: "В очереди", sending: "Отправляется" };
/** Точно не дошло: можно отправить снова. */
const FAILED = ["cancelled", "failed", "skipped"];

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
export function SiteReport({ projectId, host, owner, onSetup, onClose }: { projectId: string; host: string; owner: boolean; onSetup: () => void; onClose: () => void }) {
  const api = useApi();
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    api.siteReport(projectId).then((r) => { if (active) { setReport(r); } })
      .catch((e: unknown) => { if (active) setError(reportError(e)); });
    return () => { active = false; };
  }, [api, projectId, attempt]);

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

  return (
    <section className="site-report stack" aria-label={`Отчет ${host}`}>
      {!report && !error && <p role="status">Загружаем отчет…</p>}
      {report && !week && <p>{WAITING[report.waiting ?? ""] ?? "Отчета с числами пока нет."}</p>}
      {report && week && <>
        <h4>Неделя {fmtDate(week)} - {fmtDate(report.week_end)}</h4>
        {site !== readable(host) && <p className="small">Числа прежнего адреса: {site}</p>}
        <ul className="site-report-lines">{report.lines.slice(1).filter((l) => !l.startsWith("Сайт: ")).map((l) => <li key={l}>{l}</li>)}</ul>
      </>}
      {report && week && report.chats.map((c) => (
        <div className="site-report-chat" key={c.id}>
          <span>{reportChatTitle(c)}<small>{c.sent === "cancelled" ? "Прошлая отправка отменена. " : c.sent && FAILED.includes(c.sent) ? "Прошлая отправка не удалась. " : ""}{c.weekly ? "отчет приходит сам каждую неделю" : "после отправки отчет будет приходить сам каждую неделю, числа увидят все участники чата; отключить можно в «Уведомлениях» сайта, команда /stop в чате остановит все сообщения бота"}</small></span>
          {c.sent && !FAILED.includes(c.sent) ? <span className="small muted">{SENT[c.sent] ?? "Нет данных об отправке"}</span>
            : c.state === "active" ? <button type="button" className="btn sm" disabled={busy || !report.bot} onClick={() => void send(c, week)}>Отправить в Telegram</button>
              : <span className="small muted">{c.state === "paused" ? "На паузе" : "Бот не может писать"}</span>}
        </div>
      ))}
      {report && week && !report.bot && report.chats.length > 0 && <p className="small muted">{ERRORS.bot_not_configured}</p>}
      <div className="row">
        {week && <button type="button" className="btn sm" disabled={busy} onClick={() => void act(async () => saveBlob(await api.siteReportPdf(projectId, week), `${site} ${week}.pdf`))}>Скачать PDF</button>}
        {report && owner && <button type="button" className="btn ghost sm" onClick={onSetup}>{report.chats.length ? "Чаты сайта" : "Подключить чат Telegram"}</button>}
        <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>
      {done && <p className="small" role="status">{done}</p>}
      {error && <div className="err" role="alert">{error}</div>}
    </section>
  );
}
