import { useState, type FormEvent, type ReactNode } from "react";
import { emailErrorText } from "../errors";
import type { EmailCodeSent } from "../api/types";
import { ApiRequestError } from "../api/types";
import { Banner } from "../ui/kit";
import { isWeakPassword } from "./password";
import { PasswordField } from "./PasswordField";
import { useCountdown } from "./useCountdown";

const EMAIL_RE = /^[^\s@]+@[^\s@]+$/;

interface Props {
  /** Префикс id полей: на одном экране форм бывает две. */
  idp: string;
  startLabel: string;
  submitLabel: string;
  /** Запрос кода на почту. С withPassword вторым аргументом приходит пароль, который сервер задаст после верного кода. */
  onStart: (email: string, password?: string) => Promise<EmailCodeSent>;
  /** Поле нового пароля на первом шаге (регистрация и восстановление пароля). */
  withPassword?: boolean;
  /** Подпись поля пароля (по умолчанию «Пароль»). */
  passwordLabel?: string;
  /** Проверка кода; бросает ошибку, если код не принят. */
  onVerify: (code: string) => Promise<void>;
  /** Перед отправкой адреса: false = не отправлять (например, нет согласия). */
  beforeStart?: () => boolean;
  /** Кнопка «Отмена» (в настройках форма закрывается). */
  onCancel?: () => void;
  children?: ReactNode;
}

/** Два шага: адрес почты, затем код из письма. Общая для экрана входа и настроек. */
export function EmailCodeForm({ idp, startLabel, submitLabel, onStart, withPassword, passwordLabel = "Пароль", onVerify, beforeStart, onCancel, children }: Props) {
  const [step, setStep] = useState<"email" | "code">("email");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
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
    if (withPassword && isWeakPassword(password, addr)) {
      setError(emailErrorText(new ApiRequestError("weak_password", 422)));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await (withPassword ? onStart(addr, password) : onStart(addr));
      setEmail(addr);
      setCode("");
      setStep("code");
      setMinutes(Math.max(1, Math.round(r.expires_in / 60)));
      startCountdown(r.resend_after);
    } catch (err) {
      setError(emailErrorText(err));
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
      setError(emailErrorText(err));
      setCode("");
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
        {withPassword && <PasswordField id={`${idp}-password`} label={passwordLabel} value={password} onChange={setPassword} autoComplete="new-password" hint />}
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
        {children}
      </form>
    );
  }
  return (
    <form className="stack" onSubmit={(e) => void verify(e)} noValidate>
      <p className="small muted" role="status">
        Отправили код на <b>{email}</b>. Он действует {minutes} мин.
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
