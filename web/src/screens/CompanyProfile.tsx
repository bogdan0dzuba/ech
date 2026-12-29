// «О компании» с автозаполнением с сайта (решение 935, docs/COMPANY-PROFILE.md, раздел 6, пакет П3): один компонент
// для шага мастера и для «Настройки -> О компании». Черновик готовит система по сайту, клиент проверяет и подтверждает
// одной кнопкой; вопросы закрываются нажатиями, ввод текста нигде не обязателен. Только при включенном выключателе для
// клиента (GET /api/company-profile не 404 feature_off), иначе прежняя анкета (Brief.tsx).
import { createContext, useContext, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type CompanyChange, type CompanyField, type CompanyItem, type CompanyProfileState, type CompanyQuestion, type CompanySource, type Me, type MembershipRole } from "../api/types";
import { useMe } from "../auth/session";
import { analysisLine, answerOf, conflictQuestion, confirmLeftText, extraHasItems, fieldLabel, hasSource, isListField, layout, markOf, newItemId, PRIORITY_TOP, seenFields, sensitiveLines, valueLimit } from "../companyForm";
import { errorText } from "../errors";
import { Section } from "../ui/Hint";
import { Banner, ErrorState, LoadingBlock, PageHead, toast } from "../ui/kit";
import Brief from "./Brief";
import BriefPublicCard from "./BriefPublicCard";
import CompanyDraftDownload from "./CompanyDraftDownload";
import { Group, Row } from "./SettingRows";
import { draftErrorText, useCompanyDraft, type SaveStatus } from "./companyProfile/useCompanyDraft";
import "../styles/company.css";
import { readOnly } from "../roles";

type Draft = ReturnType<typeof useCompanyDraft>;
type Edit = Draft["edit"];
/** Поля ввода с кнопкой «Добавить»: текст хранит черновик (useCompanyDraft), поэтому без нажатия он не теряется. */
const Typing = createContext<Pick<Draft, "typed" | "type" | "takeTyped">>({ typed: {}, type: () => {}, takeTyped: () => {} });

/** Роли проекта с правом записи «О компании»: тот же список, что `EDITOR_ROLES` в app/echo_api/company_profile_routes.py
 * (тест CompanyProfile.test.tsx сверяет). По решению 890 `member` это наблюдатель, а писать будет `editor`; пока роли
 * editor в схеме нет, пишет любой член проекта, как PUT /api/brief. */
export const COMPANY_EDITOR_ROLES: readonly MembershipRole[] = ["owner", "member"];
// Растяжка решения 890: когда в MembershipRole придет "editor", проверка типов упадет здесь. Тогда заменить список выше
// на owner и editor (как на сервере) и убрать эту строку.
export const EDITOR_ROLE_PENDING: "editor" extends MembershipRole ? never : true = true;

/** Писать может роль из COMPANY_EDITOR_ROLES и не в режиме поддержки (сервер решает сам: 403 editor_only). */
export const canWriteCompany = (me: Me) => !readOnly(me) && COMPANY_EDITOR_ROLES.includes(me.membership_role);

export const WIZARD_TITLE = "Проверьте информацию о вашей компании";
export const LEAD =
  "Мы изучили ваш сайт и подготовили информацию о бизнесе. Проверьте и дополните ее, чтобы Echo AI точнее подбирал темы, писал экспертные статьи и продвигал приоритетные для вас услуги";
export const LEAD_LOOKING = "Сведения о компании появятся здесь сами. Проверьте и дополните их, чтобы Echo AI точнее подбирал темы и писал экспертные статьи";
export const WHY = "По этим данным мы готовим стратегию и статьи. Без вашего подтверждения ничего из этого в статьи не попадет";

const SAVE_TEXT: Record<SaveStatus, string> = { idle: "", saving: "Сохраняем…", saved: "Изменения сохранены", retrying: "Не сохранилось, повторяем" };

/** «Откуда»: цитата, заголовок страницы и ссылка на нее (GET /api/company-profile/sources). */
function SourceLink({ item, inlineQuote }: { item: CompanyItem; inlineQuote?: boolean }) {
  const api = useApi();
  const [open, setOpen] = useState(false);
  const [src, setSrc] = useState<{ status: "loading" } | { status: "ready"; data: CompanySource } | { status: "error"; text: string } | null>(null);
  const id = useId();
  const load = () => {
    if (src && src.status !== "error") return;
    setSrc({ status: "loading" });
    api.getCompanySource(item.id).then(
      (data) => setSrc({ status: "ready", data }),
      (e) => setSrc({ status: "error", text: e instanceof ApiRequestError && e.status === 404 ? "Источник этого значения больше не найден." : errorText(e) }),
    );
  };
  // Чувствительное показывается строкой с цитатой сразу (раздел 6.1), остальное по нажатию «Откуда».
  useEffect(() => {
    if (inlineQuote) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inlineQuote, item.id]);
  const quote = src?.status === "ready" ? src.data.quotes[0] : null;
  return (
    <>
      {inlineQuote && quote && !open && quote.trim().replace(/[.]+$/, "") !== item.text.trim().replace(/[.]+$/, "") && <q className="cp-quote">{quote}</q>}
      <button type="button" className="cp-link" aria-expanded={open} aria-controls={id} onClick={() => { setOpen((x) => !x); load(); }}>
        Откуда
      </button>
      {open && (
        <div className="cp-source" id={id}>
          {src?.status === "loading" && <span className="muted">Загружаем источник…</span>}
          {src?.status === "error" && <span className="muted">{src.text}</span>}
          {src?.status === "ready" && (
            <>
              {src.data.quotes.map((q, n) => (
                <q key={n} className="cp-quote">{q}</q>
              ))}
              <span className="small muted">
                Страница: <a href={src.data.page_url} target="_blank" rel="noopener noreferrer nofollow">{src.data.page_title ?? src.data.page_url}</a>
              </span>
            </>
          )}
        </div>
      )}
    </>
  );
}

