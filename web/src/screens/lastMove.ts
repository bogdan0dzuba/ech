// Куда человек перешел сам, пока шло переключение сайта (Issue #1206): поздний ответ сервера не уводит его с этого экрана.
// Счетчик общий для вкладки: меню телефона закрывается при переходе вместе с переключателем, и его состояние пропало бы.
import { useLayoutEffect } from "react";
import { useLocation, useNavigationType } from "react-router-dom";
import { sectionFor } from "./siteNext";

const last = { key: "", path: "/", moves: 0 };

/** Замечать переходы. Замена адреса (REPLACE) это чистка параметров самим экраном, а не выбор человека. */
export function useTrackMoves(): void {
  const { key, pathname } = useLocation();
  const type = useNavigationType();
  useLayoutEffect(() => {
    if (last.key === key && last.path === pathname) return;
    if (type !== "REPLACE") last.moves += 1;
    last.key = key;
    last.path = pathname;
  }, [key, pathname, type]);
}

/**
 * Вызвать до переключения; функция-итог после него. null: человек остался на месте, можно вести его дальше.
 * Иначе путь, где он теперь, и раздел `to`, который открыть вместо записи прежнего сайта (/articles/a1 -> /articles).
 */
export function watchMoves(): () => { path: string; to: string } | null {
  const before = last.moves;
  return () => (last.moves === before ? null : { path: last.path, to: sectionFor(last.path, last.path) });
}
