import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type ThreadsAppState } from "../api/types";
import { useAlive } from "../ui/useAlive";
import { Badge, Banner, ErrorState, LoadingBlock, toast } from "../ui/kit";
import { fmtDateTime } from "./aiKeysModel";
import { isReauth, notifyBotErrorText, REAUTH_TEXT } from "./notifyBotModel";
import { TotpReauth } from "./Totp";

function errorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "app_format") return "Это не похоже на номер и секрет приложения. Скопируйте оба целиком из раздела Threads.";
    if (e.code === "super_admin_only") return "Менять приложение может только суперадмин.";
  }
  return notifyBotErrorText(e);
}

/** Приложение Echo AI в Meta: через него владельцы подключают профили Threads. Секрет сервер обратно не отдает. */
export default function ThreadsApp({ canEdit }: { canEdit: boolean }) {
  const api = useApi();
  const alive = useAlive();
  const [state, setState] = useState<ThreadsAppState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [appId, setAppId] = useState("");
  const [secret, setSecret] = useState("");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);

  const load = useCallback(() => {
    setLoadError(null);
    api.getThreadsApp().then((s) => alive.current && setState(s), (e) => alive.current && setLoadError(errorText(e)));
  }, [api, alive]);
  useEffect(load, [load]);

  async function act(work: () => Promise<ThreadsAppState>, done: string) {
    setBusy(true);
    setError(null);
    try {
      const next = await work();
      if (!alive.current) return;
      setState(next);
      setAppId("");
      setSecret("");
      setEditing(false);
      toast(done);
    } catch (e) {
      if (!alive.current) return;
      if (isReauth(e)) setReauth(true);
      setError(errorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  const save = (ev: FormEvent) => {
    ev.preventDefault();
    if (!appId.trim() || !secret.trim()) setError("Заполните номер и секрет приложения.");
    else void act(() => api.setThreadsApp(appId.trim(), secret.trim()), "Приложение Threads сохранено");
  };

  if (loadError) return <ErrorState title="Не удалось загрузить приложение Threads" hint={loadError} onRetry={load} />;
  if (!state) return <LoadingBlock rows={2} label="Загружаем приложение Threads" />;
  return (
    <section className="card stack" aria-labelledby="threads-app-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="threads-app-h">Приложение Threads</h2>
        <Badge tone={state.configured ? "ok" : undefined}>{state.configured ? "Подключено" : "Не подключено"}</Badge>
      </div>
      <p className="small muted" style={{ margin: 0 }}>Через него в «Подключениях» подключают профили Threads для постов о новых статьях.</p>
      <p className="small" style={{ margin: 0 }}>
        Адрес возврата для приложения Meta: <span className="mono" style={{ overflowWrap: "anywhere" }}>{state.redirect_uri}</span>
      </p>
      {state.configured && <p className="small" style={{ margin: 0 }}>Номер <span className="mono">{state.app_id}</span>, сохранено {fmtDateTime(state.updated_at)}</p>}
      {canEdit && reauth && <TotpReauth text={REAUTH_TEXT} onDone={() => { setReauth(false); setError(null); }} />}
      {error && <Banner kind="crit">{error}</Banner>}
      {!canEdit ? <p className="small muted" style={{ margin: 0 }}>Менять приложение может только суперадмин.</p> : state.configured && !editing ? (
        <div className="row">
          <button className="btn sm" type="button" disabled={busy} onClick={() => setEditing(true)}>Заменить</button>
          <button className="btn ghost sm" type="button" disabled={busy} onClick={() => void act(() => api.removeThreadsApp(), "Приложение удалено")}>Удалить</button>
        </div>
      ) : (
        <form className="stack" onSubmit={save} noValidate>
          <div className="field">
            <label htmlFor="threads-app-id">Threads App ID</label>
            <input id="threads-app-id" className="input" inputMode="numeric" value={appId} maxLength={64} autoComplete="off" spellCheck={false}
              aria-describedby="threads-app-hint" onChange={(e) => setAppId(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="threads-app-secret">Threads App Secret</label>
            <input id="threads-app-secret" type="password" className="input" value={secret} maxLength={300} autoComplete="new-password" spellCheck={false}
              data-lpignore="true" data-1p-ignore="true" aria-describedby="threads-app-hint" onChange={(e) => setSecret(e.target.value)} />
            <span id="threads-app-hint" className="hint">Оба значения в настройках именно Threads, а не всего приложения. Никому их не пересылайте: вставьте только сюда.</span>
          </div>
          <div className="row">
            <button type="submit" className="btn admin" disabled={busy}>{busy ? "Сохраняем…" : "Сохранить"}</button>
            {state.configured && <button type="button" className="btn ghost" disabled={busy} onClick={() => { setEditing(false); setAppId(""); setSecret(""); setError(null); }}>Отмена</button>}
          </div>
        </form>
      )}
    </section>
  );
}
