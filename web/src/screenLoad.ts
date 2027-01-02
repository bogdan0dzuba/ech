import { type ComponentType, createElement, lazy, useState } from "react";

/**
 * Экраны кабинета отдельными файлами: первый вход качает каркас и один нужный экран, а не все сразу.
 * Ключ это первый сегмент адреса (App.tsx), поэтому код экрана запрашивается сразу, не дожидаясь ответа о сеансе.
 */
const home = () => import("./screens/Home");
const profile = () => import("./screens/CompanyProfile");

export const LOAD = {
  "": home,
  overview: home,
  sites: () => import("./screens/MySites"),
  analytics: () => import("./screens/Analytics"),
  month: () => import("./screens/MonthlyReport"),
  week: () => import("./screens/WeeklyReport"),
  ai: () => import("./screens/AiVisibility"),
  articles: () => import("./screens/Articles"),
  article: () => import("./screens/ArticleView"),
  strategy: () => import("./screens/Strategy"),
  published: () => import("./screens/Published"),
  settings: () => import("./screens/Settings"),
  account: () => import("./screens/MyAccount"),
  brief: profile,
  notifications: () => import("./screens/Notify"),
  connect: () => import("./screens/Connect"),
  health: () => import("./screens/SiteHealth"),
  plan: () => import("./screens/SitePlan"),
  edit: () => import("./screens/SiteEdit"),
  guides: () => import("./screens/Guide"),
  help: () => import("./screens/Help"),
};

/** Какой файл нужен адресу; null: адрес без экрана (вход, админка со своей загрузкой, чужой адрес). */
export function screenOf(pathname: string): keyof typeof LOAD | null {
  const [first = "", second] = pathname.split("/").filter(Boolean);
  if (first === "analytics" && second === "months") return "month";
  if (first === "analytics" && second === "weeks") return "week";
  if (first === "articles" && second) return "article";
  return Object.hasOwn(LOAD, first) && first !== "month" && first !== "week" && first !== "article" ? (first as keyof typeof LOAD) : null;
}

let ahead = 0;
let opening = 0;
/** Грузится только запас: его сбой не повод перезагружать страницу (VersionWatch), человек этот экран не открывал. */
export const onlyAhead = () => ahead > 0 && opening === 0;

const ready = new Map<unknown, unknown>();

async function fetched<T>(load: () => Promise<T>): Promise<T> {
  const got = await load();
  ready.set(load, got);
  return got;
}

/** Файл, который нужен на экране сейчас. Каждый lazy грузи через needed: иначе сбой примем за сбой запаса. */
export async function needed<T>(load: () => Promise<T>): Promise<T> {
  opening += 1;
  try {
    return await fetched(load);
  } finally {
    opening -= 1;
  }
}

/** Экран для маршрута. Файл уже здесь: рисуется сразу, иначе место экрана занимает заглушка (Suspense в Layout). */
export function screen<M>(load: () => Promise<M>, pick: (m: M) => ComponentType): ComponentType {
  const Late = lazy(() => needed(load).then((m) => ({ default: pick(m) })));
  return function Screen() {
    const [Shown] = useState<ComponentType>(() => (ready.has(load) ? pick(ready.get(load) as M) : Late));
    return createElement(Shown);
  };
}

async function loadAhead(load: () => Promise<unknown>): Promise<void> {
  ahead += 1;
  try {
    await fetched(load);
  } catch {
    // понадобится экран: загрузим снова и тогда скажем о сбое
  } finally {
    ahead -= 1;
  }
}

let first: Promise<unknown> = Promise.resolve();

/** Экран открытого адреса сразу. О сбое скажет сам экран, когда дойдет до отрисовки. */
export function loadFirst(pathname: string): void {
  const now = screenOf(pathname);
  first = now === null ? Promise.resolve() : needed<unknown>(LOAD[now]).catch(() => undefined);
}

/**
 * Остальные экраны следом и по одному: переход по меню потом не ждет сети. Зовет каркас кабинета, поэтому на странице
 * входа их нет. Возвращает отмену для эффекта.
 */
export function loadRest(later: (run: () => void) => () => void = whenQuiet): () => void {
  if ((navigator as { connection?: { saveData?: boolean } }).connection?.saveData) return () => undefined;
  let off = false;
  let cancel: () => void = () => undefined;
  void first.then(() => {
    if (off) return;
    cancel = later(async () => {
      for (const load of new Set(Object.values(LOAD))) if (!off) await loadAhead(load);
    });
  });
  return () => {
    off = true;
    cancel();
  };
}

function whenQuiet(run: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const wait = () => { timer = setTimeout(run, 3000); };
  if (document.readyState === "complete") wait();
  else window.addEventListener("load", wait, { once: true });
  return () => {
    window.removeEventListener("load", wait);
    clearTimeout(timer);
  };
}
