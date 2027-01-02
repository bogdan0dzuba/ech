// Возврат на то же место после повторного входа (решение 112). Админ без приложения для кодов подтверждает вход только
// новым входом через Яндекс ID: браузер уходит из кабинета и возвращается на «/». Перед уходом запоминаем страницу админки
// и то, что человек уже ввел (логин в «Команде»); после входа возвращаем на страницу и подставляем введенное.
// То же при истекшей сессии (Issue #575): человека выкинуло на вход посреди работы, после входа возвращаем на тот же экран.
// Хранится в sessionStorage вкладки не дольше 30 минут: адрес только из списка экранов кабинета (без чужих хостов; из строки
// запроса только шаг мастера и сайт недельного отчета), значения короткие, пароли и секреты сюда не попадают (поля помечает сам экран, регистрируя их через registerDraft).

import { wizardPath } from "../connectReturn";

const KEY = "echo.returnTo";
const TTL_MS = 30 * 60 * 1000;
const MAX_VALUE = 320;
// Первый сегмент только из экранов кабинета (App.tsx). Вход, выход и «/» сюда не входят: «/» и так открывается после входа.
// Сегмент из одних точек (.., .) не допускается.
const PATH = /^\/(?:account|overview|analytics|ai|admin|articles|published|audit|connect|brief|health|plan|strategy|edit|notifications|guides|help|settings|sites)(\/(?!\.+(?:\/|$))[A-Za-z0-9._~-]+)*\/?$/;

/** Страница недели: ссылка из Telegram и письма несет сайт, без него открылась бы та же неделя другого сайта (#2245). */
const WEEK = /^\/analytics\/weeks\/\d{4}-\d{2}-\d{2}$/;
const SITE_ID = /^[A-Za-z0-9-]{1,64}$/;

interface Saved {
  path: string;
  at: number;
  drafts: Record<string, string>;
  /** Шаг мастера подключения (№1206): только имя шага из списка и признак «по шагам», сама строка запроса не хранится. */
  step?: string;
  guided?: boolean;
  /** Проект, в котором человек работал: в другом проекте чужой шаг не открываем. */
  project?: string | null;
  /** Сайт из ссылки на недельный отчет. */
  site?: string;
}

/** Откуда уходим: строка запроса (берем из нее только шаг мастера и сайт недельного отчета) и открытый проект. */
export interface ReturnPlace {
  search: string;
  project: string | null;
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

/** Есть ли введенное для этого поля: поле, спрятанное за кнопкой, после возврата открывают сразу. */
export const hasDraft = (key: string, nowMs: number = Date.now()): boolean => Boolean(pending?.drafts[key]) && nowMs - (pending?.at ?? 0) <= TTL_MS;

/** Введенное до ухода на вход: отдается один раз при открытии поля, потом забывается. */
export function takeDraft(key: string, nowMs: number = Date.now()): string {
  if (!pending || nowMs - pending.at > TTL_MS) return "";
  const value = pending.drafts[key] ?? "";
  delete pending.drafts[key];
  return value;
}

export const safeReturnPath = (path: string): string | null => (path.length <= 200 && PATH.test(path) ? path : null);

/** Перед уходом на новый вход: запомнить страницу и введенное. Хранилище недоступно: возврата не будет, вход работает как раньше. */
export function rememberReturn(path: string, store: Storage = sessionStorage, nowMs: number = Date.now(), place?: ReturnPlace): void {
  const safe = safeReturnPath(path);
  if (!safe) return;
  const drafts: Record<string, string> = {};
  for (const [key, read] of sources) {
    const value = read().slice(0, MAX_VALUE);
    if (value) drafts[key] = value;
  }
  const params = new URLSearchParams(safe === "/connect" ? place?.search : "");
  const step = params.get("step") ?? "";
  const wizard = wizardPath(step, false) ? { step, guided: params.get("guided") === "1", project: place?.project ?? null } : {};
  const site = WEEK.test(safe) ? (new URLSearchParams(place?.search).get("project") ?? "") : "";
  const report = SITE_ID.test(site) ? { site } : {};
  try {
    store.setItem(KEY, JSON.stringify({ path: safe, at: nowMs, drafts, ...wizard, ...report } satisfies Saved));
  } catch {
    // нет места или хранилище закрыто
  }
}

/**
 * После входа: страница, на которую вернуть (один раз), введенное остается до открытия поля. Шаг мастера возвращаем, если
 * открыт тот же проект (project) или прежний не был известен (страницу открыли без входа).
 */
export function takeReturn(store: Storage = sessionStorage, nowMs: number = Date.now(), project: string | null = null): string | null {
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
    if (path === "/connect" && typeof v.step === "string" && (!v.project || v.project === project)) return wizardPath(v.step, v.guided === true) ?? path;
    if (WEEK.test(path) && typeof v.site === "string" && SITE_ID.test(v.site)) return `${path}?project=${v.site}`;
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
