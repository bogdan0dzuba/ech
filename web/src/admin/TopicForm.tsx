import { useId, useState } from "react";

/** Ссылка на тему подключенной группы Telegram: приходы на счет и оповещения команды. */
export default function TopicForm({ topic, busy, note, onSave, onCancel }: {
  topic: number | null;
  busy: boolean;
  note?: string;
  /** Пустая строка: общий чат группы. */
  onSave: (link: string) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const [link, setLink] = useState("");
  return (
    <form className="stack" aria-label="Тема группы" onSubmit={(e) => { e.preventDefault(); if (link.trim()) onSave(link.trim()); }}>
      <div className="field">
        <label htmlFor={id}>Ссылка на тему</label>
        <input id={id} className="input" type="text" inputMode="url" autoComplete="off" spellCheck={false} maxLength={300}
          placeholder="https://t.me/c/1234567890/77" value={link} disabled={busy} onChange={(e) => setLink(e.target.value)} aria-describedby={`${id}-h`} />
        <span id={`${id}-h`} className="hint">В Telegram откройте меню темы, «Копировать ссылку». Бот напишет в тему сообщение для проверки.{note && ` ${note}`}</span>
      </div>
      <div className="row">
        <button type="submit" className="btn admin sm" disabled={busy || !link.trim()}>Сохранить тему</button>
        {topic !== null && <button type="button" className="btn sm" disabled={busy} onClick={() => onSave("")}>Писать в общий чат</button>}
        <button type="button" className="btn ghost sm" disabled={busy} onClick={onCancel}>Отмена</button>
      </div>
    </form>
  );
}
