import { useEffect, useRef, useState } from "react";
import { activeProject } from "../api/project";
import { useSessionOptional } from "../auth/session";
import { ApiRequestError } from "../api/types";
import BriefDownload from "./BriefDownload";
import { useApi } from "../api/context";
import type { BriefPublic } from "../api/types";
import { ALL_FIELDS } from "../brief-fields";
import { errorText } from "../errors";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";

const label = (id: string) => ALL_FIELDS.find((f) => f.id === id)?.label ?? id;

/** Находки автопроверки и недостающие поля словами для клиента. Сами фрагменты сервер не возвращает. */
export function briefPublicProblems(v: Pick<BriefPublic, "findings" | "missing">): string[] {
  const out: string[] = [];
  for (const f of v.findings) {
    if (f.kind === "смешение букв") out.push(`«${label(f.field)}»: в слове русские буквы смешаны с буквами другого алфавита, похожими на русские (например, латинская «e» вместо «е»). Если это не опечатка, напишите слово одним алфавитом.`);
    else if (f.kind === "секрет") out.push(`«${label(f.field)}»: похоже на пароль, логин или ключ доступа. Доступы в бриф не вписывают: уберите их, мы попросим их отдельно, когда понадобятся.`);
    else out.push(`«${label(f.field)}»: похоже на личные данные (${f.kind}). Уберите их или перенесите в блок «Контакт для связи».`);
  }
  for (const m of v.missing) out.push(`«${label(m)}»: поле обязательно для запуска.`);
  return out;
}

/** Выгрузка была, но текущая версия брифа уже другая (правка после выгрузки). Нет данных о версии выгрузки: не утверждаем. */
export function briefChangedAfterExport(v: Pick<BriefPublic, "sha" | "exported_sha" | "exported_at">): boolean {
  return v.exported_at !== null && v.exported_sha !== null && v.exported_sha !== v.sha;
}

/** Ошибка подтверждения не дает согласия на новую версию. */
function approvalError(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "stale") return "Бриф изменился. Проверьте новую версию и подтвердите ее заново.";
    if (e.code === "incomplete") return "Заполните обязательные поля и проверьте бриф заново.";
    if (e.code === "pii_found") return "Уберите личные данные или секреты и проверьте бриф заново.";
    if (e.code === "deletion_pending") return "Просмотр и подтверждение недоступны из-за заявки на удаление данных.";
    if (e.code === "service_hold") return "Работа по сайту приостановлена. Подтверждение пока недоступно.";
    if (e.code === "no_brief") return "Сначала сохраните бриф.";
  }
  return errorText(e);
}

/** Просмотр и согласие на конкретную сохраненную версию. */
export default function BriefPublicCard({ version, dirty = false, onDone, onBusy }: { version: string | null; dirty?: boolean; onDone?: () => void; onBusy?: (busy: boolean) => void }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = !!me && !me.support && me.membership_role === "owner";
  const project = me?.client.id;
  const q = useAsync(() => api.getBriefPublic(), [api, version, project]);
  const [result, setResult] = useState<{ base: BriefPublic; value: BriefPublic } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const flight = useRef(false);
  useEffect(() => { setError(null); }, [version, api, dirty, project]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем текст для ИИ-автора" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить текст для ИИ-автора" hint={errorText(q.error)} onRetry={q.retry} />;
  const v = result?.base === q.data ? result.value : q.data;
  const permitted = owner && !dirty && v.ready && !v.deletion_pending && !v.approved && /^[a-f0-9]{64}$/.test(v.full_sha);
  async function approve() {
    if (!permitted || (activeProject() && activeProject() !== project) || flight.current || q.status !== "ready") return;
    flight.current = true;
    setBusy(true);
    onBusy?.(true);
    setError(null);
    try {
      const value = await api.approveBriefPublic(v.full_sha);
      if (!value.approved || value.full_sha !== v.full_sha) throw new ApiRequestError("stale", 409);
      setResult({ base: q.data, value });
      if (!activeProject() || activeProject() === project) onDone?.();
    } catch (e) {
      setError(approvalError(e));
      if (e instanceof ApiRequestError && e.status === 409) q.retry();
    } finally {
      flight.current = false;
      setBusy(false);
      onBusy?.(false);
    }
  }
  const problems = briefPublicProblems(v);
  return (
    <section className="card brief-part" aria-labelledby="b-public">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="b-public">Что прочтет ИИ-автор</h2>
        {v.approved ? <Badge tone="ok">Подтвержден</Badge> : v.ready ? <Badge tone="ok">Готов</Badge> : <Badge tone="warn">Не готов</Badge>}
      </div>
      <p className="small muted">
        В бриф входят только сохраненные сведения. Контактные поля исключены.
      </p>
      {problems.length > 0 && (
        <Banner kind="warn">
          <ul>
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Banner>
      )}
      <details className="small">
        <summary>Версия и выгрузка</summary>
      <dl className="small">
        <dt>Версия брифа</dt>
        <dd>{v.sha}</dd>
        <dt>Утверждение</dt>
        <dd>{v.approved ? `подтверждено ${v.approved_at ? fmtDate(v.approved_at) : ""}`.trim() : "этой версии еще не было"}</dd>
        <dt>Выгрузка</dt>
        <dd>{v.exported_at ? `${fmtDate(v.exported_at)}, версия ${v.exported_sha ?? "нет данных"}` : "еще не было"}</dd>
      </dl>
      </details>
      {briefChangedAfterExport(v) && (
        <Banner kind="info">
          После выгрузки бриф изменился: ИИ-автор и проверка статей пока работают по прежней версии ({v.exported_sha}). Правки начнут действовать после подтверждения новой версии и выгрузки.
        </Banner>
      )}
      {!v.deletion_pending && <>
        <pre className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{v.text}</pre>
        <BriefDownload brief={v} />
      </>}
      {v.deletion_pending && <Banner kind="warn">Подтверждение недоступно из-за заявки на удаление данных.</Banner>}
      {dirty && <Banner kind="warn">Сначала сохраните все правки. Затем проверьте обновленный текст.</Banner>}
      {error && <Banner kind="crit">{error}</Banner>}
      {permitted && <div className="stack">
        <p className="small">Подтверждая бриф, вы разрешаете передать показанный текст в закрытый репозиторий GitHub за пределами России и внешнему ИИ-автору для подбора тем и подготовки статей.</p>
        <button type="button" className="btn primary" disabled={busy} onClick={() => void approve()}>
          {busy ? "Подтверждаем…" : "Подтвердить бриф для ИИ"}
        </button>
      </div>}
      {v.approved && !dirty && <p className="small muted">Эта версия подтверждена. Когда страницы сайта будут готовы, система сможет передать бриф для подбора тем.</p>}
      {onDone && v.approved && !dirty && <button type="button" className="btn primary" onClick={onDone}>Продолжить</button>}
    </section>
  );
}
