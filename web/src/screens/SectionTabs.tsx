import { useEffect, useRef, useState, type FocusEvent } from "react";
import { NavLink, useLocation } from "react-router-dom";

/**
 * Вкладки раздела («Статьи», «Настройки»): ссылки на адреса вкладок, а не переключатель состояния, поэтому старые
 * адреса, письма и помощь открываются как раньше. Поведение как у ScrollTabs (Issue 865, мобильная версия): если
 * вкладки не помещаются, по краям видны затухание и кнопки-стрелки, активная вкладка сама прокручивается в вид.
 */
export interface SectionTab {
  to: string;
  label: string;
}

/** Ширина затухания и стрелки у края полосы, px (как в `.stabs` styles.css). */
const EDGE = 40;

export function SectionTabs({ tabs, label }: { tabs: SectionTab[]; label: string }) {
  const ref = useRef<HTMLElement>(null);
  const [edge, setEdge] = useState({ left: false, right: false });
  const path = useLocation().pathname;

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
  }, [tabs.length]);

  // Активная вкладка в виду и после перехода внутри раздела (раздел при этом не перемонтируется).
  // scrollIntoView двигает и саму страницу; тут нужна только полоса вкладок.
  useEffect(() => {
    const el = ref.current;
    const active = el?.querySelector<HTMLElement>('[aria-current="page"]');
    if (el && active && el.scrollWidth > el.clientWidth) el.scrollTo?.({ left: Math.max(0, active.offsetLeft - 24) });
  }, [path]);

  // Вкладка в фокусе (Tab) видна не целиком, а частично под затуханием или стрелкой: браузер такую не прокручивает сам
  const onFocus = (e: FocusEvent<HTMLElement>) => {
    const el = ref.current;
    const t = e.target as HTMLElement;
    if (!el || t === el || el.scrollWidth <= el.clientWidth) return;
    const left = t.offsetLeft;
    const right = left + t.offsetWidth;
    if (el.scrollLeft > 0 && left < el.scrollLeft + EDGE) el.scrollTo?.({ left: Math.max(0, left - 24) });
    else if (right > el.scrollLeft + el.clientWidth - EDGE) el.scrollTo?.({ left: right - el.clientWidth + 24 });
  };

  const nudge = (dir: 1 | -1) => ref.current?.scrollBy?.({ left: dir * Math.max(120, (ref.current?.clientWidth ?? 0) * 0.6), behavior: "smooth" });
  const arrow = (dir: 1 | -1) => (
    <button type="button" tabIndex={-1} aria-hidden="true" aria-label={dir < 0 ? "Прокрутить вкладки влево" : "Прокрутить вкладки вправо"} className={`stabs-arrow ${dir < 0 ? "l" : "r"}`} onClick={() => nudge(dir)}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
        <path d={dir < 0 ? "M15 6l-6 6 6 6" : "M9 6l6 6-6 6"} />
      </svg>
    </button>
  );

  return (
    <div className="stabs" data-left={edge.left} data-right={edge.right}>
      {edge.left && arrow(-1)}
      <nav ref={ref} className="tabs stabs-list" aria-label={label} onFocus={onFocus}>
        {tabs.map((t) => (
          <NavLink key={t.to} to={t.to} end>
            {t.label}
          </NavLink>
        ))}
      </nav>
      {edge.right && arrow(1)}
    </div>
  );
}
