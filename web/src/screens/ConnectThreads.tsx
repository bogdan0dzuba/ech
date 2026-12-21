import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { activeProject, subscribeActiveProject } from "../api/project";
import { ApiRequestError, type ThreadsConnection } from "../api/types";
import { useMe } from "../auth/session";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner } from "../ui/kit";

const RETURN_KEY = "echo.threads.return.v1";
const RETURN_TTL = 15 * 60 * 1000;

function rememberThreads(project: string) {
  try {
    sessionStorage.setItem(RETURN_KEY, JSON.stringify({ project, at: Date.now() }));
  } catch { /* Без хранилища результат проверяется вручную. */ }
}

function takeThreads(project: string): boolean {
  try {
    const raw = sessionStorage.getItem(RETURN_KEY);
    sessionStorage.removeItem(RETURN_KEY);
    if (!raw) return false;
    const value = JSON.parse(raw) as { project?: unknown; at?: unknown };
    return value.project === project && typeof value.at === "number" && Date.now() >= value.at && Date.now() - value.at <= RETURN_TTL;
  } catch { return false; }
}

/** Управление доступом к Threads в текущем проекте. */
export function ThreadsAccess({ onConnectionChanged }: { onConnectionChanged?: () => void }) {
  const me = useMe();
  const project = useSyncExternalStore(subscribeActiveProject, activeProject, activeProject);
  return isOwner(me) && !me.support && project === me.client.id
    ? <OwnerThreadsAccess key={project} project={project} onConnectionChanged={onConnectionChanged} />
    : null;
}

function OwnerThreadsAccess({ project, onConnectionChanged }: { project: string; onConnectionChanged?: () => void }) {
  const api = useApi();
  const [params, setParams] = useSearchParams();
  const [state, setState] = useState<ThreadsConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const alive = useRef(false);
  const returning = useRef<"connected" | "error" | null>(null);

  function current() { return alive.current && activeProject() === project; }

  useEffect(() => {
    alive.current = true;
    if (current()) {
      api.getThreadsConnection().then(
        (value) => {
          if (!current()) return;
          setState(value);
          if (returning.current === "connected") {
            setNotice(value.connected && value.status === "connected"
              ? "Threads подключен. Проверьте состояние ниже."
              : "Подключение Threads не подтверждено. Проверьте состояние ниже.");
          }
        },
        (e: unknown) => { if (current()) setError(errorText(e)); },
      );
    }
    return () => { alive.current = false; };
  }, [api, project, attempt]);

  useEffect(() => {
    const result = params.get("threads");
    if (result === null || !current()) return;
    const valid = takeThreads(project);
    if (result === "error") setNotice("Не удалось подключить Threads. Попробуйте еще раз.");
    else if (result === "connected" && valid) {
      returning.current = "connected";
      // Ответ GET мог прийти раньше обработки параметра.
      if (state) setNotice(state.connected && state.status === "connected"
        ? "Threads подключен. Проверьте состояние ниже."
        : "Подключение Threads не подтверждено. Проверьте состояние ниже.");
    }
    const rest = new URLSearchParams(params);
    rest.delete("threads");
    setParams(rest, { replace: true });
  }, [params, setParams, project, state]);

  async function connect() {
    if (!current() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const url = await api.startThreadsConnect();
      if (!current()) return;
      rememberThreads(project);
      window.location.assign(url);
    } catch (e) {
      if (current()) setError(e instanceof ApiRequestError && e.status === 503 ? "Подключение Threads сейчас недоступно. Попробуйте позже." : errorText(e));
    } finally {
      if (current()) setBusy(false);
    }
  }

  async function disconnect() {
    if (!current() || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.disconnectThreads();
      if (!current()) return;
      setConfirm(false);
      setState((previous) => previous && { ...previous, connected: false, status: "disconnected", username: null });
      onConnectionChanged?.();
      setNotice("Доступ к Threads отключен у нас.");
      const value = await api.getThreadsConnection();
      if (current()) setState(value);
    } catch (e) {
      if (current()) setError(errorText(e));
    } finally {
      if (current()) setBusy(false);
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
      {!state && error && <button className="btn" onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Повторить загрузку</button>}
      {!state && !error && <p className="small muted">Загружаем…</p>}
      {state?.username && <p className="small">Учетная запись: {state.username}</p>}
      {state && !state.available && <p className="small muted">Подключение Threads сейчас недоступно.</p>}
      {state && !confirm && <div className="row">
        {state.available && (!state.connected || state.status === "needs_action") && (
          <button className="btn primary" disabled={busy} onClick={() => void connect()}>
            {state.connected ? "Подключить заново" : "Подключить Threads"}
          </button>
        )}
        {(state.connected || state.status === "needs_action") && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить Threads</button>}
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
