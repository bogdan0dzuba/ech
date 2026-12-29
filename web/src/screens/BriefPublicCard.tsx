import { useEffect, useRef, useState } from "react";
import { activeProject } from "../api/project";
import { useSessionOptional } from "../auth/session";
import { ApiRequestError } from "../api/types";
import BriefDownload from "./BriefDownload";
import { useApi } from "../api/context";
import type { BriefPublic } from "../api/types";
import { ALL_FIELDS } from "../brief-fields";
import { errorText } from "../errors";
import { isTeam } from "../roles";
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

/** Текст файла для глаз: без разметки и служебного заголовка, строки и их порядок те же, что уйдут автору. */
export function readableBrief(text: string): string {
  return text.replace(/^# Облачный бриф\n+/, "").replace(/^domain: /m, "Сайт: ").replace(/^## /gm, "").trim();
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

/** Просмотр и согласие на конкретную сохраненную версию. unfilled: чего нет и в анкете под карточкой; остальное из missing там
 * уже есть (нашли на сайте), его осталось подтвердить, а не заполнять. */
export default function BriefPublicCard({ version, dirty = false, onDone, onBusy, compact = false, unfilled, onOffer }: { unfilled?: string[]; /** ждет ли бриф подтверждения этим человеком */ onOffer?: (offer: boolean) => void; compact?: boolean; version: string | null; dirty?: boolean; onDone?: () => void; onBusy?: (busy: boolean) => void }) {
  const api = useApi();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = !!me && !me.support && me.membership_role === "owner";
  const team = !!me && isTeam(me);
  const project = me?.client.id;
  const q = useAsync(() => api.getBriefPublic(), [api, version, project]);
  const [result, setResult] = useState<{ base: BriefPublic; value: BriefPublic } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const flight = useRef(false);
  const last = useRef<BriefPublic | null>(null);
  useEffect(() => { setError(null); }, [version, api, dirty, project]);
  if (q.status === "ready") last.current = q.data;
  // Наверху настроек карточка стоит над анкетой: пока перечитываем версию, прежний вид остается на месте,
  // чтобы поле под курсором не прыгало. Согласие в это время недоступно.
  const data = q.status === "ready" ? q.data : q.status === "loading" && compact ? last.current : null;
  const v = data && result?.base === data ? result.value : data;
  // Есть что подтверждать (кнопка «Проверить и подтвердить»). Подтвердить можно только перечитанную версию.
  const offer = owner && !dirty && !!v && v.ready && !v.deletion_pending && !v.approved && /^[a-f0-9]{64}$/.test(v.full_sha);
  useEffect(() => { onOffer?.(offer); }, [offer, onOffer]);
  if (q.status === "error") return <ErrorState title="Не удалось загрузить текст для ИИ-автора" hint={errorText(q.error)} onRetry={q.retry} />;
  if (!v) return <LoadingBlock rows={2} label="Загружаем текст для ИИ-автора" />;
  const stale = q.status !== "ready";
  const permitted = offer && !stale;
  async function approve() {
    if (!permitted || (activeProject() && activeProject() !== project) || flight.current) return;
    flight.current = true;
    setBusy(true);
    onBusy?.(true);
    setError(null);
    try {
      const value = await api.approveBriefPublic(v.full_sha);
      if (!value.approved || value.full_sha !== v.full_sha) throw new ApiRequestError("stale", 409);
      setResult({ base: data!, value });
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
  // в настройках пустые обязательные поля названы одной строкой, предупреждением остаются только находки проверки
  const problems = briefPublicProblems(compact ? { ...v, missing: [] } : v);
  const changed = briefChangedAfterExport(v);
  const empty = unfilled ? v.missing.filter((m) => unfilled.includes(m)) : v.missing;
  // ни одного заполненного раздела: читать нечего, кроме адреса сайта
  const filled = v.ready || /^## /m.test(v.text);
  // Одна строка на все состояния: при наборе текста в анкете меняются слова, а не высота карточки.
  const hint = dirty ? "Есть несохраненные правки. Проверить бриф можно после сохранения."
    // Место под строку остается: при первом знаке в поле карточка не растет.
    : v.approved ? (changed ? !v.ready ? "Статьи пишутся по прежним сведениям: передать новые автору нельзя, их нужно исправить." : "Статьи пока пишутся по прежним сведениям, эти начнут действовать после передачи автору."
      : v.exported_at ? "Статьи пишутся по этим сведениям." : !v.ready ? "Сведения подтверждены, но передать их автору статей нельзя: их нужно исправить." : "Сведения подтверждены, передадим их автору статей.")
    : !v.ready ? (v.missing.length && !empty.length ? `Сначала проверьте сведения ниже и нажмите «Подтвердить изменения». После этого ${owner ? "прочитайте и подтвердите бриф здесь" : "бриф подтвердит владелец проекта"}.` : empty.length ? `Чтобы подтвердить бриф, заполните: ${empty.map((m) => `«${label(m)}»`).join(", ")}.` : "Дополните сведения, чтобы подтвердить бриф.")
    : owner ? (changed ? "Сведения изменились, статьи пока пишутся по прежним. Подтвердите новые." : "Подтвердите текст, по нему пишутся статьи.")
    : "Подтвердить эту версию может владелец проекта.";
  return (
    <section className="card brief-part" aria-labelledby="b-public">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="b-public">Бриф для ИИ-автора</h2>
        {stale ? <Badge>Обновляем</Badge> : v.approved ? <Badge tone="ok">Подтвержден</Badge> : v.ready ? <Badge tone="warn">Ждет подтверждения</Badge> : <Badge tone="warn">Не готов</Badge>}
      </div>
      {compact && !v.deletion_pending && <p className="small muted">{hint}</p>}
      {compact && !v.deletion_pending && filled && (
        <div className="row">
          <button type="button" className={offer ? "btn primary" : "btn"} aria-expanded={expanded}
            aria-controls="brief-preview" disabled={busy} onClick={() => setExpanded(!expanded)}>
            {expanded ? "Свернуть" : offer ? "Прочитать и подтвердить" : "Посмотреть текст"}
          </button>
        </div>
      )}
      {problems.length > 0 && (
        <Banner kind="warn">
          <ul>
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </Banner>
      )}
      {dirty && !compact && <Banner kind="warn">Сначала сохраните все правки. Затем проверьте обновленный текст.</Banner>}
      {changed && !(compact && (offer || (v.approved && !dirty))) && <p className="small muted">Статьи пока пишутся по прежним сведениям{v.deletion_pending || !v.ready ? "" : `, новые начнут действовать после ${v.approved ? "передачи автору" : "подтверждения"}`}.</p>}
      {v.deletion_pending && <Banner kind="warn">Подтверждение недоступно из-за заявки на удаление данных.</Banner>}
      <div className="stack" id={compact ? "brief-preview" : undefined} style={compact && !expanded ? { display: "none" } : undefined}>
      {team && <details className="small">
        <summary>Версия и выгрузка</summary>
      <dl className="small">
        <dt>Версия брифа</dt>
        <dd>{v.sha}</dd>
        <dt>Утверждение</dt>
        <dd>{v.approved ? `подтверждено ${v.approved_at ? fmtDate(v.approved_at) : ""}`.trim() : "Версия не подтверждена"}</dd>
        <dt>Выгрузка</dt>
        <dd>{v.exported_at ? `${fmtDate(v.exported_at)}, версия ${v.exported_sha ?? "нет данных"}` : "еще не было"}</dd>
      </dl>
      </details>}
      {!v.deletion_pending && filled && <>
        <p className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{readableBrief(v.text)}</p>
        <BriefDownload brief={v} />
      </>}
      {error && <Banner kind="crit">{error}</Banner>}
      {/* В настройках карточка стоит над анкетой: блок согласия не пропадает при наборе и сохранении (Issue #1246),
          когда подтверждать нечего, кнопка выключена. */}
      {(compact ? owner && !v.deletion_pending : offer) && <div className="stack">
        <p className="small">Подтверждая бриф, вы разрешаете передать показанный текст (без контактов) в закрытый репозиторий GitHub за пределами России и внешнему ИИ-автору для подбора тем и подготовки статей.</p>
        <button type="button" className="btn primary" disabled={busy || !permitted} onClick={() => void approve()}>
          {busy ? "Подтверждаем…" : v.approved && !dirty ? "Бриф подтвержден" : "Подтвердить бриф для ИИ"}
        </button>
      </div>}
      </div>
      {onDone && v.approved && !dirty && <button type="button" className="btn primary" onClick={onDone}>Продолжить</button>}
    </section>
  );
}
