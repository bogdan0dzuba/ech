import { useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { emailErrorText } from "../errors";
import { Banner } from "../ui/kit";
import { isWeakPassword } from "./password";
import { PasswordField } from "./PasswordField";
import { useSession } from "./session";

interface Props {
  hasPassword: boolean;
  email: string | null;
}

/** Строка «Пароль» в настройках: задать или сменить. Показывать только при methods.password = true. */
export function PasswordSettings({ hasPassword, email }: Props) {
  const api = useApi();
  const { refresh, logout } = useSession();
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const [done, setDone] = useState(false);

  function close() {
    setOpen(false);
    setCurrent("");
    setNext("");
    setError(null);
    setReauth(false);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (hasPassword && current === "") {
      setError("Введите текущий пароль.");
      return;
    }
    if (isWeakPassword(next, email)) {
      setError(emailErrorText(new ApiRequestError("weak_password", 422)));
      return;
    }
    setBusy(true);
    setError(null);
    setReauth(false);
    try {
      await api.setPassword(next, hasPassword ? current : undefined);
      close();
      setDone(true);
      await refresh();
    } catch (err) {
      setError(emailErrorText(err));
      setReauth(err instanceof ApiRequestError && err.code === "reauth_required");
      if (err instanceof ApiRequestError && err.code === "bad_current_password") setCurrent("");
    } finally {
      setBusy(false);
    }
  }

  // Новый вход: выходим, дальше кабинет сам ведет на экран входа (Яндекс ID, пароль или код, как у вас было).
  async function relogin() {
    try {
      await logout();
    } catch (err) {
      setError(emailErrorText(err));
    }
  }

  return (
    <>
      <div className="row-between">
        <div>
          <b>Пароль</b>
          <p className="small muted">{!email ? "Сначала привяжите почту" : hasPassword ? "Задан" : "Не задан"}</p>
        </div>
        {email && !open && (
          <button className="btn" onClick={() => { setOpen(true); setDone(false); }}>
            {hasPassword ? "Сменить пароль" : "Задать пароль"}
          </button>
        )}
      </div>
      {done && <Banner kind="info">Пароль сохранен, другие устройства вышли из кабинета.</Banner>}
      {open && email && (
        <form className="stack" onSubmit={(e) => void submit(e)} noValidate aria-label={hasPassword ? "Смена пароля" : "Задание пароля"}>
          {hasPassword && <PasswordField id="acc-pw-current" label="Текущий пароль" value={current} onChange={setCurrent} autoComplete="current-password" autoFocus />}
          <PasswordField id="acc-pw-new" label="Новый пароль" value={next} onChange={setNext} autoComplete="new-password" hint autoFocus={!hasPassword} />
          {error && <Banner kind="crit">{error}</Banner>}
          {reauth && (
            <div className="row">
              <button className="btn" type="button" onClick={() => void relogin()}>
                Выйти и войти заново
              </button>
            </div>
          )}
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy}>
              {busy ? "Сохраняем…" : "Сохранить пароль"}
            </button>
            <button className="btn ghost" type="button" onClick={close} disabled={busy}>
              Отмена
            </button>
          </div>
        </form>
      )}
    </>
  );
}
