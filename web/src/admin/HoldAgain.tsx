import { useState, type FormEvent } from "react";
import { HOLD_AFTER, HOLD_CONFIRM, HOLD_NOT_CONFIRMED, windowStart } from "./holdModel";
import { ActionError } from "./Totp";

/**
 * Включение запрета отправки человеком после восстановления базы (Issue #2176): время копии, отметка, кнопка.
 * lead: почему это нужно здесь; held: запрет уже действует, включение начинает его заново.
 * onHold возвращает текст отказа или null, когда запрет включен.
 */
export function HoldAgain({ lead, held, busy, onHold }: { lead: string; held: boolean; busy: boolean; onHold: (windowFrom: string) => Promise<string | null> }) {
  const [open, setOpen] = useState(false);
  const [when, setWhen] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = held ? "Включить запрет заново" : "Включить запрет";
  const close = () => { setOpen(false); setWhen(""); setConfirmed(false); setError(null); };

  async function submit(ev: FormEvent) {
    ev.preventDefault();
    if (busy || saving) return;
    const start = windowStart(when, Date.now());
    const wrong = start.error ?? (confirmed ? null : HOLD_NOT_CONFIRMED);
    setError(wrong);
    if (wrong || !start.iso) return;
    setSaving(true);
    const refused = await onHold(start.iso);
    setSaving(false);
    if (refused) setError(refused);
    else close();
  }

  return (
    <div className="stack">
      <p>{lead}</p>
      {!open ? <div className="row"><button type="button" className="btn sm" disabled={busy} onClick={() => setOpen(true)}>{name}</button></div> : (
        <>
          <form className="stack" aria-label={name} onSubmit={(e) => void submit(e)} noValidate>
            <p>{HOLD_AFTER}{held && " Загрузку статей придется повторить: прежняя не засчитается."}</p>
            <div className="field">
              <label htmlFor="hold-from">Время копии или снимка, по Москве</label>
              <input id="hold-from" type="datetime-local" className="input" style={{ maxWidth: 260 }} autoFocus value={when} disabled={saving} onChange={(e) => setWhen(e.target.value)} aria-describedby="hold-from-hint" />
              <span id="hold-from-hint" className="hint">В имени копии время по Гринвичу, прибавьте 3 часа: db-20270102T020000Z это 02.01.2027, 05:00. Не знаете точно, поставьте раньше: под вопрос попадет больше постов, это безопасно.</span>
            </div>
            <label className="check-row">
              <input type="checkbox" checked={confirmed} disabled={saving} onChange={(e) => setConfirmed(e.target.checked)} />
              <span>{HOLD_CONFIRM}</span>
            </label>
            <div className="row">
              <button type="submit" className="btn danger" disabled={busy || saving}>{saving ? "Включаем…" : name}</button>
              <button type="button" className="btn ghost" disabled={saving} onClick={close}>Отмена</button>
            </div>
          </form>
          {/* вне формы: у поля кода своя форма, ее отправка включила бы запрет без нажатия кнопки */}
          <ActionError error={error} onReauthDone={() => setError(null)} />
        </>
      )}
    </div>
  );
}
