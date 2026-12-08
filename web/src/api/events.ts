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
