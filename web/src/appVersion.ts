/**
 * Кабинет после выката (решение 939). Кабинет это одностраничное приложение: открытая вкладка держит код той версии,
 * с которой ее открыли, и переходы по меню новый код не загружают. Владелец видел экраны версии, выкаченной за
 * несколько релизов до этого («Страницы и статьи» без списка страниц, хотя сервер их уже отдавал).
 *
 * Сборка знает свой коммит (VITE_APP_VERSION, задает deploy.yml), сервер отдает коммит релиза в /version.txt. Если они
 * разошлись, при следующем переходе по кабинету страница загружается заново (тот же адрес, новый код). Перезагрузка
 * одна на версию: если после нее код все равно старый (например, старый index.html из кэша), остается плашка
 * с кнопкой, без цикла перезагрузок. Без версии сборки (разработка, демо, e2e) проверка выключена.
 */
const SHA = /^[0-9a-f]{40}$/;
const GAP_MS = 60_000; // не чаще раза в минуту: проверка дешевая, но переходов по меню много
const KEY = "echo-reloaded-for";

function built(): string | null {
  const v = (import.meta.env.VITE_APP_VERSION ?? "").trim();
  return SHA.test(v) ? v : null;
}

export interface VersionState {
  /** коммит этой сборки или null (проверка выключена) */
  mine: string | null;
  /** коммит на сервере, если он новее (отличается от mine) */
  newer: string | null;
  checkedAt: number;
}

export function createVersionState(mine: string | null = built()): VersionState {
  return { mine, newer: null, checkedAt: -Infinity };
}

/** Спрашивает сервер о версии не чаще GAP_MS. Ответ не похож на коммит или сеть упала: ничего не меняем. */
export async function checkVersion(st: VersionState, now: number, fetcher: typeof fetch = fetch): Promise<string | null> {
  if (!st.mine || st.newer) return st.newer;
  if (now - st.checkedAt < GAP_MS) return null;
  st.checkedAt = now;
  try {
    const r = await fetcher("/version.txt", { cache: "no-store", credentials: "omit" });
    if (!r.ok) return null;
    const v = (await r.text()).trim();
    if (SHA.test(v) && v !== st.mine) st.newer = v;
  } catch {
    // нет сети или ответа: проверим при следующем переходе
  }
  return st.newer;
}

/** Перезагрузка один раз на версию сервера: true, если перезагрузка начата. */
export function reloadOnce(newer: string, storage: Pick<Storage, "getItem" | "setItem"> | null, reload: () => void): boolean {
  // без хранилища отметку не поставить: перезагрузка шла бы на каждом переходе (приемка PR 939, С1)
  if (!storage) return false;
  try {
    if (storage.getItem(KEY) === newer) return false;
    storage.setItem(KEY, newer);
  } catch {
    // хранилище закрыто (приватный режим): без отметки перезагрузку не делаем, чтобы не зациклиться
    return false;
  }
  reload();
  return true;
}

export const versionState = createVersionState();
