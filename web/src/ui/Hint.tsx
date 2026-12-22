import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";

/**
 * Подсказка «?» рядом с названием: методика расчета и сложные определения уходят сюда, а не в текст экрана (Issue 865).
 * Открывается нажатием (телефон) и наведением (компьютер), закрывается Esc и нажатием мимо.
 */
export function Hint({ children, label = "Как считаем" }: { children: ReactNode; label?: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const ref = useRef<HTMLSpanElement>(null);
  const hovered = useRef(false);
  const pop = useRef<HTMLSpanElement>(null);
  // подсказка по центру кнопки, но целиком на экране. Мерим ее у левого края: у правого телефон на миг расширил бы
  // страницу, и она прокрутилась бы под пальцем
  useLayoutEffect(() => {
    const el = pop.current, host = ref.current;
    if (!open || !el || !host) return;
    el.style.display = "none";
    const at = host.getBoundingClientRect();
    const place = (x: number) => { el.style.marginLeft = `${x - at.left}px`; };
    el.style.left = "0";
    el.style.transform = "none";
    place(8);
    el.style.display = "";
    const w = el.offsetWidth;
    place(Math.max(8, Math.min(at.left + at.width / 2 - w / 2, document.documentElement.clientWidth - 8 - w)));
  }, [open]);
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
    // наведение открывает только мышью: касание шлет и mouseenter, и click, и подсказка тут же закрывалась бы (PR 878)
    <span
      className="hint"
      ref={ref}
      onPointerEnter={(e) => {
        if (e.pointerType !== "mouse") return;
        hovered.current = true;
        setOpen(true);
      }}
      onPointerLeave={(e) => {
        if (e.pointerType !== "mouse") return;
        hovered.current = false;
        setOpen(false);
      }}
    >
      {/* нажатие после наведения мышью оставляет подсказку открытой; касание и клавиатура переключают */}
      <button type="button" className="hint-btn" aria-label={label} aria-expanded={open} aria-describedby={open ? id : undefined} onClick={() => setOpen((v) => (hovered.current ? true : !v))}>
        ?
      </button>
      {open && (
        <span role="tooltip" ref={pop} id={id} className="hint-pop">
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
