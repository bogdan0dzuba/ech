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

/** Что прочтет ИИ-автор статей (Issue #96, решение 20): текст облачного брифа, хеш версии и состояние выгрузки. Только чтение. */
export default function BriefPublicCard({ version }: { version: string | null }) {
  const api = useApi();
  const q = useAsync(() => api.getBriefPublic(), [api, version]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем текст для ИИ-автора" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить текст для ИИ-автора" hint={errorText(q.error)} onRetry={q.retry} />;
  const v = q.data;
  const problems = briefPublicProblems(v);
  return (
    <section className="card brief-part" aria-labelledby="b-public">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="b-public">Что прочтет ИИ-автор</h2>
        {v.ready ? <Badge tone="ok">Готов</Badge> : <Badge tone="warn">Не готов</Badge>}
      </div>
      <p className="small muted">
        Только этот текст уходит ИИ-автору, контакты в него не входят. Каждую версию перед выгрузкой проверяем мы.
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
        <dt>Наша проверка</dt>
        <dd>{v.approved ? `пройдена ${v.approved_at ? fmtDate(v.approved_at) : ""}`.trim() : "этой версии еще не было"}</dd>
        <dt>Выгрузка</dt>
        <dd>{v.exported_at ? `${fmtDate(v.exported_at)}, версия ${v.exported_sha ?? "нет данных"}` : "еще не было"}</dd>
      </dl>
      </details>
      {briefChangedAfterExport(v) && (
        <Banner kind="info">
          После выгрузки бриф изменился: ИИ-автор и проверка статей пока работают по прежней версии ({v.exported_sha}). Правки начнут действовать после нашей проверки и выгрузки.
        </Banner>
      )}
      <details>
        <summary>Показать текст</summary>
        <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{v.text}</pre>
      </details>
    </section>
  );
}
