import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type ThreadsConnection } from "../api/types";
import { useMe } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, toast } from "../ui/kit";

/** Управление доступом к Threads в текущем проекте. */
export function ThreadsAccess() {
  return isOwner(useMe()) ? <OwnerThreadsAccess /> : null;
}

function OwnerThreadsAccess() {
  const api = useApi();
  const [params, setParams] = useSearchParams();
  const [state, setState] = useState<ThreadsConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);

  useEffect(() => {
    let alive = true;
    api.getThreadsConnection().then(
      (value) => { if (alive) setState(value); },
      (e: unknown) => { if (alive) setError(errorText(e)); },
    );
    return () => { alive = false; };
  }, [api]);

  useEffect(() => {
    const result = params.get("threads");
    if (result !== "connected" && result !== "error") return;
    setNotice(result === "connected" ? "Threads подключен. Проверьте состояние ниже." : "Не удалось подключить Threads. Попробуйте еще раз.");
    const rest = new URLSearchParams(params);
    rest.delete("threads");
    setParams(rest, { replace: true });
  }, [params, setParams]);

  async function connect() {
    setBusy(true);
    setError(null);
    try {
      window.location.assign(await api.startThreadsConnect());
    } catch (e) {
      setError(e instanceof ApiRequestError && e.status === 503 ? "Подключение Threads сейчас недоступно. Попробуйте позже." : errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      await api.disconnectThreads();
      setConfirm(false);
      setState((previous) => previous && { ...previous, connected: false, status: "disconnected", username: null });
      toast("Доступ к Threads отключен у нас");
      setState(await api.getThreadsConnection());
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="threads-h">
      <div className="panel-title">
        <h2 id="threads-h">Threads</h2>
        {state && <Badge tone={state.status === "connected" ? "ok" : state.status === "needs_action" ? "warn" : undefined}>
          {state.status === "connected" ? "Подключен" : state.status === "needs_action" ? "Нужно действие" : "Не подключен"}
        </Badge>}
      </div>
      <p className="small muted">Подключите учетную запись Threads к этому проекту. Подключение само по себе не включает автоматическую отправку публикаций.</p>
      {notice && <Banner kind="info">{notice}</Banner>}
      {error && <Banner kind="crit">{error}</Banner>}
      {!state && !error && <p className="small muted">Загружаем…</p>}
      {state?.username && <p className="small">Учетная запись: {state.username}</p>}
      {state && !state.available && <p className="small muted">Подключение Threads сейчас недоступно.</p>}
      {state && !confirm && <div className="row">
        {state.available && (!state.connected || state.status === "needs_action") && (
          <button className="btn primary" disabled={busy} onClick={() => void connect()}>
            {state.connected ? "Подключить заново" : "Подключить Threads"}
          </button>
        )}
        {state.connected && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить Threads</button>}
      </div>}
      {confirm && <Banner kind="warn">
        <b>Отключить Threads?</b> Мы удалим сохраненный у нас доступ. Опубликованные записи останутся.
        <span className="row" style={{ marginTop: 10 }}>
          <button className="btn danger sm" disabled={busy} onClick={() => void disconnect()}>{busy ? "Отключаем…" : "Да, отключить"}</button>
          <button className="btn ghost sm" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
        </span>
      </Banner>}
    </section>
  );
}
