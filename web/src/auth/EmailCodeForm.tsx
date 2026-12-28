import { useState, type FormEvent, type ReactNode } from "react";
import { emailErrorText } from "../errors";
import type { EmailCodeSent } from "../api/types";
import { ApiRequestError } from "../api/types";
import { Banner } from "../ui/kit";
import { useCountdown } from "./useCountdown";

const EMAIL_RE = /^[^\s@]+@[^\s@]+$/;

interface Props {
  /** Префикс id полей: на одном экране форм бывает две. */
  idp: string;
  startLabel: string;
  submitLabel: string;
  /** Запрос кода на почту. */
  onStart: (email: string) => Promise<EmailCodeSent>;
  /** Проверка кода; бросает ошибку, если код не принят. */
  onVerify: (code: string) => Promise<void>;
  /** Перед отправкой адреса: false = не отправлять (например, нет согласия). */
  beforeStart?: () => boolean;
  /** Вход: сервер отвечает одинаково для любого адреса, а письмо уходит не всегда (закрытая регистрация, отключенный
   * аккаунт). Тогда пишем «если можно войти», а не «отправили». */
  maybeSent?: boolean;
  /** Кнопка «Отмена» (в настройках форма закрывается). */
  onCancel?: () => void;
  /** В кабинете есть Google: при отказе слияния аккаунтов подсказать «сначала отключите Google». */
  googleHint?: boolean;
  /** Адрес, уже введенный на другом шаге (переход «Забыли пароль?»). */
  initialEmail?: string;
  /** Подсказка под шагом кода: до запроса кода она не нужна. */
  children?: ReactNode;
}

/** Два шага: адрес почты, затем код из письма. Общая для экрана входа и настроек. */
export function EmailCodeForm({ idp, startLabel, submitLabel, onStart, onVerify, beforeStart, maybeSent, onCancel, googleHint, initialEmail, children }: Props) {
  const [step, setStep] = useState<"email" | "code">("email");
  const [email, setEmail] = useState(initialEmail ?? "");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [left, startCountdown] = useCountdown();
  const [minutes, setMinutes] = useState(15);

  async function send(e?: FormEvent) {
    e?.preventDefault();
    if (busy) return;
    const addr = email.trim();
    if (beforeStart && !beforeStart()) return;
    if (!EMAIL_RE.test(addr)) {
      setError(emailErrorText(new ApiRequestError("bad_email", 422)));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await onStart(addr);
      setEmail(addr);
      setCode("");
      setStep("code");
      setMinutes(Math.max(1, Math.round(r.expires_in / 60)));
      startCountdown(r.resend_after);
    } catch (err) {
      setError(emailErrorText(err, { googleHint }));
      if (err instanceof ApiRequestError && err.code === "rate_limited" && err.data.retry_after !== undefined) startCountdown(err.data.retry_after);
    } finally {
      setBusy(false);
    }
  }

  async function verify(e: FormEvent) {
    e.preventDefault();
    if (busy || code.length !== 6) return;
    setBusy(true);
    setError(null);
    try {
      await onVerify(code);
    } catch (err) {
      setError(emailErrorText(err, { googleHint }));
      if (!(err instanceof ApiRequestError && err.code === "offer_required")) setCode(""); // верный код еще действует
    } finally {
      setBusy(false);
    }
  }

  function changeEmail() {
    setStep("email");
    setCode("");
    setError(null);
    startCountdown(0);
  }

  if (step === "email") {
    return (
      <form className="stack" onSubmit={(e) => void send(e)} noValidate>
        <div className="field">
          <label htmlFor={`${idp}-email`}>Почта</label>
          <input id={`${idp}-email`} className="input" type="email" inputMode="email" autoComplete="email" placeholder="name@company.ru" value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        {error && <Banner kind="crit">{error}</Banner>}
        <div className="row">
          <button className="btn primary" type="submit" disabled={busy}>
            {busy ? "Отправляем…" : startLabel}
          </button>
          {onCancel && (
            <button className="btn ghost" type="button" onClick={onCancel} disabled={busy}>
              Отмена
            </button>
          )}
        </div>
      </form>
    );
  }
  return (
    <form className="stack" onSubmit={(e) => void verify(e)} noValidate>
      <p className="small muted" role="status">
        {maybeSent ? (
          <>
            Если по адресу <b>{email}</b> можно войти, код придет в течение пары минут. Он действует {minutes} мин.
          </>
        ) : (
          <>
            Отправили код на <b>{email}</b>. Он действует {minutes} мин.
          </>
        )}
      </p>
      <div className="field">
        <label htmlFor={`${idp}-code`}>Код из письма</label>
        <input
          id={`${idp}-code`}
          className="input mono"
          inputMode="numeric"
          autoComplete="one-time-code"
          pattern="[0-9]*"
          maxLength={6}
          placeholder="6 цифр"
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
          autoFocus
        />
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary" type="submit" disabled={busy || code.length !== 6}>
          {busy ? "Проверяем…" : submitLabel}
        </button>
        {onCancel && (
          <button className="btn ghost" type="button" onClick={onCancel} disabled={busy}>
            Отмена
          </button>
        )}
      </div>
      <div className="row small" style={{ gap: 16 }}>
        <button className="btn ghost sm" type="button" onClick={changeEmail} disabled={busy}>
          Изменить почту
        </button>
        <button className="btn ghost sm" type="button" onClick={() => void send()} disabled={busy || left > 0}>
          {left > 0 ? `Отправить код еще раз (через ${left} с)` : "Отправить код еще раз"}
        </button>
      </div>
      {children}
    </form>
  );
}
