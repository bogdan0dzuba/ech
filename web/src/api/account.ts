// Аккаунт вкладки (смена аккаунта в браузере, docs/ACCOUNT-SWITCH.md). Вкладка помнит id человека, под которым
// показывает кабинет, и шлет его заголовком X-Echo-Account с каждым запросом /api. Если в соседней вкладке сменили
// аккаунт, сервер отвечает 409 account_changed: запрос не выполняется, вкладка перезагружается под новым аккаунтом.
// Значение только в памяти страницы: после перезагрузки заголовка нет, пока /api/me не назовет человека.
export const ACCOUNT_HEADER = "X-Echo-Account";
const SIGNAL_KEY = "echo.accountChanged";
let expected: string | null = null;

export function expectedAccount(): string | null {
  return expected;
}

export function setExpectedAccount(id: string | null): void {
  expected = id;
}

type Listener = () => void;
const listeners = new Set<Listener>();

/** Сервер ответил 409 account_changed или другая вкладка сменила аккаунт. */
export function onAccountChanged(cb: Listener): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}
export function emitAccountChanged() {
  expected = null;
  for (const l of [...listeners]) l();
}

/** Сказать другим вкладкам этого браузера, что аккаунт сменился (событие storage приходит только в другие вкладки). */
export function announceAccountChange(): void {
  try {
    localStorage.setItem(SIGNAL_KEY, String(Date.now()));
  } catch {
    // хранилище закрыто: другие вкладки узнают о смене по ответу 409 на первый запрос
  }
}

/** Подписка на смену аккаунта в другой вкладке. */
export function onOtherTabAccountChange(cb: Listener): () => void {
  const handler = (e: StorageEvent) => {
    if (e.key === SIGNAL_KEY) cb();
  };
  window.addEventListener("storage", handler);
  return () => window.removeEventListener("storage", handler);
}
