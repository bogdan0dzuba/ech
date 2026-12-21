// Проект вкладки (решение 107). Вкладка запоминает выбранный проект в sessionStorage (он у каждой вкладки свой) и шлет
// его заголовком X-Echo-Project с каждым запросом: переключение в одной вкладке не меняет проект, в который пишет
// другая. Сервер сверяет заголовок с членством человека; чужой или устаревший id получает 404 project_not_found.
// Без запомненного проекта заголовка нет, и сервер берет проект, выбранный в этом браузере (cookie), или самый старый.
export const PROJECT_HEADER = "X-Echo-Project";
const KEY = "echo_project";
let memory: string | null = null;

export function activeProject(): string | null {
  try {
    return sessionStorage.getItem(KEY) ?? memory;
  } catch {
    return memory; // хранилище закрыто (приватный режим, запрет): остается память страницы
  }
}

export function setActiveProject(id: string | null): void {
  memory = id;
  try {
    if (id === null) sessionStorage.removeItem(KEY);
    else sessionStorage.setItem(KEY, id);
  } catch {
    /* память страницы уже обновлена */
  }
}

// Перед сменой проекта вкладки экраны с несохраненными правками (автосохранение «О компании») дописывают их со старым
// заголовком: иначе запрос, ушедший после setActiveProject, попал бы в черновик другого проекта.
const beforeSwitch = new Set<() => Promise<unknown>>();
export const PROJECT_SWITCH_WAIT_MS = 3000;

/** Подписка экрана; возвращает отписку (удобно отдать из useEffect). */
export function onBeforeProjectSwitch(fn: () => Promise<unknown>): () => void {
  beforeSwitch.add(fn);
  return () => void beforeSwitch.delete(fn);
}

/** Дождаться подписчиков, но не дольше PROJECT_SWITCH_WAIT_MS: смена проекта не зависает из-за сети. */
export async function settleBeforeProjectSwitch(): Promise<void> {
  if (beforeSwitch.size === 0) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const all = Promise.allSettled([...beforeSwitch].map((fn) => Promise.resolve().then(fn)));
  await Promise.race([all, new Promise<void>((res) => (timer = setTimeout(res, PROJECT_SWITCH_WAIT_MS)))]);
  clearTimeout(timer);
}

// Что показывает вкладка (A10-01, Issue #623): клиент и признак режима «поддержка» по последнему ответу /api/me.
// Сервер называет в каждом ответе кабинета клиента, по которому выполнен запрос (X-Echo-Client) и признак поддержки
// (X-Echo-Support). Клиент API сверяет их с этим состоянием: расхождение значит, что поддержка началась или кончилась
// в другой вкладке либо по сроку, и ответ отбрасывается, а кабинет перечитывает /api/me. Пока /api/me не ответил,
// сверять не с чем. В режиме поддержки клиент API изменяющие запросы кабинета не отправляет совсем.
export const CLIENT_HEADER = "X-Echo-Client";
export const SUPPORT_HEADER = "X-Echo-Support";
export interface TabView {
  client: string;
  support: boolean;
}
let view: TabView | null = null;

export function tabView(): TabView | null {
  return view;
}

export function setTabView(v: TabView | null): void {
  view = v;
}

/** Вкладка показывает уже другой кабинет, чем тот, для которого открыт экран (Issue #1269). */
export function leftView(screen: TabView): boolean {
  return !view || view.client !== screen.client || view.support !== screen.support;
}
