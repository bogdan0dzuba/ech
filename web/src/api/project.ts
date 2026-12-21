// Проект вкладки (решение 107). Вкладка запоминает выбранный проект в sessionStorage (он у каждой вкладки свой) и шлет
// его заголовком X-Echo-Project с каждым запросом: переключение в одной вкладке не меняет проект, в который пишет
// другая. Сервер сверяет заголовок с членством человека; чужой или устаревший id получает 404 project_not_found.
// Без запомненного проекта заголовка нет, и сервер берет проект, выбранный в этом браузере (cookie), или самый старый.
export const PROJECT_HEADER = "X-Echo-Project";
const KEY = "echo_project";
let memory: string | null = null;
const listeners = new Set<() => void>();

/** Подписка на смену проекта вкладки. */
export function subscribeActiveProject(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

export function activeProject(): string | null {
  try {
    return sessionStorage.getItem(KEY) ?? memory;
  } catch {
    return memory; // хранилище закрыто (приватный режим, запрет): остается память страницы
  }
}

export function setActiveProject(id: string | null): void {
  const previous = activeProject();
  memory = id;
  try {
    if (id === null) sessionStorage.removeItem(KEY);
    else sessionStorage.setItem(KEY, id);
  } catch {
    /* память страницы уже обновлена */
  }
  if (previous !== activeProject()) listeners.forEach((listener) => listener());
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
