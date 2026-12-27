import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { clearSectionDraft, draftOwner, loadSectionDraft, saveSectionDraft, type FieldDraft, type SectionDraft } from "../briefDrafts";
import type { Brief as BriefDto, BriefData, BriefField } from "../api/types";
import { errorText } from "../errors";
import { BRIEF_SECTIONS, CHANNEL_LABELS, briefErrorText, joinChannels, overLimitText, parseChannels, piiFindings, textLength, type FieldDef, type SectionDef } from "../brief-fields";
import { BRIEF_CHANNELS } from "../api/types";
import BriefPublicCard from "./BriefPublicCard";
import { Group, Row } from "./SettingRows";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, toast, useAsync } from "../ui/kit";
import { readOnly as onlyReads } from "../roles";

function WhereTag({ where }: { where: FieldDef["where"] }) {
  return where === "cloud" ? <span className="where cloud" title="Попадет в облачный бриф для ИИ-автора статей">Читает ИИ-автор</span> : <span className="where" title="Хранится на сервере в России, в облако не уходит">Только у нас на сервере</span>;
}

/** Поле хранится во вкладке, пока не сохранено: только поля для ИИ-автора. Контакты (`where: "server"`: имя, телефон, почта)
 * в хранилище браузера не кладем: их три коротких, потеря дешевле копии личных данных во вкладке (приемка PR 705, С4). */
const keepsDraft = (f: FieldDef) => f.where === "cloud";

/** Правка поля: что введено и от какого сохраненного значения начинали (base). Поле без правки всегда показывает сохраненное:
 * чужое сохранение нетронутого поля не становится «вашей правкой» (приемка PR 705, Н2). base не переезжает до сохранения
 * или отмены: так «сохранили в другом месте» видно при каждом открытии, а не один раз (С2). */
type Edits = Record<string, FieldDraft>;

/** Правки раздела, оставленные в этой вкладке (Issue #694). */
function restore(def: SectionDef, saved: BriefData, stored: SectionDraft | null): Edits {
  const edits: Edits = {};
  for (const f of def.fields) {
    const d = stored?.[f.id];
    if (d && keepsDraft(f) && d.value !== (saved[f.id] ?? "")) edits[f.id] = { base: d.base, value: d.value };
  }
  return edits;
}

