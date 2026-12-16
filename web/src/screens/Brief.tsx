import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { clearSectionDraft, draftOwner, loadSectionDraft, saveSectionDraft, type SectionDraft } from "../briefDrafts";
import type { Brief as BriefDto, BriefData, BriefField } from "../api/types";
import { BRIEF_SECTIONS, CHANNEL_LABELS, briefFilled, joinChannels, parseChannels, piiFindings, type FieldDef, type SectionDef } from "../brief-fields";
import { BRIEF_CHANNELS } from "../api/types";
import { errorText } from "../errors";
import BriefPublicCard from "./BriefPublicCard";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, toast, useAsync } from "../ui/kit";

function WhereTag({ where }: { where: FieldDef["where"] }) {
  return where === "cloud" ? <span className="where cloud" title="Попадет в облачный бриф для ИИ-автора статей">Читает ИИ-автор</span> : <span className="where" title="Хранится на сервере в России, в облако не уходит">Только у нас на сервере</span>;
}

/** Поле хранится во вкладке, пока не сохранено: только поля для ИИ-автора. Контакты (`where: "server"`: имя, телефон, почта)
 * в хранилище браузера не кладем: их три коротких, потеря дешевле копии личных данных во вкладке (приемка PR 705, С4). */
const keepsDraft = (f: FieldDef) => f.where === "cloud";

/** Правки раздела, оставленные в этой вкладке (Issue #694): что вернуть в поля и от какого сохраненного значения их начинали
 * (base). base фиксируется, пока поле не сохранено или правка не отменена: так «сохранили в другом месте» видно при каждом
 * открытии, а не один раз. */
function restore(def: SectionDef, saved: BriefData, stored: SectionDraft | null): { draft: BriefData; bases: Record<string, string>; restored: boolean } {
  const draft: BriefData = Object.fromEntries(def.fields.map((f) => [f.id, saved[f.id] ?? ""]));
  const bases: Record<string, string> = {};
  for (const f of def.fields) {
    const d = stored?.[f.id];
    if (!d || !keepsDraft(f) || d.value === (saved[f.id] ?? "")) continue;
    draft[f.id] = d.value;
    bases[f.id] = d.base;
  }
  return { draft, bases, restored: Object.keys(bases).length > 0 };
}

