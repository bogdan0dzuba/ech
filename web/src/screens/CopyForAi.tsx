import { useState, type ReactNode } from "react";
import { toast } from "../ui/kit";

/**
 * Блок «Скопировать для ИИ»: одна кнопка копирует готовое задание для ИИ-ассистента или помощника. Текст виден целиком
 * по раскрытию: человек видит, что именно отдает. Буфер недоступен: раскрываем текст и просим выделить вручную.
 * В текст попадает только то, что уже показано на экране (имена и значения записей, код подтверждения), без паролей и ключей.
 */
export function CopyForAi({ text, children }: { text: string; children?: ReactNode }) {
  const [open, setOpen] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      toast("Задание скопировано: вставьте его в чат с ИИ-ассистентом или отправьте помощнику");
    } catch {
      setOpen(true);
      toast("Не удалось скопировать: текст открыт ниже, выделите его вручную");
    }
  }
  return (
    <div className="ai-task" data-ai-task>
      <div className="ai-task-head">
        <div className="stack" style={{ gap: 4, minWidth: 0 }}>
          <b>Поручить ИИ или помощнику</b>
          <span className="small muted">{children ?? "Готовое задание с точными значениями: вставьте его в чат с ИИ-ассистентом или отправьте тому, кто ведет ваш сайт. Пароли и ключи в нем не нужны."}</span>
        </div>
        <button type="button" className="btn primary" onClick={() => void copy()}>
          Скопировать для ИИ
        </button>
      </div>
      <details open={open} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
        <summary className="small">Показать текст задания</summary>
        <pre className="ai-task-text mono small">{text}</pre>
      </details>
    </div>
  );
}
