import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { AdminDeletion, AdminDeletionList } from "../api/types";
import { DELETION_STATUS } from "../screens/deletion";
import { Badge, Banner, fmtDate, useAsync } from "../ui/kit";
import { deletionAdminErrorText, HOLD_REASON, holdList } from "./deletion";
import { ActionError } from "./Totp";
import { useHashFold } from "./hashFold";
import { BriefExportsByRef } from "./BriefExports";

/**
 * Заявки клиентов на удаление аккаунта и данных (Issue #195, решение 79). Список видит раздел «Клиенты»; решение принимает
 * только суперадмин, одобрение со входом не старше 10 минут. Одобрение это отметка: ничего не удаляется, исполнение отдельным шагом по разрешению владельца.
 */
export function DeletionRequests({ onLoaded }: { onLoaded?: (data: AdminDeletionList | null) => void } = {}) {
  const api = useApi();
  const [version, setVersion] = useState(0);
  const q = useAsync(() => api.listDeletionRequests(), [api, version]);
  const [asking, setAsking] = useState<{ id: string; kind: "approve" | "decline" } | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiesFor, setCopiesFor] = useState<string | null>(null);
  const [reopening, setReopening] = useState<string | null>(null);

  // Перечитывание после решения не сворачивает блок: прежний ответ остается на экране.
  const [last, setLast] = useState<AdminDeletionList | null>(null);
  useEffect(() => {
    if (q.status === "ready") setLast(q.data);
    if (q.status !== "loading") onLoaded?.(q.status === "ready" ? q.data : null);
  }, [q, onLoaded]);

  const fold = useHashFold("deletion", !!last?.items.length || q.status === "error");
  if (q.status === "error") return <div id="deletion" ref={fold.failed}><Banner kind="crit">Заявки на удаление не загрузились: {deletionAdminErrorText(q.error)} <button className="btn sm" onClick={() => { fold.ask(); q.retry(); }}>Повторить</button></Banner></div>;
  const data = q.status === "ready" ? q.data : last;
  if (!data?.items.length) return null;
  const { counts, items, response_working_days, can_decide: canDecide } = data;
  const open = items.filter((d) => d.status === "new" || d.status === "approved");

  async function decide(d: AdminDeletion, kind: "approve" | "decline") {
    setBusy(true);
    setError(null);
    try {
      await api.decideDeletion(d.id, kind, note);
      setAsking(null);
      setNote("");
      setVersion((v) => v + 1);
    } catch (e) {
      setError(deletionAdminErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function reopen(d: AdminDeletion) {
    setBusy(true);
    setError(null);
    try {
      await api.reopenDeletion(d.id);
      setReopening(null);
      setVersion((v) => v + 1);
    } catch (e) {
      setError(deletionAdminErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="card cl-fold" id="deletion" ref={fold.ref} open={fold.open} onToggle={fold.onToggle}>
      <summary>
        <h2>Заявки на удаление данных</h2>
        {counts.new > 0 && <Badge tone="warn">Новых: {counts.new}</Badge>}
        {counts.approved > 0 && <Badge>Одобрено: {counts.approved}</Badge>}
        {items.some((d) => d.overdue) && <Badge tone="crit">Есть просроченные</Badge>}
      </summary>
      <div className="stack">
      <p className="small muted">
        Клиент просит удалить аккаунт и данные (152-ФЗ). Ответить нужно за {response_working_days} рабочих дней, праздники в счете не учтены. Пока заявка действует, у клиента останавливаются процессы (ниже: что стоит и что еще работает); кнопка «Снять паузу» эту остановку не снимает. Одобрение только отмечает заявку: данные не удаляются, удаление выполняется отдельным шагом по разрешению владельца.
        {!canDecide && " Решение принимает суперадмин."}
      </p>
      <ActionError error={error} onReauthDone={() => setError(null)} />
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead>
              <tr>
                <th>Клиент</th>
                <th>Подана</th>
                <th>Срок ответа</th>
                <th>Статус</th>
                <th>Решение</th>
              </tr>
            </thead>
            <tbody>
              {items.map((d) => {
                const st = DELETION_STATUS[d.status];
                return (
                  <tr key={d.id}>
                    <td className="card-title" data-label="Клиент">{d.client_name ?? "клиента уже нет"}</td>
                    <td className="nowrap" data-label="Подана">{fmtDate(d.created_at)}</td>
                    <td className="nowrap" data-label="Срок ответа">
                      {fmtDate(d.due_on)} {d.overdue && <Badge tone="crit">Просрочено</Badge>}
                    </td>
                    <td className="wide" data-label="Статус">
                      <Badge tone={st.tone}>{st.label}</Badge>
                      {d.note && <span className="xs muted"> {d.note}</span>}
                      {d.hold && d.hold.reason && (
                        <div className="xs" data-testid={`hold-${d.id}`}>
                          <div>
                            <strong>Остановка:</strong> {HOLD_REASON[d.hold.reason] ?? d.hold.reason}
                            {d.hold.level === "full" ? " (полная)" : " (частичная)"}
                          </div>
                          <div className="muted">Стоит: {holdList(d.hold.stopped)}.</div>
                          <div className="muted">Еще работает: {holdList(d.hold.running)}.</div>
                          {d.status === "new" && d.overdue_from && !d.overdue && (
                            <div className="muted">Остановка станет полной с {fmtDate(d.overdue_from)}, если решения не будет.</div>
                          )}
                          {d.decision_due_on && <div className="muted">Решение нужно не позже {fmtDate(d.decision_due_on)}.</div>}
                          {d.delete_by && <div className="muted">Удалить данные нужно до {fmtDate(d.delete_by)}.</div>}
                        </div>
                      )}
                      {d.brief_copies > 0 && (
                        <div className="xs">
                          <Badge tone="warn">Копии брифа вне России: {d.brief_copies}</Badge> исполнение не закончено, пока копии не удалены у получателя и не отмечены в журнале выгрузки{" "}
                          {d.client_ref && (
                            <button className="btn ghost sm" onClick={() => setCopiesFor(copiesFor === d.client_ref ? null : d.client_ref)}>
                              Журнал копий
                            </button>
                          )}
                        </div>
                      )}
                    </td>
                    <td className="wide" data-label="Решение">
                      {d.status === "new" && canDecide && asking?.id !== d.id && (
                        <span className="row">
                          <button className="btn sm" disabled={busy} onClick={() => { setAsking({ id: d.id, kind: "approve" }); setNote(""); setError(null); }}>
                            Одобрить
                          </button>
                          <button className="btn sm" disabled={busy} onClick={() => { setAsking({ id: d.id, kind: "decline" }); setNote(""); setError(null); }}>
                            Отклонить
                          </button>
                        </span>
                      )}
                      {d.status === "approved" && canDecide && reopening !== d.id && (
                        <button className="btn sm" disabled={busy} onClick={() => { setReopening(d.id); setError(null); }}>
                          Вернуть в рассмотрение
                        </button>
                      )}
                      {d.status === "approved" && canDecide && reopening === d.id && (
                        <span className="stack">
                          <span className="xs">
                            Остановка станет прежней (по сроку заявки), одобрение снимется. Доступы, отозванные при одобрении, не возвращаются: клиент подключит их заново.
                          </span>
                          <span className="row">
                            <button className="btn primary sm" disabled={busy} onClick={() => void reopen(d)}>
                              {busy ? "Возвращаем…" : "Да, вернуть"}
                            </button>
                            <button className="btn ghost sm" disabled={busy} onClick={() => setReopening(null)}>Отмена</button>
                          </span>
                        </span>
                      )}
                      {d.status === "new" && canDecide && asking?.id === d.id && (
                        <span className="stack">
                          <label className="xs" htmlFor={`del-note-${d.id}`}>
                            {asking.kind === "decline" ? "Причина отказа (обязательно, ее увидит клиент)" : "Комментарий (по желанию, его увидит клиент)"}
                          </label>
                          <input id={`del-note-${d.id}`} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
                          <span className="row">
                            <button
                              className={`btn sm ${asking.kind === "decline" ? "danger" : "primary"}`}
                              disabled={busy || (asking.kind === "decline" && !note.trim())}
                              onClick={() => void decide(d, asking.kind)}
                            >
                              {busy ? "Сохраняем…" : asking.kind === "decline" ? "Отклонить заявку" : "Одобрить заявку"}
                            </button>
                            <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(null)}>Отмена</button>
                          </span>
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      {copiesFor && <BriefExportsByRef key={copiesFor} clientRef={copiesFor} onChange={() => setVersion((x) => x + 1)} />}
      {open.length > 0 && <p className="xs faint">Действующих заявок: {open.length}.</p>}
      </div>
    </details>
  );
}
