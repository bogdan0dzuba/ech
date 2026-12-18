import { useState } from "react";
import "../styles/password.css";

interface Props {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  /** new-password: новый пароль (менеджер паролей предложит сгенерировать), current-password: вход и текущий. */
  autoComplete: "new-password" | "current-password";
  describedBy?: string;
  autoFocus?: boolean;
}

/** Поле пароля с кнопкой «Показать» (Issue #889). Скрытый по умолчанию; состояние кнопки читается экранным диктором. */
export function PasswordInput({ id, label, value, onChange, autoComplete, describedBy, autoFocus }: Props) {
  const [shown, setShown] = useState(false);
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="pw-field">
        <input
          id={id}
          className="input"
          type={shown ? "text" : "password"}
          autoComplete={autoComplete}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          maxLength={512}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-describedby={describedBy}
          autoFocus={autoFocus}
        />
        <button
          type="button"
          className="btn ghost pw-toggle"
          aria-pressed={shown}
          aria-controls={id}
          aria-label={shown ? `Скрыть ${label.toLowerCase()}` : `Показать ${label.toLowerCase()}`}
          onClick={() => setShown(!shown)}
        >
          {shown ? "Скрыть" : "Показать"}
        </button>
      </div>
    </div>
  );
}

export const PASSWORD_MIN = 10;
export const PASSWORD_HINT = "Не короче 10 знаков. Удобнее всего фраза из нескольких слов. Пароль не обязателен: войти всегда можно по коду из письма.";
