import { type RefObject, useEffect, useRef } from "react";

/** Экран еще открыт: ответ сервера, пришедший после ухода с него, состояние не меняет. */
export function useAlive(): RefObject<boolean> {
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  return alive;
}
