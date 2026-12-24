import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { onlyAhead } from "./screenLoad";
import { checkVersion, reloadOnce, versionState, type VersionState } from "./appVersion";

function session(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/**
 * Следит, не вышла ли новая версия кабинета (appVersion.ts). Проверяет при открытии, при каждом переходе и при
 * возврате на вкладку. Новая версия найдена: на следующем переходе страница загружается заново (тот же адрес), а
 * пока перехода нет, видна плашка с кнопкой. Ввод на текущем экране перезагрузка не трогает: она только на переходе.
 */
const reloadPage = () => window.location.reload();

export default function VersionWatch({ st = versionState, reload = reloadPage }: { st?: VersionState; reload?: () => void }) {
  const { pathname } = useLocation();
  const [newer, setNewer] = useState<string | null>(st.newer);
  const first = useRef(true);
  // перезагрузка по ссылке, не в зависимостях эффекта: новая функция на отрисовке не должна считаться переходом
  const reloadRef = useRef(reload);
  reloadRef.current = reload;

  useEffect(() => {
    if (!st.mine) return;
    const known = st.newer;
    if (!first.current && known && reloadOnce(known, session(), () => reloadRef.current())) return;
    first.current = false;
    let alive = true;
    void checkVersion(st, Date.now()).then((v) => {
      if (alive && v) setNewer(v);
    });
    return () => {
      alive = false;
    };
  }, [pathname, st]);

  useEffect(() => {
    if (!st.mine) return;
    const onShow = () => {
      if (document.visibilityState !== "visible") return;
      void checkVersion(st, Date.now()).then((v) => v && setNewer(v));
    };
    // чанк прежней версии удален выкатом (например, админка): страница загружается заново один раз
    // исходную ошибку глушим, только если перезагрузка началась: иначе lazy упал бы с непонятной ошибкой (приемка, С2);
    // отметка по своей версии, чтобы сбой чанка следующей версии в той же вкладке тоже перезагружал
    // без интернета перезагрузка заменила бы кабинет страницей ошибки браузера: о связи скажет CrashGuard
    const onChunk = (e: Event) => {
      if (onlyAhead() || !navigator.onLine) return;
      if (reloadOnce(st.newer ?? `chunk-${st.mine}`, session(), () => reloadRef.current())) e.preventDefault();
    };
    document.addEventListener("visibilitychange", onShow);
    window.addEventListener("vite:preloadError", onChunk);
    return () => {
      document.removeEventListener("visibilitychange", onShow);
      window.removeEventListener("vite:preloadError", onChunk);
    };
  }, [st]);

  if (!newer) return null;
  return (
    <div className="version-watch" role="status" data-role="version-watch">
      <span>Кабинет обновился. Обновите страницу, чтобы увидеть новые экраны.</span>
      <button type="button" className="btn sm" onClick={() => reloadRef.current()}>
        Обновить
      </button>
    </div>
  );
}
