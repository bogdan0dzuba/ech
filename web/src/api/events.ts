// Сигнал «сервер ответил 401»: сессия закончилась. Экраны не обрабатывают его по одному, SessionProvider
// переводит приложение в состояние «не вошли», и защита маршрутов ведет на экран входа.
type Listener = () => void;
const listeners = new Set<Listener>();

export function onUnauthorized(cb: Listener): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}
export function emitUnauthorized() {
  for (const l of [...listeners]) l();
}

// Сигнал «сервер ответил 404 project_not_found на проект вкладки»: человека убрали из проекта или проект исчез.
// SessionProvider забывает проект вкладки и перечитывает /api/me: сервер сам назовет доступный проект.
const lostListeners = new Set<Listener>();

export function onProjectLost(cb: Listener): () => void {
  lostListeners.add(cb);
  return () => {
    lostListeners.delete(cb);
  };
}
export function emitProjectLost() {
  for (const l of [...lostListeners]) l();
}

// Сигнал «сервер выполнил запрос не по тому клиенту, что показан во вкладке» (A10-01, Issue #623): ответ с чужим
// X-Echo-Client или признаком поддержки, 409 project_mismatch, 400 project_required. SessionProvider перечитывает
// /api/me, и экраны монтируются заново для того кабинета, который сервер назвал.
const changedListeners = new Set<Listener>();

export function onProjectChanged(cb: Listener): () => void {
  changedListeners.add(cb);
  return () => {
    changedListeners.delete(cb);
  };
}
export function emitProjectChanged() {
  for (const l of [...changedListeners]) l();
}

// Сигнал «экран прежнего кабинета мог не досохранить»: человек открыл другой сайт посреди действия, следующая запись не
// отправлена (Issue #1269). Самого экрана уже нет, поэтому о неполном сохранении говорит Layout. client: чей был экран.
type LeftListener = (client: string) => void;
const leftListeners = new Set<LeftListener>();

export function onLeftUnsaved(cb: LeftListener): () => void {
  leftListeners.add(cb);
  return () => {
    leftListeners.delete(cb);
  };
}
export function emitLeftUnsaved(client: string) {
  for (const l of [...leftListeners]) l(client);
}
