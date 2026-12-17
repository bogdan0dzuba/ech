import { useCallback, useEffect, useRef, useState } from "react";
import { Skeleton } from "../../ui/kit";

/**
 * Состояние одного блока Главной. Каждый блок грузится сам: сбой одного не ломает экран.
 * off: блок не запрашивается (например, маршрут закрыт в режиме поддержки).
 * loading с data: идет новый запрос (сменили период), прежние числа видны приглушенно, блок не мигает пустотой.
 */
export type Block<T> = { status: "off" } | { status: "loading"; data?: T } | { status: "error"; error: unknown } | { status: "ready"; data: T };

export function useBlock<T>(load: () => Promise<T>, deps: unknown[], enabled = true): Block<T> & { retry: () => void } {
  const [state, setState] = useState<Block<T>>(enabled ? { status: "loading" } : { status: "off" });
  const [n, setN] = useState(0);
  const seq = useRef(0);
  const fn = useRef(load);
  fn.current = load;
  useEffect(() => {
    const my = ++seq.current;
    if (!enabled) {
      setState({ status: "off" });
      return;
    }
    setState((s) => ({ status: "loading", data: s.status === "ready" ? s.data : s.status === "loading" ? s.data : undefined }));
    // Исключение при вызове (нет метода, сбой до запроса) тоже сбой блока, а не падение экрана.
    new Promise<T>((resolve) => resolve(fn.current())).then(
      (data) => seq.current === my && setState({ status: "ready", data }),
      (error) => seq.current === my && setState({ status: "error", error }),
    );
    return () => {
      // ответ ушедшего запроса не перезапишет новый (быстрая смена периода, уход с экрана)
      if (seq.current === my) seq.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, enabled, n]);
  const retry = useCallback(() => setN((x) => x + 1), []);
  return { ...state, retry };
}

/** Сбой блока: «нет данных», не ноль, и повтор. */
export function BlockError({ onRetry, what = "не удалось загрузить" }: { onRetry: () => void; what?: string }) {
  return (
    <div className="row small" role="alert">
      <span className="muted">Нет данных: {what}.</span>
      <button className="btn sm" type="button" onClick={onRetry}>
        Повторить
      </button>
    </div>
  );
}

/** Загрузка блока: серые полосы той же высоты, что и содержимое, без текста. */
export function BlockLoading({ rows = 2, label }: { rows?: number; label: string }) {
  return (
    <div className="stack" role="status" aria-busy="true" aria-label={label} style={{ gap: 8 }}>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} h={14} w={`${88 - i * 14}%`} />
      ))}
    </div>
  );
}
