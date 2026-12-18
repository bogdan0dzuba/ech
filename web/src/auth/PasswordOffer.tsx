import { useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { passwordErrorText } from "../errors";
import { Banner } from "../ui/kit";
import { PASSWORD_HINT, PASSWORD_MIN, PasswordInput } from "./PasswordInput";

interface Props {
  /** reset: человек пришел по «Забыли пароль?»; new: аккаунт только что создан. */
  reason: "new" | "reset";
  onDone: () => void;
}

/** Шаг после входа по коду (Issue #889): предложить пароль, чтобы в следующий раз входить без письма. Необязателен. */
export function PasswordOffer({ reason, onDone }: Props) {
  const api = useApi();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    if (password.length < PASSWORD_MIN) {
      setError(`Нужно не меньше ${PASSWORD_MIN} знаков.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.setPassword(password);
      onDone();
    } catch (err) {
      setError(passwordErrorText(err));
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={(e) => void save(e)} noValidate>
      <div className="stack" style={{ gap: 8 }}>
        <h1>{reason === "reset" ? "Новый пароль" : "Почта подтверждена"}</h1>
        <p className="muted">
          {reason === "reset"
            ? "Вы вошли по коду из письма. Задайте новый пароль: прежний перестанет действовать, другие устройства выйдут из кабинета."
            : "Задайте пароль, чтобы в следующий раз входить без письма. Это по желанию: можно пропустить и задать позже в настройках."}
        </p>
      </div>
      <PasswordInput id="offer-password" label="Новый пароль" value={password} onChange={setPassword} autoComplete="new-password" describedBy="offer-hint" autoFocus />
      <p id="offer-hint" className="xs faint">{PASSWORD_HINT}</p>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary" type="submit" disabled={busy}>
          {busy ? "Сохраняем…" : "Сохранить пароль"}
        </button>
        <button className="btn ghost" type="button" onClick={onDone} disabled={busy}>
          {reason === "reset" ? "Не сейчас" : "Пропустить"}
        </button>
      </div>
    </form>
  );
}
