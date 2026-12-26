import { useState } from "react";
import { useApi } from "../../api/context";
import type { AdminClient } from "../../api/types";
import { Badge } from "../../ui/kit";
import { aiKeyErrorText } from "../aiKeysModel";

/** Пауза публикаций клиента с причиной: одна и та же в строке списка и в карточке. start: паузу уже попросили кнопкой строки. */
export function ClientPause({ c, onChanged, start = false }: { c: Pick<AdminClient, "id" | "publishing_paused">; onChanged: () => void; start?: boolean }) {
  const api = useApi();
  const [ask, setAsk] = useState(start);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function setPause(pause: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (pause) await api.pauseClientPublishing(c.id, reason);
      else await api.resumeClientPublishing(c.id);
      setAsk(false);
      setReason("");
      onChanged();
    } catch (e) {
      setError(aiKeyErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="cl-action">
      <div>
        <b>Публикации статей</b>
        {c.publishing_paused ? (
          <p className="small">
            <Badge tone="warn">На паузе{c.publishing_paused.by === "admin" ? " (админ)" : c.publishing_paused.by === "client" ? " (клиент)" : ""}</Badge>{" "}
            <span className="muted">{c.publishing_paused.reason || "причина не указана"}</span>
          </p>
        ) : (
          <p className="small muted">Пауза не установлена. Паузу ставит админ или клиент.</p>
        )}
      </div>
      {c.publishing_paused ? (
        <button className="btn sm" disabled={busy} onClick={() => void setPause(false)}>
          {busy ? "Снимаем…" : "Снять паузу"}
        </button>
      ) : ask ? (
        <span className="stack">
          <label className="xs" htmlFor={`pause-${c.id}`}>Причина паузы (обязательно)</label>
          <input className="input" id={`pause-${c.id}`} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
          <span className="row">
            <button className="btn danger sm" disabled={busy || !reason.trim()} onClick={() => void setPause(true)}>
              {busy ? "Ставим…" : "Поставить"}
            </button>
            <button className="btn ghost sm" disabled={busy} onClick={() => setAsk(false)}>Отмена</button>
          </span>
        </span>
      ) : (
        <button className="btn sm" onClick={() => { setAsk(true); setReason(""); setError(null); }}>
          Поставить на паузу
        </button>
      )}
      {error && <p className="err" role="alert">{error}</p>}
    </div>
  );
}
