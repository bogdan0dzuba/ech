import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type ManualMark } from "../api/types";
import { Banner, ErrorState, fmtDate, useAsync } from "../ui/kit";
import { attentionErrorText, CHANNEL_LABEL, safeHttpsUrl } from "./attentionModel";
import { ActionError } from "./Totp";

const MAX_REASON = 500;

function errorText(e: unknown): string {
  if (e instanceof ApiRequestError && e.code === "reason_required") return "Напишите причину отмены.";
  if (e instanceof ApiRequestError && e.code === "not_marked") return "Эту отметку уже отменили.";
  return attentionErrorText(e);
}

/** Отметки «вышло», поставленные человеком в ручной публикации и в «Ждет решения» (Issue #426): ошибочную сотрудник отменяет с причиной. Нет отметок: раздела нет. */
export default function ManualMarksPanel({ clientId }: { clientId: string }) {
  const api = useApi();
  const q = useAsync(() => api.listManualMarks(clientId), [api, clientId]);
  const [gone, setGone] = useState<string[]>([]);
  const [asking, setAsking] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  if (q.status === "loading") return null;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить ручные отметки «вышло»" hint={errorText(q.error)} onRetry={q.retry} />;
  const marks = q.data.filter((m) => !gone.includes(m.id));
  if (!marks.length && !done) return null;

  async function undo(m: ManualMark) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const { status, sent_channels } = await api.undoManualMark(clientId, m.id, reason.trim());
      setGone((ids) => [...ids, m.id]);
      setAsking(null);
      setReason("");
      setDone(`Отметка отменена: «${m.title}» ${status === "unknown" ? "снова в «Ждет решения»" : "снова ждет ручной публикации"}.${sent_channels.length ? ` Посты со ссылкой на прежний адрес уже вышли (${sent_channels.map((c) => CHANNEL_LABEL[c]).join(", ")}): проверьте их.` : ""}`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Отметки «вышло» вручную">
      <h3>Отметки «вышло» вручную</h3>
      {done && <div role="status"><Banner>{done}</Banner></div>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {marks.length > 0 && (
        <div className="table-wrap cards">
          <table className="t t-cards">
            <thead>
              <tr><th>Статья</th><th>Где</th><th>Когда</th><th>Если отметили по ошибке</th></tr>
            </thead>
            <tbody>
              {marks.map((m) => {
                const href = safeHttpsUrl(m.url);
                return (
                  <tr key={m.id}>
                    <td data-label="Статья" className="card-title">{href ? <a href={href} target="_blank" rel="noopener noreferrer">{m.title}</a> : m.title}</td>
                    <td data-label="Где">{CHANNEL_LABEL[m.channel]}</td>
                    <td data-label="Когда" className="nowrap">{m.published_at ? fmtDate(m.published_at) : "нет данных"}</td>
                    <td data-label="Если отметили по ошибке" className="wide">
                      {asking === m.id ? (
                        <form className="stack" onSubmit={(e) => { e.preventDefault(); void undo(m); }}>
                          <label className="stack small">
                            Почему отменяем
                            <input className="input" value={reason} maxLength={MAX_REASON} autoComplete="off" onChange={(e) => setReason(e.target.value)} />
                          </label>
                          <span className="row">
                            <button className="btn primary sm" disabled={busy || !reason.trim()}>{busy ? "Отменяем…" : "Подтвердить отмену"}</button>
                            <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Не отменять</button>
                          </span>
                        </form>
                      ) : (
                        <button className="btn sm" disabled={busy} onClick={() => { setAsking(m.id); setReason(""); setError(null); setDone(null); }}>Отменить отметку</button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
