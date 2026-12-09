import { useState } from "react";
import { PASSWORD_HINT } from "./password";

interface Props {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  autoComplete: "current-password" | "new-password";
  /** Подсказка «От 8 символов» под полем (для нового пароля). */
  hint?: boolean;
  autoFocus?: boolean;
}

/** Поле пароля с кнопкой «Показать». */
export function PasswordField({ id, label, value, onChange, autoComplete, hint, autoFocus }: Props) {
  const [shown, setShown] = useState(false);
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="row" style={{ gap: 8, flexWrap: "nowrap" }}>
        <input
          id={id}
          className="input"
          style={{ flex: 1, minWidth: 0 }}
          type={shown ? "text" : "password"}
          autoComplete={autoComplete}
          autoCapitalize="none"
          spellCheck={false}
          maxLength={128}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-describedby={hint ? `${id}-hint` : undefined}
          autoFocus={autoFocus}
        />
        <button className="btn ghost sm" type="button" onClick={() => setShown((v) => !v)} aria-pressed={shown} aria-label={shown ? "Скрыть пароль" : "Показать пароль"}>
          {shown ? "Скрыть" : "Показать"}
        </button>
      </div>
      {hint && (
        <span id={`${id}-hint`} className="xs faint">
          {PASSWORD_HINT}
        </span>
      )}
    </div>
  );
}
