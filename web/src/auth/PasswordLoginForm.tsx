import { useState, type FormEvent, type ReactNode } from "react";
import { emailErrorText } from "../errors";
import { ApiRequestError } from "../api/types";
import { Banner } from "../ui/kit";
import { PasswordField } from "./PasswordField";

const EMAIL_RE = /^[^\s@]+@[^\s@]+$/;

interface Props {
  idp: string;
  /** Перед отправкой: false = не отправлять (например, нет согласия). */
  beforeStart: () => boolean;
  /** Вход по паре почта и пароль; бросает ошибку, если пара не принята. */
  onLogin: (email: string, password: string) => Promise<void>;
  children?: ReactNode;
}

/** Вход по почте и паролю: одна форма, один запрос. */
export function PasswordLoginForm({ idp, beforeStart, onLogin, children }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (!beforeStart()) return;
    const addr = email.trim();
    if (!EMAIL_RE.test(addr)) {
      setError(emailErrorText(new ApiRequestError("bad_email", 422)));
      return;
    }
    if (password === "") {
      setError("Введите пароль.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onLogin(addr, password);
    } catch (err) {
      setError(emailErrorText(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={(e) => void submit(e)} noValidate>
      <div className="field">
        <label htmlFor={`${idp}-email`}>Почта</label>
        <input id={`${idp}-email`} className="input" type="email" inputMode="email" autoComplete="email" placeholder="name@company.ru" value={email} onChange={(e) => setEmail(e.target.value)} />
      </div>
      <PasswordField id={`${idp}-password`} label="Пароль" value={password} onChange={setPassword} autoComplete="current-password" />
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary" type="submit" disabled={busy}>
          {busy ? "Входим…" : "Войти"}
        </button>
      </div>
      {children}
    </form>
  );
}
