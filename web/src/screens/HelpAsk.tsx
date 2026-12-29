import { type FormEvent, type ReactNode, useId, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { useMe } from "../auth/session";
import { SUPPORT_EMAIL } from "../config";
import { errorText } from "../errors";
import type { TopicId } from "../help";
import { lastErrorAt } from "../lastError";
import { isTeam } from "../roles";
import { Banner } from "../ui/kit";

const ERRORS: Record<string, string> = {
  help_unavailable: `Отсюда отправить сейчас не получилось. Наша почта: ${SUPPORT_EMAIL}.`,
  rate_limited: `Мы уже получили от вас несколько обращений и ответим на них. Наша почта: ${SUPPORT_EMAIL}.`,
  help_busy: "Предыдущее сообщение еще отправляется. Подождите 10 секунд и нажмите «Отправить» снова.",
  network: "Связь прервалась, и мы не знаем, дошло ли сообщение. Текст остался в поле: отправьте его еще раз, повтор не помешает.",
};
const said = (e: unknown) => (e instanceof ApiRequestError && Object.hasOwn(ERRORS, e.code) ? ERRORS[e.code] : errorText(e));

/** Письмо из почты клиента: запасной путь, когда отсюда не отправилось. */
export const WriteByMail = () => (
  <a className="btn" href={`mailto:${SUPPORT_EMAIL}`}>
    Написать на {SUPPORT_EMAIL}
  </a>
);

/**
 * «Написать нам» (Issue #560): клиент пишет своими словами, шаг и код последнего отказа прикладываем сами, в ответ номер.
 * Обращение приходит команде письмом, отвечают клиенту на его почту.
 * place: страница, о которой обращение (placeOf). Не отправилось: текст остается, рядом другой способ (fallback).
 */
export function HelpForm({ topic, place, fallback = () => <WriteByMail /> }: { topic: TopicId; place: string; fallback?: (note: string) => ReactNode }) {
  const api = useApi();
  const me = useMe();
  const id = useId();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [number, setNumber] = useState<number | null>(null);
  const email = me.user.email ?? me.user.yandex_email;

  async function send(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (!note.trim()) {
      setError("Напишите в двух словах, что не получается.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      setNumber((await api.sendHelp({ step: topic, code: lastErrorAt(place), note })).number);
      setNote("");
    } catch (x) {
      setError(said(x));
    } finally {
      setBusy(false);
    }
  }

  // форма с кнопкой исчезла: фокус на ответ, чтобы его прочла и программа чтения с экрана
  if (number !== null)
    return (
      <div className="stack" role="status">
        <p tabIndex={-1} ref={(p) => p?.focus()}>
          <b>Обращение № {number} получено.</b> Ответим в течение рабочего дня{email ? <> на {email}</> : null}.
        </p>
        <div>
          <button type="button" className="btn sm" onClick={() => setNumber(null)}>Написать еще</button>
        </div>
      </div>
    );
  return (
    <form className="stack" onSubmit={(e) => void send(e)} noValidate>
      <div className="field">
        <label htmlFor={id}>Что не получается</label>
        <textarea id={id} className="input" rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} aria-describedby={`${id}-hint`} placeholder="Своими словами: что вы делали и что увидели" />
        <p className="xs muted" id={`${id}-hint`}>
          {email ? "" : "Почты в вашем аккаунте нет: допишите, как с вами связаться. "}
          Пароли и коды не пишите, они нам не нужны. На каком вы шаге, мы увидим сами.
        </p>
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary" disabled={busy}>{busy ? "Отправляем…" : "Отправить"}</button>
      </div>
      {error && note.trim() && fallback(note)}
    </form>
  );
}

/** Строка под шагом подключения. Команде она не нужна: обращение пришло бы ей самой. */
export function HelpAsk({ topic, place }: { topic: TopicId; place: string }) {
  const me = useMe();
  const [open, setOpen] = useState(false);
  if (isTeam(me) || me.view_only) return null;
  return (
    <section className="card stack" aria-label="Написать нам">
      <div className="row-between">
        <b>Не получается? Подскажем</b>
        <button type="button" className="btn sm" aria-expanded={open} onClick={() => setOpen((v) => !v)}>Написать нам</button>
      </div>
      {open && <HelpForm topic={topic} place={place} />}
    </section>
  );
}
