import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type VkKeyState } from "../api/types";
import { Badge, Banner, ErrorState, LoadingBlock, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtDateTime } from "./aiKeysModel";
import { isReauth, notifyBotErrorText, REAUTH_TEXT } from "./notifyBotModel";
import { TotpReauth } from "./Totp";

function errorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "bad_key") return "Это не похоже на ключ ВКонтакте. Скопируйте его целиком.";
    if (e.code === "key_invalid") return "ВКонтакте не принял ключ. Скопируйте действующий.";
    if (e.code === "not_service_key") return "Этим ключом нельзя читать записи сообществ. Нужен сервисный ключ приложения, а не ключ сообщества.";
    if (e.code === "vk_unavailable") return "ВКонтакте не ответил, ключ не сохранен. Повторите через минуту.";
    if (e.code === "super_admin_only") return "Менять ключ может только суперадмин.";
  }
  return notifyBotErrorText(e);
}

/** Сервисный ключ ВКонтакте: по нему отчет для продаж видит, сколько записей у компании, а кабинет отклик на посты клиентов. Обратно сервер ключ не отдает. */
export default function VkKey({ canEdit }: { canEdit: boolean }) {
  const api = useApi();
  const alive = useAlive();
  const [state, setState] = useState<VkKeyState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [key, setKey] = useState("");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);

  const load = useCallback(() => {
    setLoadError(null);
    api.getVkKey().then((s) => alive.current && setState(s), (e) => alive.current && setLoadError(errorText(e)));
  }, [api, alive]);
  useEffect(load, [load]);

  async function act(work: () => Promise<VkKeyState>, done: string) {
    setBusy(true);
    setError(null);
    try {
      const next = await work();
      if (!alive.current) return;
      setState(next);
      setKey("");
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
    if (!key.trim()) setError("Вставьте ключ.");
    else void act(() => api.setVkKey(key.trim()), "Ключ ВКонтакте сохранен");
  };

  if (loadError) return <ErrorState title="Не удалось загрузить ключ ВКонтакте" hint={loadError} onRetry={load} />;
  if (!state) return <LoadingBlock rows={2} label="Загружаем ключ ВКонтакте" />;
  return (
    <section className="card stack" aria-labelledby="vk-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="vk-h">Ключ ВКонтакте</h2>
        <Badge tone={state.configured ? "ok" : undefined}>{state.configured ? "Подключен" : "Не подключен"}</Badge>
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        Нужен аудиту для продаж: с ним в отчете видно, сколько записей вышло в сообществе клиента за месяц. Только чтение. В готовых отчетах нажмите «Проверить заново». Еще с ним кабинет собирает просмотры и отклик на посты клиентов и узнает, какие записи в сообществах их ниши набирают больше обычного.
      </p>
      {state.configured && <p className="small" style={{ margin: 0 }}><span className="mono">{state.key_hint}</span>, сохранен {fmtDateTime(state.updated_at)}</p>}
      {canEdit && reauth && <TotpReauth text={REAUTH_TEXT} onDone={() => { setReauth(false); setError(null); }} />}
      {error && <Banner kind="crit">{error}</Banner>}
      {!canEdit ? <p className="small muted" style={{ margin: 0 }}>Менять ключ может только суперадмин.</p> : state.configured && !editing ? (
        <div className="row">
          <button className="btn sm" type="button" disabled={busy} onClick={() => setEditing(true)}>Заменить ключ</button>
          <button className="btn ghost sm" type="button" disabled={busy} onClick={() => void act(() => api.removeVkKey(), "Ключ удален")}>Удалить</button>
        </div>
      ) : (
        <form className="stack" onSubmit={save} noValidate>
          <div className="field">
            <label htmlFor="vk-key">Сервисный ключ доступа</label>
            <input id="vk-key" type="password" className="input" value={key} maxLength={512} autoComplete="new-password" spellCheck={false}
              data-lpignore="true" data-1p-ignore="true" aria-describedby="vk-key-h" onChange={(e) => setKey(e.target.value)} />
            <span id="vk-key-h" className="hint">Кабинет VK ID, приложение Echo AI, рядом с защищенным ключом. Никому его не пересылайте: вставьте только сюда.</span>
          </div>
          <div className="row">
            <button type="submit" className="btn admin" disabled={busy}>{busy ? "Проверяем…" : "Проверить и сохранить"}</button>
            {state.configured && <button type="button" className="btn ghost" disabled={busy} onClick={() => { setEditing(false); setKey(""); setError(null); }}>Отмена</button>}
          </div>
        </form>
      )}
    </section>
  );
}
