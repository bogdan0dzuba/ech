import { useState } from "react";
import { useApi } from "../api/context";
import type { BriefExports } from "../api/types";
import { ApiRequestError } from "../api/types";
import { Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import { REAUTH_TEXT } from "./totpModel";
import { ActionError } from "./Totp";

/** Отказы отметки копии словами. */
export function briefExportErrorText(e: unknown): string {
  const code = e instanceof ApiRequestError ? e.code : typeof e === "object" && e && "code" in e ? String((e as { code: unknown }).code) : "";
  switch (code) {
    case "copy_already_deleted":
      return "Эта копия уже отмечена удаленной.";
    case "reauth_required":
      return REAUTH_TEXT;
    case "not_found":
      return "Такой выгрузки нет.";
    default:
      return aiKeyErrorText(e);
  }
}

/**
 * Журнал выгрузки облачного брифа (Issue #371, решение 87): что, кому, по какому пути, удалена ли копия у получателя.
 * Кнопка «Копия удалена» только у super_admin (can_mark с сервера) и только после подтверждения: отметка необратима и
 * закрывает эту и более ранние выгрузки тому же получателю по тому же пути.
 */
export function BriefExportsTable({ data, onChange }: { data: BriefExports; onChange: (d: BriefExports) => void }) {
  const api = useApi();
  const [asking, setAsking] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function mark(id: string) {
    setBusy(true);
    setError(null);
    try {
      onChange(await api.markBriefCopyDeleted(id));
      setAsking(null);
    } catch (e) {
      setError(briefExportErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (data.items.length === 0) return <p className="small muted">Бриф этого клиента еще не выгружался.</p>;
  return (
    <>
      <p className="small">
        Копий вне России, не отмеченных удаленными: {data.outstanding}. Удалив файл у получателя вместе с историей, отметьте последнюю выгрузку по этому пути: отметка закроет и более ранние тому же получателю.
      </p>
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {asking && (
        <Banner kind="warn">
          <b>Копия удалена у получателя вместе с историей?</b> Отметку нельзя отменить: эта и более ранние выгрузки по тому же пути перестанут считаться копиями вне России.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn danger sm" disabled={busy} onClick={() => void mark(asking)}>
              {busy ? "Отмечаем…" : "Да, удалена"}
            </button>
            <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>
              Отмена
            </button>
          </span>
        </Banner>
      )}
      <table className="small">
        <thead>
          <tr>
            <th>Выгружен</th>
            <th>Версия</th>
            <th>Получатель</th>
            <th>Поля</th>
            <th>Копия</th>
          </tr>
        </thead>
        <tbody>
          {data.items.map((e) => (
            <tr key={e.id}>
              <td className="nowrap">{fmtDate(e.exported_at)}</td>
              <td>
                {e.sha}, схема {e.schema_version}
              </td>
              <td>
                {e.recipient}: <code>{e.path}</code>
              </td>
              <td>{e.fields.join(", ") || "нет данных"}</td>
              <td>
                {e.copy_deleted_at ? (
                  `удалена ${fmtDate(e.copy_deleted_at)}`
                ) : data.can_mark ? (
                  <button className="btn ghost sm" disabled={busy || asking !== null} onClick={() => setAsking(e.id)}>
                    Копия удалена
                  </button>
                ) : (
                  "не удалена"
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

/** Журнал по client_ref: работает и после удаления клиента (строка заявки на удаление хранит client_ref). */
export function BriefExportsByRef({ clientRef, onChange }: { clientRef: string; onChange?: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getBriefExportsByRef(clientRef), [api, clientRef]);
  const [view, setView] = useState<BriefExports | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={1} label="Загружаем журнал копий брифа" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить журнал копий брифа" hint={briefExportErrorText(q.error)} onRetry={q.retry} />;
  return (
    <section className="card" aria-label="Журнал копий брифа">
      <h3>Журнал копий облачного брифа</h3>
      <BriefExportsTable
        data={view ?? q.data}
        onChange={(d) => {
          setView(d);
          onChange?.();
        }}
      />
    </section>
  );
}
