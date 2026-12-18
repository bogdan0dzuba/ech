import { useEffect, useId, useRef, useState, type ReactNode } from "react";

/**
 * Подсказка «?» рядом с названием: методика расчета и сложные определения уходят сюда, а не в текст экрана (Issue 865).
 * Открывается нажатием (телефон) и наведением (компьютер), закрывается Esc и нажатием мимо.
 */
export function Hint({ children, label = "Как считаем" }: { children: ReactNode; label?: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const off = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("keydown", off);
    document.addEventListener("pointerdown", off);
    return () => {
      document.removeEventListener("keydown", off);
      document.removeEventListener("pointerdown", off);
    };
  }, [open]);
  return (
    <span className="hint" ref={ref} onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      <button type="button" className="hint-btn" aria-label={label} aria-expanded={open} aria-describedby={open ? id : undefined} onClick={() => setOpen((v) => !v)}>
        ?
      </button>
      {open && (
        <span role="tooltip" id={id} className="hint-pop">
          {children}
        </span>
      )}
    </span>
  );
}

/** Плоская секция экрана: рамка вместо серой карточки, заголовок и правая часть в одну строку. */
export function Section({ title, aside, children, label, className, flush }: { title?: ReactNode; aside?: ReactNode; children: ReactNode; label?: string; className?: string; flush?: boolean }) {
  return (
    <section className={`sec${flush ? " sec-flush" : ""}${className ? ` ${className}` : ""}`} aria-label={label ?? (typeof title === "string" ? title : undefined)}>
      {(title || aside) && (
        <div className="sec-head">
          {title ? <h2 className="sec-title">{title}</h2> : <span />}
          {aside ? <div className="sec-aside">{aside}</div> : null}
        </div>
      )}
      {children}
    </section>
  );
}
