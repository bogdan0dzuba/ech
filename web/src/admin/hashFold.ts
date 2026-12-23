import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";

const SETTLE_MS = 3000;

/**
 * Свернутый раздел, который открывает ссылка с его якорем (`#id`), в том числе повторное нажатие той же ссылки.
 * Разделы выше еще загружаются и сдвигают экран, поэтому несколько секунд раздел держим у верха; первое действие
 * человека это прекращает. ready: раздел появился на экране (до этого ставить на место нечего).
 */
export function useHashFold(id: string, ready = true) {
  const { hash, key } = useLocation();
  const [open, setOpen] = useState(hash === `#${id}`);
  const box = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (hash !== `#${id}`) return;
    setOpen(true);
    const show = () => box.current?.scrollIntoView?.();
    // после перехода оболочка прокручивает экран к началу: встаем на место следом за ней
    const frame = requestAnimationFrame(show);
    const page = box.current?.parentElement;
    const watch = page && typeof ResizeObserver !== "undefined" ? new ResizeObserver(show) : null;
    if (page) watch?.observe(page);
    const stop = () => {
      watch?.disconnect();
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      for (const name of ACTIONS) window.removeEventListener(name, stop);
    };
    const timer = setTimeout(stop, SETTLE_MS);
    for (const name of ACTIONS) window.addEventListener(name, stop, { passive: true });
    return stop;
  }, [hash, key, id, ready]);
  return { ref: box, open, setOpen, onToggle: (e: { currentTarget: HTMLDetailsElement }) => setOpen(e.currentTarget.open) };
}

const ACTIONS = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