/** Раздел анкеты с кнопкой «Сохранить раздел». Экспорт: каналы и контакт при включенном «О компании» живут на других экранах (BriefPart.tsx). */
export function Section({ def, saved, owner, onSaved, onDirty, row = false, readOnly = false }: { row?: boolean; readOnly?: boolean; def: SectionDef; saved: BriefData; owner: string | null; onSaved: (b: BriefDto) => void; onDirty?: (id: string, dirty: boolean) => void }) {
  const api = useApi();
  const [initial] = useState(() => restore(def, saved, owner ? loadSectionDraft(owner, def.id) : null));
  const [edits, setEdits] = useState<Edits>(initial);
  const [restored, setRestored] = useState(Object.keys(initial).length > 0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showErrors, setShowErrors] = useState(false);

  const savedOf = (id: string) => saved[id as BriefField] ?? "";
  // Что на экране: правка, если она отличается от сохраненного, иначе сохраненное (в том числе пришедшее из другого места).
  const live = (id: string) => (id in edits && edits[id].value !== savedOf(id) ? edits[id] : null);
  const shown = (id: BriefField) => live(id)?.value ?? savedOf(id);
  const dirty = def.fields.some((f) => live(f.id) !== null);
  // Правку начинали от одного сохраненного значения, а сейчас сохранено другое: раздел сохранили в другом месте.
  useEffect(() => { onDirty?.(def.id, dirty || busy); }, [onDirty, def.id, dirty, busy]);
  useEffect(() => () => { onDirty?.(def.id, false); }, [onDirty, def.id]);
  const conflict = def.fields.some((f) => {
    const e = live(f.id);
    return e !== null && e.base !== savedOf(f.id);
  });
  // Ни одно поле раздела не сохранено: «Сохранено» у пустого раздела вводило в заблуждение (E2E #558).
  // У каналов пустое поле законный выбор «только сайт», поэтому там пометка «Только сайт».
  const empty = def.fields.every((f) => !savedOf(f.id).trim());
  const pii: Partial<Record<BriefField, string[]>> = {};
  for (const f of def.fields) if (f.where === "cloud") pii[f.id] = piiFindings(shown(f.id));
  const hasPii = Object.values(pii).some((x) => x && x.length > 0);
  // Длиннее предела сервера: говорим сразу и у самого поля, а не отказом после нажатия (предел не режем через maxLength:
  // вставленный длинный текст молча обрезался бы).
  const over: Partial<Record<BriefField, string>> = {};
  for (const f of def.fields) {
    const t = f.channels ? null : overLimitText(f, shown(f.id));
    if (t) over[f.id] = t;
  }
  const hasOver = Object.keys(over).length > 0;
  const missing = def.fields.some((f) => f.required && !savedOf(f.id).trim());
  // в строке «О компании» раскрыто сразу то, что требует действия: обязательное не заполнено или вернулись правки
  const [open] = useState(missing || Object.keys(initial).length > 0);

  // Введенное, но не сохраненное помнится во вкладке до сохранения раздела: переход в меню, обновление страницы и вход
  // после истекшего сеанса его не теряют (Issue #694). Только поля с правкой; совпало с сохраненным: запись снимается.
  useEffect(() => {
    if (!owner) return;
    const fields: SectionDraft = {};
    for (const f of def.fields) {
      const e = edits[f.id];
      if (keepsDraft(f) && e && e.value !== (saved[f.id] ?? "")) fields[f.id] = e;
    }
    saveSectionDraft(owner, def.id, fields);
  }, [owner, def, edits, saved]);

  /** Правка поля: base запоминается при первом отличии от сохраненного, правка снимается, когда поле снова совпало с сохраненным. */
  function edit(id: BriefField, value: string) {
    const now = savedOf(id);
    setEdits((m) => {
      const rest = { ...m };
      if (value === now) delete rest[id];
      else rest[id] = { base: m[id] && m[id].value !== now ? m[id].base : now, value };
      return rest;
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
    setEdits({});
    setRestored(false);
    setShowErrors(false);
    if (owner) clearSectionDraft(owner, def.id);
  }

  async function save() {
    setShowErrors(true);
    if (hasPii || hasOver) return;
    setBusy(true);
    setError(null);
    try {
      const sent: BriefData = Object.fromEntries(def.fields.map((f) => [f.id, shown(f.id)]));
      const patch: BriefData = {};
      for (const f of def.fields) patch[f.id] = (sent[f.id] ?? "").trim();
      const b = await api.saveBrief(patch);
      // На экране и в базе правок то, что сохранил сервер (он еще убирает невидимые знаки), а не отправленное (Н1).
      // Пока шел запрос, поле могли поправить: такое введенное не затираем, оно остается правкой от только что сохраненного
      // значения (С1); если введенное совпало с сохраненным, правки нет (Ж2).
      const stored = (id: string) => b.data[id as BriefField] ?? "";
      setEdits((m) => {
        const next: Edits = {};
        for (const [id, e] of Object.entries(m)) {
          if (e.value !== (sent[id as BriefField] ?? "") && e.value !== stored(id)) next[id] = { base: stored(id), value: e.value };
        }
        return next;
      });
      onSaved(b);
      setShowErrors(false);
      setRestored(false);
      toast(`Сохранено: ${def.title}`);
    } catch (e) {
      setError(briefErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  const state = empty ? (def.id === "channels" ? "Только сайт" : "Не заполнено") : "Сохранено";
  const badge = dirty ? <Badge tone="warn">Есть несохраненные правки</Badge> : row && missing ? <Badge tone="warn">Нужно заполнить</Badge> : row ? state : <Badge plain>{state}</Badge>;
  const card = (
    <section className="card brief-part" aria-labelledby={`b-${def.id}`}>
      <div className="panel-title">
        <h2 id={`b-${def.id}`}>{def.title}</h2>
        {!row && badge}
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
          const tooLong = over[f.id];
          const common = {
            id,
            className: `input ${found.length || tooLong ? "invalid" : ""}`,
            value: shown(f.id),
            onChange: (e: { target: { value: string } }) => edit(f.id, e.target.value),
            readOnly,
            placeholder: f.placeholder,
            "aria-invalid": found.length > 0 || !!tooLong,
            "aria-describedby": `${id}-d`,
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
                        disabled={readOnly}
                        checked={parseChannels(shown(f.id)).includes(c)}
                        onChange={(e) => {
                          const now = parseChannels(shown(f.id)).filter((x) => x !== c);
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
                {tooLong && (
                  <p className="error-text" role="alert">
                    {tooLong}
                  </p>
                )}
                {!tooLong && !f.channels && textLength(shown(f.id)) > f.limit * 0.8 && (
                  <p className="small muted">
                    {textLength(shown(f.id))} из {f.limit} знаков
                  </p>
                )}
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
      {!readOnly && (
        <div className="row">
          <button className="btn primary" onClick={() => void save()} disabled={busy || !dirty || hasOver}>
            {busy ? "Сохраняем…" : row ? "Сохранить" : "Сохранить раздел"}
          </button>
        </div>
      )}
    </section>
  );
  return row ? <Row id={`brief-${def.id}`} title={def.title} value={badge} open={open}>{card}</Row> : card;
}

export default function Brief() {
  const api = useApi();
  const q = useAsync(() => api.getBrief(), [api]);
  const [override, setOverride] = useState<BriefDto | null>(null);
  const [dirtySections, setDirtySections] = useState<Record<string, boolean>>({});
  const onDirty = useCallback((id: string, dirty: boolean) => {
    setDirtySections((prev) => prev[id] === dirty ? prev : { ...prev, [id]: dirty });
  }, []);
  // Чьи правки помнить: человек и проект. Вне сессии (отдельные тесты экрана) правки во вкладке не храним.
  const session = useSessionOptional();
  // Режим поддержки (админ смотрит клиента): правки во вкладке не храним, иначе после закрытия поддержки они показались бы
  // вместо данных клиента (приемка PR 705, С3).
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = me && !onlyReads(me) ? draftOwner(me.user.id, me.client.id) : null;
  const readOnly = me !== null && onlyReads(me); // бриф клиента только для просмотра (Issue #623); запись отклонит и сервер

  if (q.status === "loading") return (<><PageHead title="Бриф о компании" /><LoadingBlock rows={5} label="Загружаем бриф" /></>);
  if (q.status === "error") return (<><PageHead title="Бриф о компании" /><ErrorState title="Не удалось загрузить бриф" hint={errorText(q.error)} onRetry={q.retry} /></>);

  const brief = override ?? q.data;
  const rows = (ids: string[]) => BRIEF_SECTIONS.filter((s) => ids.includes(s.id)).map((s) => (
    <Section key={s.id} row def={s} saved={brief.data} owner={owner} onSaved={setOverride} onDirty={onDirty} readOnly={readOnly} />
  ));
  return (
    <div className="set">
      <PageHead title="Бриф о компании" sub="Факты для статей берутся только отсюда. Все, кроме контактов, читает ИИ-автор." />
      {/* в чужом кабинете это уже сказано полосой сверху */}
      {readOnly && !me?.view_only && <Banner kind="admin">Бриф клиента только для просмотра, поля не редактируются.</Banner>}
      <BriefPublicCard compact version={brief.updated_at} dirty={Object.values(dirtySections).some(Boolean)} />
      <Group title="Для статей">{rows(["company", "experience", "market", "rules"])}</Group>
      <Group title="Анонсы и связь">{rows(["channels", "contact"])}</Group>
      {brief.updated_at && <p className="small muted">Последнее сохранение: {fmtDate(brief.updated_at)}.</p>}
    </div>
  );
}
