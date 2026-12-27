import { useState } from "react";
import { useApi } from "../api/context";
import type { BriefPublic } from "../api/types";
import { briefChangedAfterExport, briefPublicProblems } from "../screens/BriefPublicCard";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";

/** Коды отказов просмотра и одобрения (409 с сервера) словами. */
export function briefPublicErrorText(e: unknown): string {
  const code = typeof e === "object" && e && "code" in e ? String((e as { code: unknown }).code) : "";
  switch (code) {
    case "stale":
      return "Бриф изменился, пока был открыт. Показана новая версия: прочтите ее и одобрите.";
    case "incomplete":
      return "Клиент не заполнил обязательные поля брифа.";
    case "pii_found":
      return "В брифе есть личные данные. Клиент должен их убрать.";
    case "not_approved":
      return "Сначала одобрите эту версию брифа кнопкой «Одобрить».";
    case "deletion_pending":
      return "Клиент подал заявку на удаление данных: одобрение брифа закрыто.";
    case "no_brief":
      return "Клиент еще не заполнял бриф.";
    case "reauth_required":
      return REAUTH_TEXT;
    default:
      return aiKeyErrorText(e);
  }
}

/** Облачный бриф клиента для владельца (Issue #96, решение 20): просмотр и одобрение (кнопка «Одобрить»), только у super_admin,
 * остальным сервер ответит 403. Файл автору статей сервер передает сам; ручной выгрузки и журнала копий здесь нет, копию отмечают
 * удаленной из списка заявок на удаление (DeletionRequests). */
export default function BriefPublicPanel({ clientId, onClose }: { clientId: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientBriefPublic(clientId), [api, clientId]);
  const [view, setView] = useState<BriefPublic | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reading, setReading] = useState(false);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем облачный бриф" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить облачный бриф" hint={briefPublicErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const problems = briefPublicProblems(v);
  const changed = briefChangedAfterExport(v);

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      setView(await api.approveClientBriefPublic(clientId, v.full_sha));
      setReading(false);
    } catch (e) {
      setError(briefPublicErrorText(e));
      if (typeof e === "object" && e && "code" in e && ["stale", "deletion_pending"].includes(String((e as { code: unknown }).code))) {
        setView(null);
        setReading(false); // текст сменился: прочитать его нужно заново
        q.reload();
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="bp-title">
      <div className="panel-title">
        <h2 id="bp-title">Сведения о компании</h2>
        {v.approved && v.ready ? <Badge tone="ok">Одобрены</Badge> : v.ready ? <Badge tone="warn">Ждут одобрения</Badge> : <Badge tone="warn">Не готовы</Badge>}
      </div>
      {v.deletion_pending && <Banner kind="crit">Клиент подал заявку на удаление данных. Бриф можно только читать: одобрить нельзя, пока заявка не отозвана или не отклонена.</Banner>}
      {problems.length > 0 && (
        <Banner kind="warn">
          <ul>
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Banner>
      )}
      {(v.approved || (v.ready && !v.deletion_pending)) && (
        <p className="small">
          {v.approved
            ? `Одобрены ${v.approved_at ? fmtDate(v.approved_at) : ""}. ${v.deletion_pending ? "" : v.exported_at && !changed ? "По ним пишутся статьи." : !v.ready ? "" : "Уходят автору статей сами, обычно в течение часа."}`
            : "По этому тексту автор будет писать статьи. Одобряя, вы разрешаете передать текст автору за пределы России. Проверьте, что в нем нет имен людей, чужих компаний и адресов."}
          {changed && " Пока статьи пишутся по прежней версии."}
        </p>
      )}
      {reading && <pre className="small" tabIndex={0} aria-label="Текст о компании" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 320, overflowY: "auto", margin: 0 }}>{v.text}</pre>}
      <ActionError error={error} onReauthDone={() => setError(null)} />
      <div className="row">
        {/* одобряют только открытый текст: кнопка согласия появляется вместе с ним */}
        {reading
          ? !v.approved && <button className="btn primary sm" disabled={busy || v.deletion_pending || !v.ready} onClick={() => void approve()}>Одобрить</button>
          : <button className={v.approved || !v.ready ? "btn sm" : "btn primary sm"} onClick={() => setReading(true)}>{v.approved || !v.ready || v.deletion_pending ? "Посмотреть текст" : "Прочитать и одобрить"}</button>}
        <button className="btn ghost sm" disabled={busy} onClick={onClose}>
          Закрыть
        </button>
      </div>
    </section>
  );
}
