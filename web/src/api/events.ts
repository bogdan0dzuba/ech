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
