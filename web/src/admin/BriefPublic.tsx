import { useState } from "react";
import { useApi } from "../api/context";
import type { BriefExports, BriefPublic, BriefRecipient } from "../api/types";
import { briefChangedAfterExport, briefPublicProblems } from "../screens/BriefPublicCard";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";
import { ActionError } from "./Totp";
import { BriefExportsTable } from "./BriefExports";
import { REAUTH_TEXT } from "./totpModel";

/** Коды отказов просмотра и выгрузки (409 с сервера) словами. */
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
      return "Клиент подал заявку на удаление данных: одобрение и выгрузка брифа закрыты.";
    case "no_brief":
      return "Клиент еще не заполнял бриф.";
    case "bad_recipient":
      return "Выберите, куда выгрузить файл.";
    case "recipient_not_allowed":
      return "Бриф внешнего клиента выгружается только в ech-content, не в публичный ech.";
    case "reauth_required":
      return REAUTH_TEXT;
    default:
      return aiKeyErrorText(e);
  }
}

/** Облачный бриф клиента для владельца (Issue #96, решение 20): просмотр, одобрение (кнопка «Одобрить»), выгрузка текста файла
 * content/<клиент>/brief-public.md. Просмотр и выгрузка только у super_admin, остальным сервер ответит 403. */
/** Папка клиента со случайным slug (c-xxxxxxxx, client_slug.RANDOM_RE). Выгрузку не закрываем: сервер в начале выгрузки сам
 * заменяет случайный slug именем из адреса сайта (решение 825, client_slug.auto_assign), а slug с привязками не меняется вовсе.
 * Панель только предупреждает, под каким именем может лечь файл (Issue #696). */
export const RANDOM_SLUG_PATH = /^content\/c-[0-9a-f]{8}\//;

export default function BriefPublicPanel({ clientId, onClose }: { clientId: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientBriefPublic(clientId), [api, clientId]);
  const [view, setView] = useState<BriefPublic | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reading, setReading] = useState(false);
  const [exported, setExported] = useState<string | null>(null);
  const [recipient, setRecipient] = useState<BriefRecipient | null>(null);
  const journal = useAsync(() => api.getClientBriefExports(clientId), [api, clientId]);
  const [jview, setJview] = useState<BriefExports | null>(null);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем облачный бриф" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить облачный бриф" hint={briefPublicErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const problems = briefPublicProblems(v);
  const changed = briefChangedAfterExport(v);
  const randomSlug = v.path !== null && RANDOM_SLUG_PATH.test(v.path);

  async function run(kind: "approve" | "export") {
    setBusy(true);
    setError(null);
    try {
      const r = kind === "approve" ? await api.approveClientBriefPublic(clientId, v.full_sha) : await api.exportClientBriefPublic(clientId, v.full_sha, recipient!);
      setView(r);
      if (kind === "approve") setReading(false);
      if (kind === "export") {
        setExported(r.text);
        setJview(null);
        journal.reload();
      }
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

  const j = jview ?? (journal.status === "ready" ? journal.data : null);

  return (
    <section className="card stack" aria-labelledby="bp-title">
      <div className="panel-title">
        <h2 id="bp-title">Сведения о компании</h2>
        {v.approved && v.ready ? <Badge tone="ok">Одобрены</Badge> : v.ready ? <Badge tone="warn">Ждут одобрения</Badge> : <Badge tone="warn">Не готовы</Badge>}
      </div>
      {v.deletion_pending && <Banner kind="crit">Клиент подал заявку на удаление данных, выгрузка закрыта. Бриф можно только читать: кнопки «Одобрить» и «Выгрузить файл» недоступны, пока заявка не отозвана или не отклонена.</Banner>}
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
          ? !v.approved && <button className="btn primary sm" disabled={busy || v.deletion_pending || !v.ready} onClick={() => void run("approve")}>Одобрить</button>
          : <button className={v.approved || !v.ready ? "btn sm" : "btn primary sm"} onClick={() => setReading(true)}>{v.approved || !v.ready || v.deletion_pending ? "Посмотреть текст" : "Прочитать и одобрить"}</button>}
        <button className="btn ghost sm" disabled={busy} onClick={onClose}>
          Закрыть
        </button>
      </div>
      <details className="small">
        <summary>Выгрузка файла и версии</summary>
        <div className="stack" style={{ marginTop: 12 }}>
          {randomSlug && (
            <Banner kind="info">
              Имя папки клиента пока случайное (c-xxxxxxxx). При выгрузке оно само сменится на имя по адресу сайта, если сайт сохранен, имя свободно и у клиента еще нет статей, блога и выгрузок брифа. Иначе файл ляжет в папку со случайным именем. Нужно свое имя: до выгрузки нажмите «Переименовать» в строке «Папка статей».
            </Banner>
          )}
          <p>
            {v.exported_at ? `Файл выгружен ${fmtDate(v.exported_at)}, версия ${v.exported_sha ?? "нет данных"}` : "Файл еще не выгружался"}. Версия брифа {v.sha}, схема полей {v.schema_version ?? "нет данных"}.
          </p>
          <fieldset>
            <legend>Выгрузить файл вручную (нужно, только если кладете бриф в репозиторий сами)</legend>
            {(j?.recipients ?? []).map((r) => (
              <label key={r.id} className="row">
                <input type="radio" name="bp-recipient" value={r.id} checked={recipient === r.id} onChange={() => setRecipient(r.id)} />
                {r.label}
              </label>
            ))}
            {j && j.recipients.length === 0 && <span className="muted">Сервер не прислал список получателей.</span>}
            <div className="row">
              <button className="btn sm" disabled={busy || v.deletion_pending || !v.ready || !v.approved || !recipient} onClick={() => void run("export")}>
                Выгрузить файл
              </button>
            </div>
          </fieldset>
          {exported !== null && (
            <>
              <p>
                Скачайте файл и положите его без правок в репозиторий по пути <code>{v.path ?? "content/<slug клиента>/brief-public.md"}</code>. Не копируйте текст со страницы: так меняются концы строк, и версия файла перестанет совпадать с {v.sha}.
              </p>
              <a className="btn sm" href={`data:text/markdown;charset=utf-8,${encodeURIComponent(exported)}`} download="brief-public.md">
                Скачать файл
              </a>
            </>
          )}
          <h3>Выгрузки файла</h3>
          {journal.status === "loading" && <LoadingBlock rows={1} label="Загружаем журнал выгрузки" />}
          {journal.status === "error" && <ErrorState title="Не удалось загрузить журнал выгрузки" hint={briefPublicErrorText(journal.error)} onRetry={journal.retry} />}
          {j && <BriefExportsTable data={j} onChange={setJview} />}
        </div>
      </details>
    </section>
  );
}
