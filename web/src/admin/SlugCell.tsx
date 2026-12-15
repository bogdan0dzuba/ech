import { useState } from "react";
import { useApi } from "../api/context";
import type { AdminClient } from "../api/types";
import { lockedText, slugErrorText, slugProblem, SLUG_NOTE } from "./clientSlug";
import { ActionError } from "./Totp";

/** Slug клиента в списке (Issue #457): виден всем, у кого открыт раздел; переименовывает только суперадмин и только
 * пока к имени ничего не привязано. Причину запрета показываем словами, решение всегда у сервера. */
export function SlugCell({ client, canRename, onRenamed }: { client: AdminClient; canRename: boolean; onRenamed: () => void }) {
  const api = useApi();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const locked = lockedText(client.slug_locked);
  const problem = value ? slugProblem(value, client.slug) : null;

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await api.renameClientSlug(client.id, value);
      setEditing(false);
      onRenamed();
    } catch (e) {
      setError(slugErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (!editing) {
    return (
      <span className="stack">
        <code>{client.slug}</code>
        {canRename &&
          (locked ? (
            <span className="xs muted">{locked}</span>
          ) : (
            <button className="btn sm" onClick={() => { setEditing(true); setValue(client.slug); setError(null); }}>
              Переименовать
            </button>
          ))}
      </span>
    );
  }
  return (
    <span className="stack">
      <label className="xs" htmlFor={`slug-${client.id}`}>Новый slug</label>
      <input id={`slug-${client.id}`} value={value} maxLength={32} autoCapitalize="none" spellCheck={false} onChange={(e) => setValue(e.target.value)} />
      <span className="xs muted">{SLUG_NOTE}</span>
      {problem && <span className="xs" role="alert">{problem}</span>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <span className="row">
        <button className="btn primary sm" disabled={busy || !value || problem !== null} onClick={() => void save()}>
          {busy ? "Сохраняем…" : "Сохранить"}
        </button>
        <button className="btn ghost sm" disabled={busy} onClick={() => setEditing(false)}>Отмена</button>
      </span>
    </span>
  );
}
