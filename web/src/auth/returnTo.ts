// Возврат на то же место после повторного входа (решение 112). Админ без приложения для кодов подтверждает вход только
// новым входом через Яндекс ID: браузер уходит из кабинета и возвращается на «/». Перед уходом запоминаем страницу админки
// и то, что человек уже ввел (логин в «Команде»); после входа возвращаем на страницу и подставляем введенное.
// Хранится в sessionStorage вкладки не дольше 30 минут: адрес только внутри /admin, значения короткие, пароли и секреты
// сюда не попадают (поля помечает сам экран, регистрируя их через registerDraft).

const KEY = "echo.returnTo";
const TTL_MS = 30 * 60 * 1000;
const MAX_VALUE = 320;
const PATH = /^\/admin(\/(?!\.+(?:\/|$))[A-Za-z0-9._~-]+)*\/?$/; // сегмент из одних точек (.., .) не допускается

interface Saved {
  path: string;
  at: number;
  drafts: Record<string, string>;
}

const sources = new Map<string, () => string>();
let pending: { drafts: Record<string, string>; at: number } | null = null;

/** Экран сообщает, как прочитать введенное сейчас. Возвращает функцию отмены регистрации (при закрытии экрана). */
export function registerDraft(key: string, read: () => string): () => void {
  sources.set(key, read);
  return () => {
    if (sources.get(key) === read) sources.delete(key);
  };
}

/** Введенное до ухода на вход: отдается один раз при открытии поля, потом забывается. */
export function takeDraft(key: string, nowMs: number = Date.now()): string {
  if (!pending || nowMs - pending.at > TTL_MS) return "";
  const value = pending.drafts[key] ?? "";
  delete pending.drafts[key];
  return value;
}

export const safeReturnPath = (path: string): string | null => (path.length <= 200 && PATH.test(path) ? path : null);

/** Перед уходом на новый вход: запомнить страницу и введенное. Хранилище недоступно: возврата не будет, вход работает как раньше. */
export function rememberReturn(path: string, store: Storage = sessionStorage, nowMs: number = Date.now()): void {
  const safe = safeReturnPath(path);
  if (!safe) return;
  const drafts: Record<string, string> = {};
  for (const [key, read] of sources) {
    const value = read().slice(0, MAX_VALUE);
    if (value) drafts[key] = value;
  }
  try {
    store.setItem(KEY, JSON.stringify({ path: safe, at: nowMs, drafts } satisfies Saved));
  } catch {
    // нет места или хранилище закрыто
  }
}

/** После входа: страница, на которую вернуть (один раз), введенное остается до открытия поля. */
export function takeReturn(store: Storage = sessionStorage, nowMs: number = Date.now()): string | null {
  let raw: string | null = null;
  try {
    raw = store.getItem(KEY);
    store.removeItem(KEY);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const v = JSON.parse(raw) as Partial<Saved>;
    if (typeof v.at !== "number" || nowMs - v.at > TTL_MS || nowMs < v.at) return null;
    const path = typeof v.path === "string" ? safeReturnPath(v.path) : null;
    if (!path) return null;
    const drafts: Record<string, string> = {};
    if (v.drafts && typeof v.drafts === "object") {
      for (const [k, val] of Object.entries(v.drafts)) if (typeof val === "string") drafts[k] = val.slice(0, MAX_VALUE);
    }
    pending = { drafts, at: nowMs };
    return path;
  } catch {
    return null;
  }
}

/** Выход или отказ во входе: ничего не возвращаем. */
export function clearReturn(store: Storage = sessionStorage): void {
  pending = null;
  try {
    store.removeItem(KEY);
  } catch {
    // ничего
  }
}
