import { useCallback, useEffect, useState } from "react";

/**
 * Обратный отсчет в секундах до нуля, start(n) запускает заново. Считает по часам, а не по числу тиков:
 * в фоновой вкладке таймеры замедляются, но время не врет.
 */
export function useCountdown(): [number, (sec: number) => void] {
  const [until, setUntil] = useState(0);
  const [left, setLeft] = useState(0);
  useEffect(() => {
    if (until <= 0) {
      setLeft(0);
      return;
    }
    const tick = () => {
      const n = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      setLeft(n);
      if (n <= 0) clearInterval(id);
    };
    const id = setInterval(tick, 500);
    tick();
    return () => clearInterval(id);
  }, [until]);
  const start = useCallback((sec: number) => setUntil(sec > 0 ? Date.now() + Math.floor(sec) * 1000 : 0), []);
  return [left, start];
}
