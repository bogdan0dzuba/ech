import { useEffect, useRef, useState } from "react";

/**
 * Вкладки с горизонтальной прокруткой (Issue 865, мобильная версия): если вкладки не помещаются, по краям видны
 * затухание и кнопки-стрелки, чтобы было ясно, что есть скрытые вкладки; выбранная вкладка сама прокручивается в вид.
 */
export interface TabItem<T extends string> {
  id: T;
  label: string;
  /** Точка у вкладки и ее смысл словами для чтения с экрана. */
  mark?: string;
}

export function ScrollTabs<T extends string>({ items, value, onChange, label, idPrefix, controls }: { items: TabItem<T>[]; value: T; onChange: (v: T) => void; label: string; idPrefix: string; controls?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [edge, setEdge] = useState({ left: false, right: false });

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setEdge({ left: el.scrollLeft > 2, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 2 });
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    return () => {
      el.removeEventListener("scroll", measure);
      ro?.disconnect();
    };
  }, [items.length]);

  useEffect(() => {
    const el = ref.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    el?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [value]);

  const nudge = (dir: 1 | -1) => ref.current?.scrollBy?.({ left: dir * Math.max(120, (ref.current?.clientWidth ?? 0) * 0.6), behavior: "smooth" });

  return (
    <div className="stabs" data-left={edge.left} data-right={edge.right}>
      {edge.left && (
        <button type="button" className="stabs-arrow l" aria-label="Прокрутить вкладки влево" tabIndex={-1} aria-hidden="true" onClick={() => nudge(-1)}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true"><path d="M15 6l-6 6 6 6" /></svg>
        </button>
      )}
      <div ref={ref} className="tabs stabs-list" role="tablist" aria-label={label}>
        {items.map((t) => (
          <button key={t.id} type="button" role="tab" id={`${idPrefix}-${t.id}`} aria-selected={value === t.id} aria-controls={controls} onClick={() => onChange(t.id)}>
            {t.label}{t.mark && <span className="tab-mark" title={t.mark}><span className="sr-only">, {t.mark}</span></span>}
          </button>
        ))}
      </div>
      {edge.right && (
        <button type="button" className="stabs-arrow r" aria-label="Прокрутить вкладки вправо" tabIndex={-1} aria-hidden="true" onClick={() => nudge(1)}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
        </button>
      )}
    </div>
  );
}
