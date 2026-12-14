import { useState } from "react";
import { useApi } from "../api/context";
import type { BriefExports, BriefPublic, BriefRecipient } from "../api/types";
import { briefPublicProblems } from "../screens/BriefPublicCard";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeys";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totp";

/** Коды отказов просмотра и выгрузки (409 с сервера) словами. */
export function briefPublicErrorText(e: unknown): string {
  const code = typeof e === "object" && e && "code" in e ? String((e as { code: unknown }).code) : "";
  switch (code) {
    case "stale":
      return "Бриф изменился после того, как вы его открыли. Текст обновлен: просмотрите новую версию.";
    case "incomplete":
      return "Не заполнены обязательные поля брифа.";
    case "pii_found":
      return "Автопроверка нашла личные данные. Клиент должен их убрать.";
    case "not_approved":
      return "Эту версию еще никто не просмотрел: сначала отметьте «Просмотрено».";
    case "deletion_pending":
      return "Клиент подал заявку на удаление данных: просмотр и выгрузка брифа закрыты.";
    case "no_brief":
      return "Клиент еще не заполнял бриф.";
    case "bad_recipient":
      return "Выберите, куда выгружается файл.";
    case "recipient_not_allowed":
      return "Бриф внешнего клиента нельзя класть в публичный репозиторий ech: выберите ech-content.";
    case "copy_already_deleted":
      return "Эта копия уже отмечена удаленной.";
    case "reauth_required":
      return REAUTH_TEXT;
    default:
      return aiKeyErrorText(e);
  }
}

/** Облачный бриф клиента для владельца (Issue #96, решение 20): просмотр, отметка «просмотрено», выгрузка текста файла
 * content/<клиент>/brief-public.md. Просмотр и выгрузка только у super_admin, остальным сервер ответит 403. */
export default function BriefPublicPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientBriefPublic(clientId), [api, clientId]);
  const [view, setView] = useState<BriefPublic | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exported, setExported] = useState<string | null>(null);
  const [recipient, setRecipient] = useState<BriefRecipient | null>(null);
  const journal = useAsync(() => api.getClientBriefExports(clientId), [api, clientId]);
  const [jview, setJview] = useState<BriefExports | null>(null);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем облачный бриф" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить облачный бриф" hint={briefPublicErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const problems = briefPublicProblems(v);

  async function run(kind: "approve" | "export") {
    setBusy(true);
    setError(null);
    try {
      const r = kind === "approve" ? await api.approveClientBriefPublic(clientId, v.full_sha) : await api.exportClientBriefPublic(clientId, v.full_sha, recipient!);
      setView(r);
      if (kind === "export") {
        setExported(r.text);
        setJview(null);
        journal.reload();
      }
    } catch (e) {
      setError(briefPublicErrorText(e));
      if (typeof e === "object" && e && "code" in e && ["stale", "deletion_pending"].includes(String((e as { code: unknown }).code))) {
        setView(null);
        q.reload();
      }
    } finally {
      setBusy(false);
    }
  }

  async function markDeleted(exportId: string) {
    setBusy(true);
    setError(null);
    try {
      setJview(await api.markBriefCopyDeleted(exportId));
    } catch (e) {
      setError(briefPublicErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  const j = jview ?? (journal.status === "ready" ? journal.data : null);

  return (
    <section className="card" aria-labelledby="bp-title">
      <div className="panel-title">
        <h2 id="bp-title">Облачный бриф: {name}</h2>
        {v.ready ? <Badge tone="ok">Готов</Badge> : <Badge tone="warn">Не готов</Badge>}
      </div>
      {v.deletion_pending && <Banner kind="crit">Клиент подал заявку на удаление данных, выгрузка закрыта. Бриф можно только читать: отметка «Просмотрено» и выгрузка файла недоступны, пока заявка не отозвана или не отклонена.</Banner>}
      {problems.length > 0 && (
        <Banner kind="warn">
          <ul>
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Banner>
      )}
      <p className="small">
        Версия {v.sha}. Просмотр: {v.approved ? `пройден ${v.approved_at ? fmtDate(v.approved_at) : ""}` : "не пройден для этой версии"}. Выгрузка:{" "}
        {v.exported_at ? `${fmtDate(v.exported_at)}, версия ${v.exported_sha ?? "нет данных"}` : "еще не выгружался"}.
      </p>
      <p className="small muted">Прочтите текст целиком: имя человека, название клиента клиента или адрес без шаблона автопроверка может пропустить.</p>
      <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{v.text}</pre>
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <fieldset className="small">
        <legend>Куда выгружается файл (схема полей, версия {v.schema_version ?? "нет данных"})</legend>
        {(j?.recipients ?? []).map((r) => (
          <label key={r.id} className="row">
            <input type="radio" name="bp-recipient" value={r.id} checked={recipient === r.id} onChange={() => setRecipient(r.id)} />
            {r.label}
          </label>
        ))}
        {j && j.recipients.length === 0 && <span className="muted">Сервер не прислал список получателей.</span>}
      </fieldset>
      <div className="row">
        <button className="btn primary sm" disabled={busy || v.deletion_pending || !v.ready || v.approved} onClick={() => void run("approve")}>
          Просмотрено
        </button>
        <button className="btn sm" disabled={busy || v.deletion_pending || !v.ready || !v.approved || !recipient} onClick={() => void run("export")}>
          Выгрузить файл
        </button>
        <button className="btn ghost sm" disabled={busy} onClick={onClose}>
          Закрыть
        </button>
      </div>
      {exported !== null && (
        <>
          <p className="small">
            Сохраните как <code>content/&lt;клиент&gt;/brief-public.md</code> без изменений (лучше кнопкой «Скачать файл»: копирование из браузера меняет концы строк): хеш файла (первые 12 знаков sha256) должен совпасть с версией {v.sha}.
          </p>
          <a className="btn sm" href={`data:text/markdown;charset=utf-8,${encodeURIComponent(exported)}`} download="brief-public.md">
            Скачать файл
          </a>
          <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{exported}</pre>
        </>
      )}
      <h3>Журнал выгрузки</h3>
      {journal.status === "loading" && <LoadingBlock rows={1} label="Загружаем журнал выгрузки" />}
      {journal.status === "error" && <ErrorState title="Не удалось загрузить журнал выгрузки" hint={briefPublicErrorText(journal.error)} onRetry={journal.retry} />}
      {j && j.items.length === 0 && <p className="small muted">Бриф этого клиента еще не выгружался.</p>}
      {j && j.items.length > 0 && (
        <>
          <p className="small">
            Копий вне России, не отмеченных удаленными: {j.outstanding}. Удалив файл у получателя вместе с историей, отметьте последнюю выгрузку: отметка закроет и более ранние тому же получателю.
          </p>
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
              {j.items.map((e) => (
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
                    ) : (
                      <button className="btn ghost sm" disabled={busy} onClick={() => void markDeleted(e.id)}>
                        Копия удалена
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  );
}
