import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { MailNotify } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner, isSeat, readOnly } from "../roles";
import { toast } from "../ui/kit";

/**
 * Вопрос о письмах на первом экране кабинета (слова Кати 29.12.2026: согласие спрашиваем при регистрации). Один ответ дает
 * или не дает оба согласия, на письма о действии и об отчете; сервер помнит и отказ, второй раз не спрашиваем
 * (docs/EMAIL.md). Задаем, только когда сервер шлет оба вида писем: слова вопроса обещают и отчет.
 * Меняете слова: это текст согласия, его утверждает Катя.
 */
export function MailQuestion() {
  const me = useMe();
  const api = useApi();
  const [mail, setMail] = useState<MailNotify | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const mine = me.platform_role === "client" && (isOwner(me) || isSeat(me)) && !readOnly(me) && Boolean(me.user.email);
  useEffect(() => {
    if (!mine) return;
    let alive = true;
    Promise.resolve()
      .then(() => api.getMailNotify()) // сбой: вопроса просто нет, письма можно включить в «Уведомлениях»
      .then((m) => alive && setMail(m))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [api, mine]);
  if (!mine || !mail || !mail.available || !mail.reports || !mail.address || mail.asked !== false) return null;

  async function answer(yes: boolean) {
    setBusy(true);
    setFailed(false);
    try {
      const next = await api.setMailNotify({ on: yes, reports_on: yes });
      setMail({ ...next, asked: true });
      toast(yes ? "Письма включены" : "Писем не будет. Включить их можно в «Уведомлениях»");
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack mail-question" aria-label="Письма на почту">
      <p>Присылать на почту, когда нужно ваше действие и когда готов отчет? Отписаться можно в любом письме.</p>
      <p className="small muted">Письма придут на {mail.address}</p>
      <div className="row">
        <button className="btn primary" type="button" disabled={busy} onClick={() => void answer(true)}>
          Присылать
        </button>
        <button className="btn" type="button" disabled={busy} onClick={() => void answer(false)}>
          Не нужно
        </button>
      </div>
      {failed && <p className="error-text" role="alert">Не сохранилось. Попробуйте еще раз.</p>}
    </section>
  );
}