function Section({ def, saved, owner, onSaved }: { def: SectionDef; saved: BriefData; owner: string | null; onSaved: (b: BriefDto) => void }) {
  const api = useApi();
  const [initial] = useState(() => restore(def, saved, owner ? loadSectionDraft(owner, def.id) : null));
  const [draft, setDraft] = useState<BriefData>(initial.draft);
  const draftRef = useRef(draft); // введенное к моменту ответа сервера на сохранение
  draftRef.current = draft;
  // Сохраненное значение, от которого начали править поле: не переезжает, когда сохраненное сменилось в другом месте.
  const [bases, setBases] = useState<Record<string, string>>(initial.bases);
  const [restored, setRestored] = useState(initial.restored);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showErrors, setShowErrors] = useState(false);

  const differs = (id: BriefField) => (draft[id] ?? "") !== (saved[id] ?? "");
  const dirty = def.fields.some((f) => differs(f.id));
  // Правку начинали от одного сохраненного значения, а сейчас сохранено другое: раздел сохранили в другом месте.
  const conflict = def.fields.some((f) => differs(f.id) && f.id in bases && bases[f.id] !== (saved[f.id] ?? ""));
  // Ни одно поле раздела не сохранено: «Сохранено» у пустого раздела вводило в заблуждение (E2E #558).
  // У каналов пустое поле законный выбор «только сайт», поэтому там пометка «Только сайт».
  const empty = def.fields.every((f) => !(saved[f.id] ?? "").trim());
  const pii: Partial<Record<BriefField, string[]>> = {};
  for (const f of def.fields) if (f.where === "cloud") pii[f.id] = piiFindings(draft[f.id] ?? "");
  const hasPii = Object.values(pii).some((x) => x && x.length > 0);

  // Введенное, но не сохраненное помнится во вкладке до сохранения раздела: переход в меню, обновление страницы и вход
  // после истекшего сеанса его не теряют (Issue #694). Совпало с сохраненным: запись снимается.
  useEffect(() => {
    if (!owner) return;
    const fields: SectionDraft = {};
    for (const f of def.fields) {
      const value = draft[f.id] ?? "";
      if (keepsDraft(f) && value !== (saved[f.id] ?? "")) fields[f.id] = { base: bases[f.id] ?? saved[f.id] ?? "", value };
    }
    saveSectionDraft(owner, def.id, fields);
  }, [owner, def, draft, saved, bases]);

  /** Правка поля: base запоминается при первом отличии от сохраненного и снимается, когда поле снова совпало с сохраненным. */
  function edit(id: BriefField, value: string) {
    setDraft((d) => ({ ...d, [id]: value }));
    const now = saved[id] ?? "";
    setBases((b) => {
      if (value === now) {
        if (!(id in b)) return b;
        const rest = { ...b };
        delete rest[id];
        return rest;
      }
      return id in b ? b : { ...b, [id]: now };
    });
  }

  // Закрытие или обновление вкладки с несохраненными правками: браузер переспросит (правки во вкладке живут, пока она открыта).
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function discard() {
    setDraft(Object.fromEntries(def.fields.map((f) => [f.id, saved[f.id] ?? ""])));
    setBases({});
    setRestored(false);
    setShowErrors(false);
    if (owner) clearSectionDraft(owner, def.id);
  }

  async function save() {
    setShowErrors(true);
    if (hasPii) return;
    setBusy(true);
    setError(null);
    try {
      const sent: BriefData = { ...draft };
      const patch: BriefData = {};
      for (const f of def.fields) patch[f.id] = (sent[f.id] ?? "").trim();
      const b = await api.saveBrief(patch);
      // Пока шел запрос, поле могли поправить: такое введенное не затираем отправленным, оно остается правкой от только что
      // сохраненного значения (приемка PR 705, С1). Поле без новых правок получает сохраненный вид (без пробелов по краям).
      const typed = new Set(def.fields.filter((f) => (draftRef.current[f.id] ?? "") !== (sent[f.id] ?? "")).map((f) => f.id));
      setDraft((d) => {
        const next = { ...d };
        for (const f of def.fields) if (!typed.has(f.id)) next[f.id] = patch[f.id];
        return next;
      });
      setBases(Object.fromEntries([...typed].map((id) => [id, patch[id] ?? ""])));
      onSaved(b);
      setShowErrors(false);
      setRestored(false);
      toast(`Сохранено: ${def.title}`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card brief-part" aria-labelledby={`b-${def.id}`}>
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id={`b-${def.id}`}>{def.title}</h2>
        {dirty ? <Badge tone="warn">Есть несохраненные правки</Badge> : empty ? <Badge plain>{def.id === "channels" ? "Только сайт" : "Не заполнено"}</Badge> : <Badge plain>Сохранено</Badge>}
      </div>
      <p className="small muted">{def.lead}</p>
      {dirty && (restored || conflict) && (
        <Banner kind={conflict ? "warn" : "info"}>
          {restored ? "Вернули правки, которые вы не сохранили. " : ""}
          {conflict
            ? "После начала этих правок раздел сохранили в другом месте (другая вкладка или другой человек): проверьте поля, сохранение заменит сохраненное."
            : "Сохраните раздел или отмените правки."}{" "}
          <button className="btn sm" onClick={discard}>
            Отменить правки
          </button>
        </Banner>
      )}
      <div className="field-group">
        {def.fields.map((f) => {
          const id = `f-${f.id}`;
          const found = showErrors ? (pii[f.id] ?? []) : [];
          const common = {
            id,
            className: `input ${found.length ? "invalid" : ""}`,
            value: draft[f.id] ?? "",
            onChange: (e: { target: { value: string } }) => edit(f.id, e.target.value),
            placeholder: f.placeholder,
            "aria-invalid": found.length > 0,
            "aria-describedby": `${id}-d`,
            maxLength: 4000,
          };
          return (
            <div className="field" key={f.id}>
              <div className="row-between" style={{ gap: 8 }}>
                <label htmlFor={f.channels ? undefined : id} id={`${id}-l`}>
                  {f.label}
                  {f.required && <span className="faint"> · обязательно для запуска</span>}
                </label>
                {/* Облачные поля названы один раз в подзаголовке экрана; метка остается только у полей, которые не уходят ИИ-автору. */}
                {f.where !== "cloud" && <WhereTag where={f.where} />}
              </div>
              {f.channels ? (
                <fieldset className="channels" aria-labelledby={`${id}-l`}>
                  <label className="row">
                    <input type="checkbox" checked disabled /> Сайт (всегда)
                  </label>
                  {BRIEF_CHANNELS.map((c) => (
                    <label className="row" key={c}>
                      <input
                        type="checkbox"
                        checked={parseChannels(draft[f.id]).includes(c)}
                        onChange={(e) => {
                          const now = parseChannels(draft[f.id]).filter((x) => x !== c);
                          edit(f.id, joinChannels(e.target.checked ? [...now, c] : now));
                        }}
                      />{" "}
                      {CHANNEL_LABELS[c]}
                    </label>
                  ))}
                </fieldset>
              ) : f.multiline ? <textarea rows={3} {...common} /> : <input type={f.id === "contact_email" ? "email" : f.id === "contact_phone" ? "tel" : "text"} {...common} />}
              <div id={`${id}-d`}>
                {f.hint && <span className="hint">{f.hint}</span>}
                {found.length > 0 && (
                  <p className="error-text" role="alert">
                    Здесь {found.join(", ")}. Это поле читает ИИ-автор, личные данные сюда не пишем. Контакты вносите в блоке «Контакт для связи».
                  </p>
                )}
              </div>
            </div>
          );
        })}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button className="btn primary" onClick={() => void save()} disabled={busy || !dirty}>
          {busy ? "Сохраняем…" : "Сохранить раздел"}
        </button>
      </div>
    </section>
  );
}

export default function Brief() {
  const api = useApi();
  const q = useAsync(() => api.getBrief(), [api]);
  const [override, setOverride] = useState<BriefDto | null>(null);
  // Чьи правки помнить: человек и проект. Вне сессии (отдельные тесты экрана) правки во вкладке не храним.
  const session = useSessionOptional();
  // Режим поддержки (админ смотрит клиента): правки во вкладке не храним, иначе после закрытия поддержки они показались бы
  // вместо данных клиента (приемка PR 705, С3).
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = me && !me.support ? draftOwner(me.user.id, me.client.id) : null;

  if (q.status === "loading") return (<><PageHead title="Бриф о компании" /><LoadingBlock rows={5} label="Загружаем бриф" /></>);
  if (q.status === "error") return (<><PageHead title="Бриф о компании" /><ErrorState title="Не удалось загрузить бриф" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const brief = override ?? q.data;
  const filled = briefFilled(brief.data);
  return (
    <>
      <PageHead title="Бриф о компании" sub="Факты для статей берутся только отсюда. Все поля, кроме контактов, читает ИИ-автор. Каждый раздел сохраняется отдельно." />
      <Banner kind={filled ? "info" : "warn"}>
        {filled ? "Обязательные поля заполнены." : "Для запуска нужны поля с пометкой «обязательно»."} Последнее сохранение: {fmtDate(brief.updated_at)}.
      </Banner>
      {BRIEF_SECTIONS.map((s) => (
        <Section key={s.id} def={s} saved={brief.data} owner={owner} onSaved={setOverride} />
      ))}
      <BriefPublicCard version={brief.updated_at} />
    </>
  );
}
