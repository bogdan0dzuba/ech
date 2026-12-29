import { useState } from "react";
import { useApi } from "../api/context";
import type { AdminRepoAccess, AdminRepoFormat, AdminRepoFormatSuggestion } from "../api/types";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { isHtmlBody, PRODUCT_SIGN, repoFormatErrorText, STATUS_TEXT, warningText } from "./repoFormatModel";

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
  const [checked, setChecked] = useState(false); // отметка о пробном файле нужна только телу html
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const edit = (text: string) => {
    setDraft(text);
    if (!isHtmlBody(text)) setChecked(false); // отметка относилась к прежнему телу html
  };
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем доступ к репозиторию" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить доступ к репозиторию" hint={repoFormatErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  // сохраненное предложение: его составил сервер, пока экран был открыт у клиента или у другого сотрудника
  const saved = hint || v.status !== "no_format" ? null : v.proposal;
  const shown = hint ?? saved;

  async function suggest() {
    setBusy("suggest");
    setError(null);
    setDone(null);
    try {
      const s = await api.suggestClientRepoFormat(clientId);
      setHint(s);
      setChecked(false); // проверяли прежний черновик, а не это предложение
      if (s.format) edit(JSON.stringify(s.format, null, 2));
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
      setView(await api.setClientRepoFormat(clientId, parsed, shown?.repo || v.repo, checked && isHtmlBody(draft)));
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
          ключей frontmatter) и файлы сборки .github/workflows; проверит адрес одной существующей статьи и одного несуществующего адреса на сайте. Формат не меняется, пока вы не нажмете «Подтвердить формат».
        </p>
      )}
      {canSuggest && (
        <div className="row">
          <button className="btn sm" disabled={busy !== null} onClick={() => void suggest()}>
            {busy === "suggest" ? "Читаем репозиторий…" : "Предложить формат"}
          </button>
        </div>
      )}
      {shown && canSuggest && (
        <div className="stack" data-testid="repo-format-hint">
          <p className="small">Предложение по репозиторию {shown.repo}{saved?.proposed_at ? ` от ${fmtDate(saved.proposed_at)}` : ""}.</p>
          {saved?.stale && <Banner kind="warn">Предложение устарело: ему больше недели или правила с тех пор изменились. Чтобы прочитать сайт заново, нажмите «Предложить формат».</Banner>}
          {shown.warnings.length > 0 ? (
            <ul className="small">
              {shown.warnings.map((w) => (
                <li key={w}>{warningText(w)}</li>
              ))}
            </ul>
          ) : (
            <p className="small">Предупреждений нет.</p>
          )}
          <p className="small muted">
            Каталог: {shown.evidence.dir ?? "не найден"}
            {shown.evidence.dir && shown.evidence.files ? ` (${Object.entries(shown.evidence.files).map(([k, n]) => `${k}: ${n}`).join(", ")})` : ""}
            {"; "}адрес статьи {shown.evidence.url_confirmed === null ? "не проверялся" : shown.evidence.url_confirmed ? "подтвержден на сайте" : "не подтвержден"}
            {"; "}сборка по push: {shown.evidence.deploy_workflows.length > 0 ? shown.evidence.deploy_workflows.join(", ") : "не найдена"}
            {shown.evidence.workflows_total !== null && shown.evidence.workflows_read !== null && shown.evidence.workflows_read < shown.evidence.workflows_total
              ? ` (прочитано файлов сборки ${shown.evidence.workflows_read} из ${shown.evidence.workflows_total})`
              : ""}
            {shown.evidence.unparsed_workflows.length > 0 ? `; запуск не разобран: ${shown.evidence.unparsed_workflows.join(", ")}` : ""}
            {shown.evidence.unfilled_keys.length > 0 ? `; ключи, которые мы не заполняем: ${shown.evidence.unfilled_keys.join(", ")}` : ""}
            {shown.evidence.product_signs.length > 0 ? `; признаки кода продукта: ${shown.evidence.product_signs.map((x) => PRODUCT_SIGN[x] ?? x).join(", ")}` : ""}
          </p>
          {!shown.format && <p className="small">Сервер не смог предложить формат: впишите его вручную по образцу из docs/SITE-REPO.md, раздел 3.</p>}
          {saved?.format && (
            <div className="row">
              <button className="btn sm" disabled={busy !== null} onClick={() => { edit(JSON.stringify(saved.format, null, 2)); setChecked(false); setError(null); }}>
                Взять предложение
              </button>
            </div>
          )}
        </div>
      )}
      {(hint || v.status === "no_format") && canSuggest && (
        <div className="stack">
          <label className="xs" htmlFor={`repo-format-${clientId}`}>
            Формат (JSON). Постоянные поля в «static» можно дописать, если схема сайта требует их (например, автор).
          </label>
          <textarea id={`repo-format-${clientId}`} rows={12} value={draft} onChange={(e) => edit(e.target.value)} spellCheck={false} />
          {isHtmlBody(draft) && (
            <label className="small">
              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} /> Проверено пробным файлом: сайт показывает HTML оформленным, а не текстом с тегами. Если проверки не было, поставьте «body»: «markdown».
            </label>
          )}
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
