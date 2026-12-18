import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { AccountSession } from "../api/types";
import { useSession } from "../auth/session";
import { errorText, passwordErrorText } from "../errors";
import { Badge, Banner } from "../ui/kit";
import "../styles/password.css";

const METHOD: Record<string, string> = {
  yandex: "через Яндекс ID",
  email: "по коду из письма",
  password: "по паролю",
  merge: "после объединения аккаунтов",
};

const when = (iso: string | null) => {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" });
};

/**
 * «Сеансы» в настройках (Issue #889): где открыт кабинет, завершить чужой сеанс или выйти везде. Названия устройств грубые
 * (браузер и система), IP и полный User-Agent сервер не хранит. Если список не загрузился, кнопка «Выйти на всех
 * устройствах» все равно работает.
 */
export function SessionsCard() {
  const api = useApi();
  const { refresh } = useSession();
  const [items, setItems] = useState<AccountSession[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [ending, setEnding] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmAll, setConfirmAll] = useState(false);
  const [allBusy, setAllBusy] = useState(false);
  const [allError, setAllError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await api.listSessions());
      setLoadError(false);
    } catch {
      setLoadError(true);
    }
  }, [api]);
  useEffect(() => {
    void load();
  }, [load]);

  async function end(id: string) {
    setEnding(id);
    setError(null);
    try {
      await api.endSession(id);
      await load();
    } catch (e) {
      setError(passwordErrorText(e));
    } finally {
      setEnding(null);
    }
  }

  async function logoutAll() {
    setAllBusy(true);
    setAllError(null);
    try {
      await api.logoutAll();
      await refresh(); // сессии больше нет: экран входа
    } catch (e) {
      setAllError(errorText(e));
      setAllBusy(false);
    }
  }

  const others = items?.filter((x) => !x.current).length ?? 0;

  return (
    <section className="card stack" aria-labelledby="sess-h">
      <div className="panel-title">
        <h2 id="sess-h">Сеансы</h2>
      </div>
      <p className="small muted">Где сейчас открыт ваш кабинет. Если видите незнакомое устройство, завершите этот сеанс и смените пароль.</p>
      {items && (
        <ul className="sessions-list">
          {items.map((s) => (
            <li key={s.id}>
              <div>
                <b>{s.device ?? "Устройство не определено"}</b> {s.current && <Badge tone="ok">Этот сеанс</Badge>}
                <p className="small muted">
                  Вход {s.method ? METHOD[s.method] ?? s.method : "до учета способа"}, {when(s.created_at)}. Последняя активность: {when(s.last_seen_at)}.
                </p>
              </div>
              {!s.current && (
                <button className="btn sm" onClick={() => void end(s.id)} disabled={ending !== null} aria-label={`Завершить сеанс: ${s.device ?? "устройство не определено"}`}>
                  {ending === s.id ? "Завершаем…" : "Завершить"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {loadError && <p className="small muted">Список сеансов сейчас не загрузился. Выйти на всех устройствах можно и без него.</p>}
      {error && <Banner kind="crit">{error}</Banner>}
      {allError && <Banner kind="crit">{allError}</Banner>}
      {!confirmAll ? (
        <div className="row">
          <button className="btn" onClick={() => setConfirmAll(true)}>
            Выйти на всех устройствах
          </button>
        </div>
      ) : (
        <Banner kind="warn">
          <b>Закрыть все сессии?</b> Вы выйдете и здесь{others > 0 ? `, и еще на ${others} ${others === 1 ? "устройстве" : "устройствах"}` : ""}.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" onClick={() => void logoutAll()} disabled={allBusy}>
              {allBusy ? "Закрываем…" : "Да, выйти везде"}
            </button>
            <button className="btn ghost sm" onClick={() => setConfirmAll(false)} disabled={allBusy}>
              Отмена
            </button>
          </span>
        </Banner>
      )}
    </section>
  );
}
