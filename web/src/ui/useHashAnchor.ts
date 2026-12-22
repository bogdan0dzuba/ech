import { useEffect, useRef, type RefObject } from "react";
import { useLocation } from "react-router-dom";

/** Сколько держать карточку на месте, пока карточки выше дочитывают свои данные. */
const HOLD_MS = 5000;
const USER_EVENTS = ["wheel", "touchstart", "keydown", "mousedown"] as const;

/**
 * Переход по ссылке на карточку (`/connect#telegram`, `/connect#vk`): прокрутить к ней, когда она прочитала свои данные,
 * и держать на месте, пока страница над ней дорастает. Первое действие человека отпускает; повторная загрузка той же
 * карточки (после «Отключить» или «Повторить») страницу уже не двигает.
 */
export function useHashAnchor(anchor: string, root: RefObject<HTMLElement | null>, ready: boolean): void {
  const { hash, key } = useLocation();
  const done = useRef<string | null>(null);
  useEffect(() => {
    if (hash !== anchor || !ready || done.current === key) return;
    const go = () => root.current?.scrollIntoView?.({ block: "start" });
    let watch: ResizeObserver | null = null;
    const stop = () => {
      done.current = key;
      watch?.disconnect();
      USER_EVENTS.forEach((e) => window.removeEventListener(e, stop));
    };
    // оболочка после смены маршрута прокручивает страницу в начало, поэтому кадром позже
    const frame = requestAnimationFrame(go);
    if (typeof ResizeObserver === "function") {
      watch = new ResizeObserver(go);
      watch.observe(document.body);
    }
    USER_EVENTS.forEach((e) => window.addEventListener(e, stop, { passive: true }));
    const timer = window.setTimeout(stop, HOLD_MS);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(timer);
      watch?.disconnect();
      USER_EVENTS.forEach((e) => window.removeEventListener(e, stop));
    };
  }, [anchor, hash, key, ready, root]);
}
