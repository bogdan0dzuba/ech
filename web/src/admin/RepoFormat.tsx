import { useState } from "react";
import { useApi } from "../api/context";
import type { AdminRepoAccess, AdminRepoFormat, AdminRepoFormatSuggestion } from "../api/types";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { PRODUCT_SIGN, repoFormatErrorText, STATUS_TEXT, warningText } from "./repoFormatModel";

const TONE: Record<AdminRepoAccess["status"], "ok" | "warn" | "crit" | undefined> = {
  active: "ok",
  no_format: "warn",
  needs_action: "crit",
  none: undefined,
};

/** Формат статьи канала «репозиторий сайта» (этап 4а, Issue #754): сервер предлагает формат по репозиторию клиента,
 * админ правит и подтверждает. Без подтвержденного формата статьи клиента на сайт не уходят. Раздел «Клиенты». */
export default function RepoFormatPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientRepoAccess(clientId), [api, clientId]);
  const [view, setView] = useState<AdminRepoAccess | null>(null);
  const [hint, setHint] = useState<AdminRepoFormatSuggestion | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState<"suggest" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем доступ к репозиторию" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить доступ к репозиторию" hint={repoFormatErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;

  async function suggest() {
    setBusy("suggest");
    setError(null);
    setDone(null);
    try {
      const s = await api.suggestClientRepoFormat(clientId);
      setHint(s);
      if (s.format) setDraft(JSON.stringify(s.format, null, 2));
    } catch (e) {
      setError(repoFormatErrorText(e));
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    let parsed: AdminRepoFormat;
    try {
      parsed = JSON.parse(draft) as AdminRepoFormat;
    } catch {
      setError("Формат не разобрался как JSON: проверьте кавычки и запятые.");
      return;
    }
    setBusy("save");
    setError(null);
    setDone(null);
    try {
      setView(await api.setClientRepoFormat(clientId, parsed, hint?.repo || v.repo));
      setDone("Формат подтвержден. Статьи клиента пойдут на сайт запросом на слияние при следующем запуске публикатора.");
    } catch (e) {
      setError(repoFormatErrorText(e));
    } finally {
      setBusy(null);
    }
  }

  const canSuggest = v.status === "no_format" || v.status === "active";
  return (
    <section className="card stack" aria-labelledby="repo-format-title" data-testid="repo-format">
      <div className="panel-title">
        <h2 id="repo-format-title">Формат статьи на сайте: {name}</h2>
        <Badge tone={TONE[v.status]} plain={!TONE[v.status]}>
          {v.status === "active" ? "Подтвержден" : v.status === "no_format" ? "Не подтвержден" : v.status === "needs_action" ? "Доступ сломан" : "Нет доступа"}
        </Badge>
        <button className="btn ghost sm" onClick={onClose}>
          Закрыть
        </button>
      </div>
      <p className="small">{STATUS_TEXT[v.status]}</p>
      {v.repo && (
        <p className="small muted">
          Репозиторий: {v.repo}
          {v.checked_at ? `, доступ проверен ${fmtDate(v.checked_at)}` : ""}
        </p>
      )}
      {error && <Banner kind="crit">{error}</Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {v.format && (
        <details>
          <summary>Подтвержденный формат</summary>
          <pre className="small">{JSON.stringify(v.format, null, 2)}</pre>
        </details>
      )}
      {canSuggest && (
        <p className="small muted">
          Сервер прочитает репозиторий ключом клиента, только чтением: список файлов, package.json, настройки коллекций, образцы статей (только имена
          ключей frontmatter) и файлы сборки .github/workflows; проверит адрес одной существующей статьи и одного несуществующего адреса на сайте. Ничего не сохраняется, пока вы не нажмете «Подтвердить формат».
        </p>
      )}
      {canSuggest && (
        <div className="row">
          <button className="btn sm" disabled={busy !== null} onClick={() => void suggest()}>
            {busy === "suggest" ? "Читаем репозиторий…" : "Предложить формат"}
          </button>
        </div>
      )}
      {hint && (
        <div className="stack" data-testid="repo-format-hint">
          <p className="small">Предложение по репозиторию {hint.repo}.</p>
          {hint.warnings.length > 0 ? (
            <ul className="small">
              {hint.warnings.map((w) => (
                <li key={w}>{warningText(w)}</li>
              ))}
            </ul>
          ) : (
            <p className="small">Предупреждений нет.</p>
          )}
          <p className="small muted">
            Каталог: {hint.evidence.dir ?? "не найден"}
            {hint.evidence.dir && hint.evidence.files ? ` (${Object.entries(hint.evidence.files).map(([k, n]) => `${k}: ${n}`).join(", ")})` : ""}
            {"; "}адрес статьи {hint.evidence.url_confirmed === null ? "не проверялся" : hint.evidence.url_confirmed ? "подтвержден на сайте" : "не подтвержден"}
            {"; "}сборка по push: {hint.evidence.deploy_workflows.length > 0 ? hint.evidence.deploy_workflows.join(", ") : "не найдена"}
            {hint.evidence.workflows_total !== null && hint.evidence.workflows_read !== null && hint.evidence.workflows_read < hint.evidence.workflows_total
              ? ` (прочитано файлов сборки ${hint.evidence.workflows_read} из ${hint.evidence.workflows_total})`
              : ""}
            {hint.evidence.unparsed_workflows.length > 0 ? `; запуск не разобран: ${hint.evidence.unparsed_workflows.join(", ")}` : ""}
            {hint.evidence.unfilled_keys.length > 0 ? `; ключи, которые мы не заполняем: ${hint.evidence.unfilled_keys.join(", ")}` : ""}
            {hint.evidence.product_signs.length > 0 ? `; признаки кода продукта: ${hint.evidence.product_signs.map((x) => PRODUCT_SIGN[x] ?? x).join(", ")}` : ""}
          </p>
          {!hint.format && <p className="small">Сервер не смог предложить формат: впишите его вручную по образцу из docs/SITE-REPO.md, раздел 3.</p>}
        </div>
      )}
      {(hint || v.status === "no_format") && canSuggest && (
        <div className="stack">
          <label className="xs" htmlFor={`repo-format-${clientId}`}>
            Формат (JSON). Постоянные поля в «static» можно дописать, если схема сайта требует их (например, автор).
          </label>
          <textarea id={`repo-format-${clientId}`} rows={12} value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} />
          <div className="row">
            <button className="btn primary sm" disabled={busy !== null || !draft.trim()} onClick={() => void save()}>
              {busy === "save" ? "Сохраняем…" : "Подтвердить формат"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
