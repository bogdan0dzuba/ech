// Проект вкладки (решение 100). Вкладка запоминает выбранный проект в sessionStorage (он у каждой вкладки свой) и шлет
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
