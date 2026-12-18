import { useState, type FormEvent } from "react";
import { passwordErrorText } from "../errors";
import { ApiRequestError } from "../api/types";
import { Banner } from "../ui/kit";
import { PasswordInput } from "./PasswordInput";
import { useCountdown } from "./useCountdown";

const EMAIL_RE = /^[^\s@]+@[^\s@]+$/;

interface Props {
  /** Перед отправкой: false = не отправлять (нет согласия). */
  beforeStart?: () => boolean;
  onLogin: (email: string, password: string) => Promise<void>;
  /** «Забыли пароль?»: переход ко входу по коду с тем же адресом. */
  onForgot: (email: string) => void;
}

/** Вход по почте и паролю (Issue #889). Ошибка одна для неверной почты и неверного пароля: сервер их не различает. */
export function PasswordLoginForm({ beforeStart, onLogin, onForgot }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [left, startCountdown] = useCountdown();

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy || left > 0) return;
    if (beforeStart && !beforeStart()) return;
    const addr = email.trim();
    if (!EMAIL_RE.test(addr)) {
      setError(passwordErrorText(new ApiRequestError("bad_email", 422)));
      return;
    }
    if (!password) {
      setError("Введите пароль.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onLogin(addr, password);
    } catch (err) {
      setError(passwordErrorText(err));
      setPassword("");
      if (err instanceof ApiRequestError && err.code === "rate_limited" && err.data.retry_after !== undefined) startCountdown(err.data.retry_after);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={(e) => void submit(e)} noValidate>
      <div className="field">
        <label htmlFor="pw-email">Почта</label>
        <input id="pw-email" className="input" type="email" inputMode="email" autoComplete="username" placeholder="name@company.ru" value={email} onChange={(e) => setEmail(e.target.value)} />
      </div>
      <PasswordInput id="pw-password" label="Пароль" value={password} onChange={setPassword} autoComplete="current-password" />
      {error && <Banner kind="crit">{error}</Banner>}
      <button className="btn primary" type="submit" disabled={busy || left > 0}>
        {busy ? "Входим…" : "Войти"}
      </button>
      <button className="btn ghost sm" type="button" onClick={() => onForgot(email.trim())} disabled={busy}>
        Забыли пароль? Войти по коду из письма
      </button>
    </form>
  );
}
