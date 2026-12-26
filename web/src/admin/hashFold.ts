import { type RefObject, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";

const SETTLE_MS = 3000;
const ACTIONS = ["wheel", "touchstart", "pointerdown", "keydown"] as const;

/**
 * Свернутый раздел, который открывает ссылка с его якорем (`#id`), в том числе повторное нажатие той же ссылки.
 * Разделы выше еще загружаются и сдвигают экран, поэтому несколько секунд раздел держим у верха. Первое действие человека
 * после перехода это прекращает: раздел, который пришел позже, остается свернутым и экран не трогает.
 * ready: раздел появился на экране (до этого ставить на место нечего).
 * was: каким раздел был на этой записи истории, если это известно.
 * ask: человек сам попросил раздел из ссылки еще раз («Повторить» после сбоя), прежнее действие его больше не сворачивает.
 */
export function useHashFold(id: string, ready = true, was?: boolean) {
  const { hash, key } = useLocation();
  const [open, setOpen] = useState(was ?? hash === `#${id}`);
  const box = useRef<HTMLDetailsElement>(null);
  const acted = useRef(false);

  // Действие считаем с перехода по ссылке, а не с появления раздела
  useEffect(() => {
    if (hash !== `#${id}`) return;
    acted.current = false;
    setOpen(true);
    const act = () => {
      acted.current = true;
      if (!box.current) setOpen(false);
      off();
    };
    const off = () => ACTIONS.forEach((name) => window.removeEventListener(name, act));
    ACTIONS.forEach((name) => window.addEventListener(name, act, { passive: true }));
    return off;
  }, [hash, key, id]);

  useEffect(() => {
    if (hash !== `#${id}`) return;
    const show = () => {
      if (!acted.current) box.current?.scrollIntoView?.();
    };
    // после перехода оболочка прокручивает экран к началу: встаем на место следом за ней
    const frame = requestAnimationFrame(show);
    const page = box.current?.parentElement;
    const watch = page && typeof ResizeObserver !== "undefined" ? new ResizeObserver(show) : null;
    if (page) watch?.observe(page);
    const stop = () => {
      watch?.disconnect();
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
    const timer = setTimeout(stop, SETTLE_MS);
    return stop;
  }, [hash, key, id, ready]);
  const asked = hash === `#${id}`;
  return { ref: box, /** Место раздела, который не загрузился: ссылка ведет к сообщению о сбое. */ failed: box as unknown as RefObject<HTMLDivElement>, asked, ask: () => { if (asked) setOpen(true); }, open, setOpen, onToggle: (e: { currentTarget: HTMLDetailsElement }) => setOpen(e.currentTarget.open) };
}
