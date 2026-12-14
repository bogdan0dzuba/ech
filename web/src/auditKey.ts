// Ключ отчета бесплатного аудита (docs/AUDIT-PUBLIC.md): 43 знака base64url, 256 бит. Посетитель получает его на
// лендинге, а в кабинете привязывает отчет к клиенту (docs/CABINET.md, «Аудит сайта», Issue #203).
// Ключ дает доступ к отчету, поэтому в адресе страницы он живет только во фрагменте (#audit=…): фрагмент браузер
// на сервер не отправляет и в журналы он не попадает. Читаем его при запуске и сразу убираем из адреса.
// Кнопка лендинга кладет во фрагмент не ключ, а одноразовый токен привязки на 10 минут (решение 81, Issue #284): у токена та же
// форма (43 знака), поэтому весь код ниже одинаково работает с обоими, а сервер различает их сам.

export const AUDIT_KEY_RE = /^[A-Za-z0-9_-]{43}$/;
const FIND_RE = /(?:^|[^A-Za-z0-9_-])([A-Za-z0-9_-]{43})(?![A-Za-z0-9_-])/;
export const PENDING_KEY = "echo.audit.pending";

/** Ключ из того, что вставил человек: сам ключ или ссылка отчета с ключом. null, если ключа нет. */
export function extractAuditKey(text: string): string | null {
  const t = (text ?? "").trim();
  if (AUDIT_KEY_RE.test(t)) return t;
  if (t.length > 2000) return null;
  const m = FIND_RE.exec(t);
  return m ? m[1] : null;
}

/** Ключ из фрагмента адреса `#audit=<ключ>`. Нет такого фрагмента или ключ неверной формы: null. */
export function keyFromHash(hash: string): string | null {
  const m = /^#audit=([^&]*)$/.exec(hash ?? "");
  return m && AUDIT_KEY_RE.test(m[1]) ? m[1] : null;
}

/**
 * Запуск приложения: ключ из фрагмента откладываем в sessionStorage (вкладка), фрагмент убираем из адреса и истории.
 * Вход идет через Яндекс и обратно в ту же вкладку, поэтому ключ дожидается входа. Любой другой фрагмент не трогаем.
 */
export function capturePendingKey(win: Pick<Window, "location" | "history"> = window, store: Storage = sessionStorage): boolean {
  const key = keyFromHash(win.location.hash);
  if (!key) return false;
  try {
    store.setItem(PENDING_KEY, key);
  } catch {
    /* хранилище закрыто: ключ можно вставить вручную на экране «Аудит сайта» */
  }
  win.history.replaceState(win.history.state, "", win.location.pathname + win.location.search);
  return true;
}

export function pendingKey(store: Storage = sessionStorage): string | null {
  try {
    const v = store.getItem(PENDING_KEY);
    return v && AUDIT_KEY_RE.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function clearPendingKey(store: Storage = sessionStorage): void {
  try {
    store.removeItem(PENDING_KEY);
  } catch {
    /* нечего очищать */
  }
}