function MarkLine({ item, fresh, inlineQuote }: { item: CompanyItem; fresh: boolean; inlineQuote?: boolean }) {
  const m = markOf(item);
  return (
    <span className="cp-mark-line">
      {fresh && <span className="cp-tag" data-kind="new">Новое</span>}
      <span className="cp-tag" data-kind={m.kind}>{m.text}</span>
      {m.reason && <span className="small muted">{m.reason}</span>}
      {/* у противоречия цитаты каждого варианта уже в вопросе ниже */}
      {hasSource(item) && !item.conflict && <SourceLink item={item} inlineQuote={inlineQuote} />}
    </span>
  );
}

/** Противоречие на сайте: «На сайте разные цены. Какую использовать?», значения списком и варианты нажатием. */
function ConflictChoice({ field, item, edit, readOnly }: { field: string; item: CompanyItem; edit: Edit; readOnly: boolean }) {
  const q = conflictQuestion(field, item);
  return (
    <div className="cp-conflict" role="group" aria-label={q.text}>
      <p>{q.text}</p>
      {item.conflict && (
        <ul className="cp-quotes">
          {item.conflict.map((c, n) => (
            <li key={n} className="small">
              <strong>Вариант {n + 1} · {c.text}</strong>{c.quote !== c.text && <q className="cp-quote">{c.quote}</q>} {c.page_title && <span className="muted">страница «{c.page_title}»</span>}
            </li>
          ))}
        </ul>
      )}
      {!readOnly && (
        <div className="chips">
          {q.options.map((o) => (
            <button key={o.value} type="button" className="chip" onClick={() => edit({ op: "resolve", field, item_id: item.id, value: o.value })}>
              {o.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

const addKey = (field: string, label: string) => `${field}|${label}`;

/** Пустое поле: слова сервера («Ищем на сайте», «Не нашли на сайте», «Сайт не прочитан») и «Дополнить» (поле ввода появляется по нажатию). */
function AddValue({ field, readOnly, empty, multiline, label }: { field: CompanyField; readOnly: boolean; empty: boolean; multiline?: boolean; label: string }) {
  const { typed, type, takeTyped } = useContext(Typing);
  const key = addKey(field.id, label), now = typed[key];
  const inputId = useId();
  if (readOnly) return empty ? <p className="small muted">{field.empty_text ?? "Пока не заполнено"}</p> : null;
  if (!now)
    return (
      <div className="row cp-empty">
        {empty && <span className="small muted">{field.empty_text ?? "Пока не заполнено"}</span>}
        <button type="button" className="btn sm" onClick={() => type(key, { op: "add", field: field.id, item_id: newItemId(), value: "" })}>
          {empty ? "Дополнить" : "Добавить свою"}
        </button>
      </div>
    );
  const text = now.value ?? "", setText = (value: string) => type(key, { ...now, value });
  const add = () => text.trim() && takeTyped(key);
  return (
    <div className="cp-add">
      <label className="sr-only" htmlFor={inputId}>{label}</label>
      {multiline ? (
        <textarea id={inputId} className="input" rows={3} maxLength={valueLimit(field.id)} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
      ) : (
        <input id={inputId} className="input" maxLength={valueLimit(field.id)} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), add())} autoFocus />
      )}
      <div className="row">
        <button type="button" className="btn sm" onClick={add} disabled={!text.trim()}>
          Добавить
        </button>
        <button type="button" className="btn ghost sm" onClick={() => type(key, null)}>
          Отмена
        </button>
      </div>
    </div>
  );
}

/** «Чем занимается компания»: один текст, предзаполнен найденным, правка сразу в черновик (автосохранение). */
function TextField({ field, edit, readOnly, fresh }: { field: CompanyField; edit: Edit; readOnly: boolean; fresh: ReadonlySet<string> }) {
  const id = useId();
  const item = field.items[0];
  const label = fieldLabel(field.id);
  // Описание пришло с сайта, пока человек печатал свое: его поле остается на экране, а не пропадает.
  const typing = addKey(field.id, label) in useContext(Typing).typed;
  if (!item) return <AddValue field={field} readOnly={readOnly} empty multiline label={label} />;
  return (
    <div className={`cp-item${fresh.has(item.id) ? " fresh" : ""}`}>
      <label className="sr-only" htmlFor={id}>{label}</label>
      <textarea id={id} className="input" rows={3} maxLength={valueLimit(field.id)} value={item.text} readOnly={readOnly} onChange={(e) => edit({ op: "set_text", field: field.id, item_id: item.id, value: e.target.value })} />
      {!readOnly && item.text.length > valueLimit(field.id) * 0.9 && (
        <span className="small muted">
          {item.text.length} из {valueLimit(field.id)} знаков
        </span>
      )}
      <MarkLine item={item} fresh={fresh.has(item.id)} />
      {item.status === "needs_input" && item.conflict && <ConflictChoice field={field.id} item={item} edit={edit} readOnly={readOnly} />}
      {typing && <AddValue field={field} readOnly={readOnly} empty={false} multiline label={label} />}
    </div>
  );
}

/** Строка списка: сам текст и одна кнопка. Порядок, «убрать», пометка и «Откуда» раскрываются по нажатию, поэтому длинный
 * список на телефоне читается; противоречие раскрыто сразу. */
function ListRow({ field, item, n, first, edit, readOnly, fresh, ordered }: { field: CompanyField; item: CompanyItem; n: number; first: boolean; edit: Edit; readOnly: boolean; fresh: boolean; ordered: boolean }) {
  const [open, setOpen] = useState(false);
  const ask = item.status === "needs_input";
  const id = useId();
  return (
    <li className={`cp-item${fresh ? " fresh" : ""}`}>
      <div className="cp-row cp-compact">
        <span className="cp-text">{item.text}</span>
        {ordered && first && <span className="cp-tag" data-kind="priority">в первую очередь</span>}
        {fresh && <span className="cp-tag" data-kind="new">Новое</span>}
        {/* догадку системы видно и в свернутой строке: клиент подтверждает ее вместе с остальными */}
        {markOf(item).kind === "suggested" && <span className="cp-tag" data-kind="suggested">предложено</span>}
        {!ask && (
          <button type="button" className="btn ghost sm cp-more" aria-expanded={open} aria-controls={id} onClick={() => setOpen((x) => !x)} aria-label={`${readOnly ? "Подробнее" : "Изменить"}: ${item.text}`}>
            {open ? "Свернуть" : readOnly ? "Подробнее" : "Изменить"}
          </button>
        )}
      </div>
      {(open || ask) && (
        <div className="cp-details" id={id}>
          {!readOnly && (
            <span className="cp-actions">
              {ordered && (
                <>
                  <button type="button" className="btn ghost sm" disabled={n === 0} onClick={() => edit({ op: "move", field: field.id, item_id: item.id, value: String(n - 1) })} aria-label={`Выше: ${item.text}`}>
                    выше
                  </button>
                  <button type="button" className="btn ghost sm" disabled={n === field.items.length - 1} onClick={() => edit({ op: "move", field: field.id, item_id: item.id, value: String(n + 1) })} aria-label={`Ниже: ${item.text}`}>
                    ниже
                  </button>
                </>
              )}
              <button type="button" className="btn ghost sm" onClick={() => edit({ op: "remove", field: field.id, item_id: item.id })} aria-label={`Убрать: ${item.text}`}>
                убрать
              </button>
            </span>
          )}
          <MarkLine item={item} fresh={false} />
          {ask && item.conflict && <ConflictChoice field={field.id} item={item} edit={edit} readOnly={readOnly} />}
        </div>
      )}
    </li>
  );
}

/** Услуги, регионы и другие списки: короткие строки, «добавить свою». */
function ListField({ field, edit, readOnly, fresh, ordered }: { field: CompanyField; edit: Edit; readOnly: boolean; fresh: ReadonlySet<string>; ordered: boolean }) {
  const anyPriority = field.items.some((i) => typeof i.priority === "boolean");
  const label = fieldLabel(field.id);
  return (
    <div className="stack">
      {field.items.length > 0 && (
        <ol className={`cp-list${ordered ? "" : " plain"}`} aria-label={label}>
          {field.items.map((it, n) => (
            <ListRow key={it.id} field={field} item={it} n={n} first={anyPriority ? it.priority === true : ordered && n < PRIORITY_TOP} edit={edit} readOnly={readOnly} fresh={fresh.has(it.id)} ordered={ordered} />
          ))}
        </ol>
      )}
      <AddValue field={field} readOnly={readOnly} empty={field.items.length === 0} label={`${label}: своя строка`} />
    </div>
  );
}

function FieldBlock({ field, edit, readOnly, fresh }: { field: CompanyField; edit: Edit; readOnly: boolean; fresh: ReadonlySet<string> }) {
  const label = fieldLabel(field.id);
  return (
    <div className="cp-field">
      <div className="cp-field-head">
        <h3>{label}</h3>
        <span className={field.required ? "cp-req" : "faint small"}>{field.required ? "обязательно" : "по желанию"}</span>
      </div>
      {field.id === "company" ? <TextField field={field} edit={edit} readOnly={readOnly} fresh={fresh} /> : <ListField field={field} edit={edit} readOnly={readOnly} fresh={fresh} ordered={isListField(field.id)} />}
    </div>
  );
}

/** Вопрос раздела 6.3 карточкой с вариантами: выбор нажатием, «Свой вариант» по желанию. */
/** Весь выбор вопроса после нажатия на вариант (choose несет его целиком, решение 967). У вопроса 1 «в первую очередь»
 * не больше трех (PRIORITY_TOP): четвертый не выбирается. */
export function nextChoice(q: CompanyQuestion, optionId: string): string[] | null {
  const now = q.options.filter((o) => o.preselected).map((o) => o.id);
  if (now.includes(optionId)) return now.filter((x) => x !== optionId);
  if (!q.multiple) return [optionId];
  if (q.id === "q_services" && now.length >= PRIORITY_TOP) return null;
  return [...now, optionId];
}

/** Сколько вариантов услуг и регионов показываем без «Еще»; готовые ответы о регионах видны всегда. */
export const QUESTION_SHOWN = 6;
const FOLDABLE = ["q_services", "q_regions"];
const FIXED_IDS = ["all_russia", "online"];

function Question({ q, edit, readOnly }: { q: CompanyQuestion; edit: Edit; readOnly: boolean }) {
  const { typed, type, takeTyped } = useContext(Typing);
  const key = `own|${q.id}`, own = typed[key]?.value ?? null;
  const setOwn = (value: string | null) => type(key, value === null ? null : { op: "set_text", field: q.id, value });
  const id = useId();
  const full = q.id === "q_services" && q.options.filter((o) => o.preselected).length >= PRIORITY_TOP;
  // Услуги и регионы вопроса уже перечислены списком выше: длинный набор вариантов сворачиваем, выбранные видны всегда.
  const [all, setAll] = useState(false);
  // отмеченное при открытии не прячем и после снятия отметки: иначе вариант пропадает из-под пальца
  const [kept] = useState(() => new Set(q.options.filter((o) => o.preselected).map((o) => o.id)));
  const shown = all || !FOLDABLE.includes(q.id) ? q.options : q.options.filter((o, n) => n < QUESTION_SHOWN || o.preselected || kept.has(o.id) || FIXED_IDS.includes(o.id));
  return (
    <fieldset className="cp-q">
      <legend>{q.text}</legend>
      <div className="chips" role="group" aria-label={q.text}>
        {shown.map((o) => (
          <button
            key={o.id}
            type="button"
            className="chip"
            aria-pressed={o.preselected}
            disabled={readOnly || (full && !o.preselected)}
            onClick={() => {
              const next = nextChoice(q, o.id);
              if (next) edit({ op: "choose", field: q.id, value: next.join(",") });
            }}
          >
            {o.label}
            {o.suggested && <span className="cp-chip-note">предложено</span>}
          </button>
        ))}
        {shown.length < q.options.length && (
          <button type="button" className="chip cp-own" onClick={() => setAll(true)}>
            Еще {q.options.length - shown.length}
          </button>
        )}
        {q.own ? (
          <button type="button" className="chip" aria-pressed={true} disabled={readOnly} aria-label={`Убрать свой вариант: ${q.own}`} onClick={() => edit({ op: "set_text", field: q.id, value: "" })}>
            {q.own}
            <span className="cp-chip-note">ваше</span>
          </button>
        ) : (
          !readOnly &&
          own === null && (
            <button type="button" className="chip cp-own" onClick={() => setOwn("")}>
              Свой вариант
            </button>
          )
        )}
      </div>
      {full ? <p className="small muted">В первую очередь можно отметить до {PRIORITY_TOP} услуг</p> : q.multiple ? <p className="small muted">Можно выбрать несколько</p> : null}
      {own !== null && (
        <div className="cp-add">
          <label className="sr-only" htmlFor={id}>{`${q.text} Свой вариант`}</label>
          <input id={id} className="input" maxLength={valueLimit(q.id)} value={own} onChange={(e) => setOwn(e.target.value)} autoFocus />
          <div className="row">
            <button
              type="button"
              className="btn sm"
              disabled={!own.trim()}
              onClick={() => takeTyped(key)}
            >
              Добавить
            </button>
            <button type="button" className="btn ghost sm" onClick={() => setOwn(null)}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </fieldset>
  );
}

/** Цены и обещания остаются видимыми до подтверждения. Источники раскрываются отдельно. */
function SensitiveBlock({ groups, edit, readOnly, fresh }: { groups: ReturnType<typeof layout>["sensitive"]; edit: Edit; readOnly: boolean; fresh: ReadonlySet<string> }) {
  return (
    <Section title="Цены, цифры и обещания">
      <p className="small muted">Это попадет в статьи. Уберите чужие примеры, старые суммы и условия партнеров.</p>
      <div className="stack" style={{ marginTop: 16 }}>
        {groups.map(({ field, items }) => (
          <div className="cp-field" key={field.id}>
            <div className="cp-field-head"><h3>{field.id === "price_note" ? "Цены и условия" : fieldLabel(field.id)}</h3></div>
            {items.length > 0 && (
              <ul className="cp-list plain" aria-label={fieldLabel(field.id)}>
                {items.map((it) => (
                  <li key={it.id} className={`cp-item${fresh.has(it.id) ? " fresh" : ""}`}>
                    <div className="cp-row">
                      <span className="cp-text" style={{ overflowWrap: "anywhere" }}>
                        {sensitiveLines(it.text).map((line, n) => <span key={n} style={{ display: "block" }}>{line}</span>)}
                      </span>
                      {!readOnly && it.status !== "needs_input" && (
                        <button type="button" className="btn ghost sm" onClick={() => edit({ op: "remove", field: field.id, item_id: it.id })} aria-label={`Убрать: ${it.text}`}>убрать</button>
                      )}
                    </div>
                    <MarkLine item={it} fresh={fresh.has(it.id)} inlineQuote />
                    {it.status === "needs_input" && it.conflict && <ConflictChoice field={field.id} item={it} edit={edit} readOnly={readOnly} />}
                  </li>
                ))}
              </ul>
            )}
            <AddValue field={field} readOnly={readOnly} empty={items.length === 0} label={`${fieldLabel(field.id)}: свое значение`} />
          </div>
        ))}
      </div>
    </Section>
  );
}

/** Предложения после повторного обхода: «Добавить», «Заменить», «Убрать» с цитатами, «Принять», «Отклонить», «Принять все». */
function ChangesList({ draft, readOnly, onClose }: { draft: Draft; readOnly: boolean; onClose: () => void }) {
  const api = useApi();
  const [list, setList] = useState<CompanyChange[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Карточка уходит с сервера, когда ее основание устарело (автосохранение, подтверждение, принятие другой; решение
  // 967): список перечитывается после каждого сохранения, а число на плашке сверяется со списком.
  const load = () =>
    api.getCompanyChanges().then(
      (l) => {
        setList(l);
        if (l.length !== draft.view?.changes_pending) void draft.reload(null).catch(() => undefined);
      },
      (e) => setError(errorText(e)),
    );
  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, draft.savedAt]);
  async function decide(ids: string[], accept: boolean) {
    setBusy(true);
    setError(null);
    const res = await draft.decide(ids, accept);
    setBusy(false);
    if (res) {
      setError(res);
      await load(); // устаревшее предложение уходит из списка
    } else {
      toast(accept ? "Принято: значение записано в сведения о компании" : "Отклонено");
      await load();
    }
  }
  const ACTION: Record<CompanyChange["action"], string> = { add: "Добавить", replace: "Заменить", remove: "Убрать" };
  return (
    <Section title="Изменения на сайте" aside={<button type="button" className="btn ghost sm" onClick={onClose}>Свернуть</button>}>
      {error && <Banner kind="crit">{error}</Banner>}
      {list === null && !error && <LoadingBlock rows={2} label="Загружаем изменения" />}
      {list !== null && list.length === 0 && <p className="small muted">Новых изменений нет.</p>}
      {list !== null && list.length > 0 && (
        <>
          <ul className="cp-list plain">
            {list.map((c) => (
              <li key={c.id} className="cp-item">
                <div className="cp-row">
                  <span className="cp-text">
                    <b>{ACTION[c.action]}</b> · {fieldLabel(c.field)}:{" "}
                    {c.action === "replace" ? (
                      <>
                        <s>{c.old_text}</s> на {c.new_text}
                      </>
                    ) : c.action === "remove" ? (
                      c.old_text
                    ) : (
                      c.new_text
                    )}
                  </span>
                  {!readOnly && (
                    <span className="cp-actions">
                      <button type="button" className="btn sm" disabled={busy} onClick={() => void decide([c.id], true)} aria-label={`Принять: ${c.new_text ?? c.old_text ?? ""}`}>
                        Принять
                      </button>
                      <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void decide([c.id], false)} aria-label={`Отклонить: ${c.new_text ?? c.old_text ?? ""}`}>
                        Отклонить
                      </button>
                    </span>
                  )}
                </div>
                {c.sources.map((s, n) => (
                  <span key={n} className="small muted">
                    <q className="cp-quote">{s.quote}</q> {s.page_title && <>страница «{s.page_title}»</>}
                  </span>
                ))}
                {c.action === "remove" && <span className="small muted">Этого больше нет на сайте.</span>}
              </li>
            ))}
          </ul>
          {!readOnly && list.length > 1 && (
            <div className="row">
              <button type="button" className="btn" disabled={busy} onClick={() => void decide(list.map((c) => c.id), true)}>
                Принять все
              </button>
            </div>
          )}
        </>
      )}
    </Section>
  );
}

/** Поле анкеты изменили в другом месте после построения черновика: показать оба значения и дать выбрать. */
function FieldChanged({ c, onPick, busy }: { c: { field: string; brief_value: string; draft_value: string }; onPick: (keep: "draft" | "brief") => void; busy: boolean }) {
  return (
    <Banner kind="warn">
      <span className="stack">
        <span>
          Поле «{fieldLabel(c.field)}» изменили в другом месте, пока вы проверяли сведения. Какое значение оставить?
        </span>
        <span className="small">
          Ваше: <q>{c.draft_value || "пусто"}</q>
        </span>
        <span className="small">
          Сохраненное: <q>{c.brief_value || "пусто"}</q>
        </span>
        <span className="row">
          <button type="button" className="btn sm" disabled={busy} onClick={() => onPick("draft")}>
            Оставить мое
          </button>
          <button type="button" className="btn sm" disabled={busy} onClick={() => onPick("brief")}>
            Взять сохраненное
          </button>
        </span>
      </span>
    </Banner>
  );
}

export function CompanyProfileForm({ draft, view, mode, onConfirmed, onLater }: { draft: Draft; view: CompanyProfileState; mode: "wizard" | "settings"; onConfirmed?: () => void; onLater?: () => void }) {
  const me = useMe();
  const readOnly = !canWriteCompany(me);
  const edit = draft.edit;
  const lay = useMemo(() => layout(view.fields), [view.fields]);
  const extraNames = useMemo(() => new Set(lay.extra.map((f) => f.id)), [lay.extra]);
  const [extraOpen, setExtraOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const confirming = useRef(false);
  const [outcome, setOutcome] = useState<{ tone: "info" | "warn" | "crit"; text: string; saved?: "last" | "more" } | null>(null);
  const [changed, setChanged] = useState<{ field: string; brief_value: string; draft_value: string } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshNote, setRefreshNote] = useState<string | null>(null);
  const [briefWaits, setBriefWaits] = useState(false);
  const [review, setReview] = useState(false);
  const [approving, setApproving] = useState(false);
  const [showChanges, setShowChanges] = useState(false);
  const status = analysisLine(view.analysis);
  const extraUnseen = !extraOpen && extraHasItems(view);
  const dirtyNow = draft.dirty() || draft.saveStatus === "saving";
  // Все подтверждено: в настройках вместо длинной формы сводка. Пока она на экране, менять и подтверждать нечего; новое
  // с сайта или пустое обязательное поле сразу открывают форму, поэтому непросмотренное подтвердить нельзя.
  const [opened, setOpened] = useState(false);
  const folded = mode === "settings" && !opened && !view.needs_confirm && !dirtyNow && view.required_missing.length === 0;
  const typedFields = new Set(Object.values(draft.typed).flatMap((op) => (op.value?.trim() ? [op.field] : [])));
  const missing = view.required_missing.filter((f) => !typedFields.has(f)); // напечатанное подтверждение заберет само
  const canConfirm = mode === "wizard" || view.needs_confirm || dirtyNow;
  const outcomeRef = useRef<HTMLDivElement>(null);

  async function doConfirm() {
    // Двойное нажатие (и «Оставить мое» во время подтверждения): второй запрос не уходит. Ref, а не состояние: два нажатия
    // в одном такте видят одно и то же состояние.
    if (confirming.current) return;
    confirming.current = true;
    try {
      await confirmOnce();
    } finally {
      confirming.current = false;
    }
  }

  async function confirmOnce() {
    setBusy(true);
    setOutcome(null);
    setChanged(null);
    setOpened(true); // итог подтверждения показан в форме: не сворачиваем ее под рукой
    const res = await draft.confirm(seenFields(view, extraOpen));
    setBusy(false);
    if (res.kind === "ok") {
      draft.clearFresh();
      const left = confirmLeftText(res.result.left, res.result.unseen, extraNames);
      if (mode === "wizard") {
        if (left) toast(`Подтверждено. ${left}`);
        if (me.membership_role === "owner" && !me.support && !draft.dirty()) setReview(true);
        else if (!draft.dirty()) onConfirmed?.();
        else setOutcome({ tone: "warn", text: "Появились новые правки. Проверьте их перед продолжением." });
        return;
      }
      setOutcome({ tone: left ? "warn" : "info", text: left ? `Подтверждено. ${left}.` : "Сведения о компании подтверждены.", saved: res.result.left.length ? "more" : "last" });
    } else if (res.kind === "conflict") setOutcome({ tone: "warn", text: "С сайта пришли новые сведения: проверьте. Новое отмечено словом «Новое», затем подтвердите еще раз." });
    else if (res.kind === "field_changed") setChanged(res);
    else setOutcome({ tone: "crit", text: res.text });
    requestAnimationFrame(() => outcomeRef.current?.focus());
  }

  async function pick(keep: "draft" | "brief") {
    if (!changed || confirming.current) return;
    confirming.current = true;
    setBusy(true);
    try {
      edit({ op: "rebase", field: changed.field, keep });
      await draft.flushAll();
      setChanged(null);
      await confirmOnce();
    } finally {
      confirming.current = false;
      setBusy(false);
    }
  }

  function toBrief() {
    const el = document.getElementById("company-brief");
    el?.scrollIntoView?.({ block: "start", behavior: "smooth" });
    el?.focus({ preventScroll: true });
  }

  // правка после подтверждения: прежний итог и зов к брифу относились не к ней
  useEffect(() => {
    if (dirtyNow) setOutcome((o) => (o?.saved ? null : o));
  }, [dirtyNow]);

  // «Начали проверку, новое придет предложениями» верно, пока проверка идет: рядом с ее итогом строка лишняя
  const wasRunning = useRef(status.running);
  useEffect(() => {
    if (wasRunning.current && !status.running) setRefreshNote(null);
    wasRunning.current = status.running;
  }, [status.running]);

  async function refresh() {
    setRefreshNote(null);
    setRefreshing(true);
    try {
      setRefreshNote(await draft.refresh());
    } finally {
      setRefreshing(false);
    }
  }

  const refill = !readOnly && (
    <button type="button" className="btn" disabled={busy || refreshing || status.running || approving} onClick={() => void refresh()}>
      {refreshing || status.running ? "Изучаем сайт…" : "Заполнить с сайта"}
    </button>
  );
  const version = `${view.version}:${view.saved_at}:${view.confirmed_at}`;
  if (review && mode === "wizard") return (
    <div className="cp stack-lg">
      <BriefPublicCard key={me.client.id} version={version} dirty={dirtyNow} onDone={onConfirmed} onBusy={setApproving} />
      <div className="row cp-actions-row">
        <button type="button" className="btn ghost" disabled={approving} onClick={() => setReview(false)}>Вернуться к сведениям</button>
        <button type="button" className="btn ghost" disabled={approving} onClick={onLater}>Подтвердить позже</button>
      </div>
    </div>
  );

  return (
    <Typing.Provider value={draft}>
    <div className="cp stack-lg">
      <div className="stack">
        {mode === "wizard" ? <h2 className="cp-title">{WIZARD_TITLE}</h2> : <PageHead title="О компании" />}
        {mode === "wizard" ? <>
          <p className="cp-lead">{status.running ? LEAD_LOOKING : LEAD}.</p>
          <p className="small muted">{WHY}.</p>
        </> : <>
          <div id="company-brief" className="page-anchor" tabIndex={-1}>
            <BriefPublicCard compact key={me.client.id} version={version} dirty={dirtyNow || busy} onBusy={setApproving} unfilled={readOnly ? undefined : missing} onOffer={setBriefWaits} />
          </div>
        </>}
        {/* смотрящему чужой кабинет ход изучения ни к чему; неполноту сведений говорим ему одной строкой */}
        {me.view_only && !status.running && status.tone === "warn" && <p className="small muted" role="status">{status.text.split(":")[0]}.</p>}
        {(status.running || (!me.view_only && (!folded || status.tone === "warn"))) && <div className={`cp-status ${status.tone}`} role="status" aria-live="polite">
          {status.running && <span className="cp-spin" aria-hidden="true" />}
          <span>{status.text}.</span>
        </div>}
        {refreshNote && <p className="small muted" role="status">{refreshNote}.</p>}
        {draft.startNote && <Banner kind="warn">{draft.startNote}</Banner>}
        {mode === "settings" && view.changes_pending > 0 && !showChanges && (
          <Banner kind="info">
            На сайте нашли изменения: {view.changes_pending}.{" "}
            <button type="button" className="cp-link" onClick={() => setShowChanges(true)}>
              Посмотреть
            </button>
          </Banner>
        )}
        {/* в чужом кабинете «только просмотр» уже сказано полосой сверху */}
        {readOnly && !me.view_only && <Banner kind="info">Только просмотр: менять сведения может владелец или редактор проекта.</Banner>}
      </div>

      {showChanges && <ChangesList draft={draft} readOnly={readOnly} onClose={() => setShowChanges(false)} />}

      {folded ? <CompanySummary view={view} readOnly={readOnly} onOpen={() => setOpened(true)} more={refill} /> : <>
      {mode === "settings" && refill && <div className="row cp-actions-row">{refill}</div>}
      <Section title="Главное">
        <div className="stack-lg">
          {lay.main.map((f) => (
            <FieldBlock key={f.id} field={f} edit={edit} readOnly={readOnly} fresh={draft.fresh} />
          ))}
        </div>
      </Section>

      {view.questions.length > 0 && (
        <Section title={`Несколько вопросов (${view.questions.length})`}>
          {mode === "wizard" && <p className="small muted">Выберите подходящее нажатием. Писать текст не обязательно.</p>}
          <div className="cp-qs">
            {view.questions.map((q) => (
              <Question key={q.id} q={q} edit={edit} readOnly={readOnly} />
            ))}
          </div>
        </Section>
      )}

      {lay.sensitive.length > 0 && <SensitiveBlock groups={lay.sensitive} edit={edit} readOnly={readOnly} fresh={draft.fresh} />}

      {lay.extra.length > 0 && (
        <section className="sec cp-extra" aria-label="Дополнительно">
          <button type="button" className="cp-extra-toggle" aria-expanded={extraOpen} onClick={() => setExtraOpen((x) => !x)}>
            <span className="sec-title">Дополнительно</span>
            <span className="small muted">{extraOpen ? "Свернуть" : "Источники, тематика, стиль текстов, конкуренты, ограничения"}</span>
          </button>
          {extraOpen && (
            <div className="stack-lg">
              {lay.extra.map((f) => (
                <FieldBlock key={f.id} field={f} edit={edit} readOnly={readOnly} fresh={draft.fresh} />
              ))}
            </div>
          )}
        </section>
      )}

      <CompanyDraftDownload profile={view} disabled={dirtyNow} />

      <div className="cp-foot" ref={outcomeRef} tabIndex={-1}>
        {changed && <FieldChanged c={changed} busy={busy} onPick={(k) => void pick(k)} />}
        {outcome && (
          <Banner kind={outcome.tone}>
            {outcome.text}
            {/* бриф подтверждают отдельной кнопкой вверху длинной страницы: зовем туда, пока он этого ждет */}
            {outcome.saved && briefWaits && <> {outcome.saved === "last" ? "Остался один шаг: прочитайте" : "Прочитайте"} бриф для ИИ-автора и подтвердите его. <button type="button" className="cp-link" onClick={toBrief}>Перейти к брифу</button></>}
          </Banner>
        )}
        {draft.saveError && <Banner kind="crit">{draft.saveError}</Banner>}
        {missing.length > 0 && <p className="small muted">Не заполнено обязательное: {missing.map(fieldLabel).join(", ")}.</p>}
        {extraUnseen && !outcome && <p className="small muted">Не просмотрено: Дополнительно. Без просмотра эти поля не подтверждаются.</p>}
        <div className="row cp-actions-row">
          {!readOnly && (
            <button type="button" className="btn primary" disabled={busy || approving || !canConfirm} onClick={() => void doConfirm()}>
              {busy ? "Подтверждаем…" : mode === "wizard" ? "Подтвердить и продолжить" : "Подтвердить изменения"}
            </button>
          )}
          {mode === "wizard" && onLater && (
            <button
              type="button"
              className="btn ghost"
              disabled={busy}
              onClick={async () => {
                await draft.flushAll();
                onLater();
              }}
            >
              Дополнить позже
            </button>
          )}
          <span className="small muted cp-save" role="status" aria-live="polite">
            {SAVE_TEXT[draft.saveStatus]}
          </span>
        </div>
      </div>
      </>}
    </div>
    </Typing.Provider>
  );
}

/** Длиннее одной строки: в списке начало, полностью по нажатию. Короче не обрезаем и на телефоне. */
const LONG_VALUE = 60;

/** Подтвержденные сведения строками: одна строка на поле, длинное раскрывается. */
function CompanySummary({ view, readOnly, onOpen, more }: { view: CompanyProfileState; readOnly: boolean; onOpen: () => void; more: ReactNode }) {
  return (
    <div className="set set-long">
      <Group title="Сведения для статей">
        {view.fields.map((f) => {
          const text = f.items.map((i) => i.text).join(", ") || answerOf(view, f.id);
          return (
            <Row key={f.id} id={`company-${f.id}`} title={fieldLabel(f.id)} value={text ? <span className={text.length > LONG_VALUE ? "set-clip set-clip-1" : undefined}>{text}</span> : "Не заполнено"}>
              {text.length > LONG_VALUE && <p className="small">{text}</p>}
            </Row>
          );
        })}
      </Group>
      {!readOnly && <div className="row"><button type="button" className="btn" onClick={onOpen}>Изменить сведения</button>{more}</div>}
    </div>
  );
}

/** Экран «Настройки -> О компании»: новый вид при включенном выключателе, иначе прежняя анкета. */
export default function CompanyProfileScreen() {
  const me = useMe();
  const draft = useCompanyDraft({ canWrite: canWriteCompany(me) });
  if (draft.load.status === "off") return <Brief />;
  if (draft.load.status === "loading" || (draft.load.status === "ready" && !draft.view))
    return (
      <>
        <PageHead title="О компании" />
        <LoadingBlock rows={5} label="Загружаем сведения о компании" />
      </>
    );
  // Сбой без знания «включено ли» (5xx, обрыв): прежняя анкета, как у useCompanyOn в «Аккаунте» и «Подключениях», иначе
  // контакт и каналы были бы недоступны нигде. Анкета и PUT /api/brief работают и при включенном «О компании».
  if (draft.load.status === "error")
    return (
      <>
        <Banner kind="warn">
          <span>
            Сведения о компании открыты анкетой: сервер не ответил ({draftErrorText(draft.load.error).replace(/\.$/, "")}).{" "}
            <button type="button" className="cp-link" onClick={draft.retryLoad}>
              Повторить
            </button>
          </span>
        </Banner>
        <Brief />
      </>
    );
  return <CompanyProfileForm draft={draft} view={draft.view!} mode="settings" />;
}

/** Шаг мастера «О компании» между «Google» и «Блогом». Выключатель выключен: шага нет, сюда не попадаем; на всякий случай идем дальше. */
export function CompanyStep({ onNext, onLater }: { onNext: () => void; onLater: () => void }) {
  const me = useMe();
  const draft = useCompanyDraft({ canWrite: canWriteCompany(me) });
  useEffect(() => {
    if (draft.load.status === "off") onNext();
  }, [draft.load.status, onNext]);
  if (draft.load.status === "loading" || draft.load.status === "off" || !draft.view) {
    if (draft.load.status === "error")
      return <ErrorState title="Не удалось загрузить сведения о компании" hint={draftErrorText(draft.load.error)} onRetry={draft.retryLoad} />;
    return <LoadingBlock rows={5} label="Загружаем сведения о компании" />;
  }
  return (
    <section className="cp-step" aria-label="О компании">
      <CompanyProfileForm draft={draft} view={draft.view} mode="wizard" onConfirmed={onNext} onLater={onLater} />
    </section>
  );
}
