import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { AiPanelAdmin, AiPanelDraft } from "../api/types";
import { useAlive } from "../ui/useAlive";
import { Banner, ErrorState, LoadingBlock, toast } from "../ui/kit";
import { issueText, probeErrorText } from "./aiProbeModel";

/** Меньше вопросов о нише утвердить нельзя, поэтому «Убрать» у них есть, только когда их больше (ai_panel.MIN_GENERAL). */
const MIN_GENERAL = 15;
type NewQuestion = { text: string; kind: "general" | "branded" };

/** Вопросы одного клиента к нейросетям: подготовить, поправить, утвердить. Нейросети здесь не вызываются. */
export function AiPanelEditor({ clientId, onChanged }: { clientId: string; onChanged: () => void }) {
  const api = useApi();
  const alive = useAlive();
  const [panel, setPanel] = useState<AiPanelAdmin | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [edit, setEdit] = useState<{ key: string; text: string } | null>(null);
  const [fresh, setFresh] = useState<NewQuestion | null>(null);
  const [names, setNames] = useState<string | null>(null);

  const [round, setRound] = useState(0);
  useEffect(() => {
    let active = true;
    setLoadError(null);
    api.getAiPanel(clientId).then((p) => { if (active) setPanel(p); }, (e: unknown) => { if (active) setLoadError(probeErrorText(e)); });
    return () => { active = false; };
  }, [api, clientId, round]);

  const clear = () => { setEdit(null); setFresh(null); setNames(null); };
  /** `saved` убирает только сохраненную правку: набранное рядом остается. */
  async function act(work: () => Promise<AiPanelAdmin>, done?: string, saved: () => void = clear) {
    setBusy(true);
    setError(null);
    try {
      const next = await work();
      if (!alive.current) return;
      setPanel(next);
      saved();
      if (done) toast(done);
      onChanged();
    } catch (e) {
      if (alive.current) setError(probeErrorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (loadError) return <ErrorState title="Не удалось загрузить вопросы" hint={loadError} onRetry={() => setRound(round + 1)} />;
  if (!panel) return <LoadingBlock rows={2} label="Загружаем вопросы" />;
  const { draft, approved } = panel;
  const shown = draft ?? approved;
  if (!shown) {
    return (
      <div className="stack">
        <p className="small muted">Соберем до 20 вопросов по анкете и сайту клиента. Это бесплатно.</p>
        {error && <Banner kind="crit">{error}</Banner>}
        <div className="row"><button type="button" className="btn admin sm" disabled={busy} onClick={() => void act(() => api.startAiPanel(clientId))}>{busy ? "Готовим…" : "Подготовить вопросы"}</button></div>
      </div>
    );
  }
  const brands = names ?? shown.brands.join("\n");
  const unsaved = (names !== null && names !== shown.brands.join("\n")) || edit !== null || fresh !== null;
  return (
    <div className="stack">
      {draft && draft.problems.length > 0 && (
        <Banner kind="warn">
          <b>Утвердить пока нельзя.</b>
          <ul className="probe-issues">{draft.problems.map((p, i) => <li key={i}>{issueText(p, draft.questions)}</li>)}</ul>
        </Banner>
      )}
      {draft && draft.warnings.length > 0 && <ul className="small muted probe-issues">{draft.warnings.map((p, i) => <li key={i}>{issueText(p, draft.questions)}</li>)}</ul>}
      {draft ? (
        <div className="field">
          <label htmlFor={`names-${clientId}`}>Как называют компанию</label>
          <textarea id={`names-${clientId}`} className="input" rows={Math.min(6, brands.split("\n").length + 1)} value={brands} disabled={busy}
            aria-describedby={`names-h-${clientId}`} onChange={(e) => setNames(e.target.value)} />
          <span className="hint" id={`names-h-${clientId}`}>Каждое название с новой строки. По ним видно, назвала ли нейросеть компанию.</span>
          {names !== null && names !== shown.brands.join("\n") && (
            <div className="row"><button type="button" className="btn sm" disabled={busy}
              onClick={() => void act(() => api.setAiPanelBrands(clientId, names.split("\n").map((x) => x.trim()).filter(Boolean), draft), "Названия сохранены", () => setNames(null))}>Сохранить названия</button></div>
          )}
        </div>
      ) : <p className="small">Компанию называют: {shown.brands.join(", ") || "нет данных"}.</p>}
      <Questions panel={shown} editable={!!draft} busy={busy || fresh !== null} edit={edit} setEdit={setEdit}
        onSave={(key, text) => void act(() => api.setAiPanelQuestion(clientId, key, text), "Вопрос сохранен", () => setEdit(null))}
        onRemove={(key) => void act(() => api.removeAiPanelQuestion(clientId, key), "Вопрос убран", () => {})} />
      {draft && (fresh === null
        ? <div className="row"><button type="button" className="btn sm" disabled={busy || edit !== null} onClick={() => setFresh({ text: "", kind: "general" })}>Добавить вопрос</button></div>
        : <AddQuestion value={fresh} busy={busy} onChange={setFresh} onCancel={() => { setFresh(null); setError(null); }}
            onAdd={() => void act(() => api.addAiPanelQuestion(clientId, fresh.text.trim(), fresh.kind), "Вопрос добавлен", () => setFresh(null))} />)}
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        {draft ? (
          <>
            <button type="button" className="btn admin sm" disabled={busy || unsaved || draft.problems.length > 0} onClick={() => void act(() => api.approveAiPanel(clientId), "Вопросы утверждены")}>Утвердить вопросы</button>
            <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void act(() => api.dropAiPanel(clientId), "Список удален")}>{approved ? "Оставить прежние" : "Удалить список"}</button>
          </>
        ) : <button type="button" className="btn sm" disabled={busy} onClick={() => void act(() => api.startAiPanel(clientId))}>Изменить</button>}
      </div>
      {draft && unsaved && <p className="small muted">Сначала сохраните правку.</p>}
      {draft && approved && <p className="small muted">Сейчас действует прежний список. После утверждения нового сравнение с прошлыми замерами начнется заново.</p>}
    </div>
  );
}

function AddQuestion({ value, busy, onChange, onAdd, onCancel }: { value: NewQuestion; busy: boolean; onChange: (v: NewQuestion) => void; onAdd: () => void; onCancel: () => void }) {
  return (
    <form className="stack" aria-label="Новый вопрос" onSubmit={(e) => { e.preventDefault(); onAdd(); }}>
      <textarea className="input" rows={3} maxLength={300} aria-label="Новый вопрос" value={value.text} disabled={busy} autoFocus onChange={(e) => onChange({ ...value, text: e.target.value })} />
      <fieldset className="stack" style={{ border: 0, margin: 0, padding: 0 }} disabled={busy}>
        <legend className="small">О чем вопрос</legend>
        {([["general", "О нише: как спрашивает покупатель, без названия компании"], ["branded", "О компании: с ее названием или сайтом"]] as const).map(([kind, label]) => (
          <label key={kind} className="check-row"><input type="radio" name="new-question-kind" checked={value.kind === kind} onChange={() => onChange({ ...value, kind })} /><span>{label}</span></label>
        ))}
      </fieldset>
      <div className="row">
        <button type="submit" className="btn sm" disabled={busy || value.text.trim() === ""}>Добавить</button>
        <button type="button" className="btn ghost sm" disabled={busy} onClick={onCancel}>Отмена</button>
      </div>
    </form>
  );
}

function Questions({ panel, editable, busy, edit, setEdit, onSave, onRemove }: {
  panel: AiPanelDraft;
  editable: boolean;
  busy: boolean;
  edit: { key: string; text: string } | null;
  setEdit: (v: { key: string; text: string } | null) => void;
  onSave: (key: string, text: string) => void;
  onRemove: (key: string) => void;
}) {
  const spare = panel.questions.filter((q) => q.kind === "general").length > MIN_GENERAL;
  return (
    <ol className="probe-questions" aria-label="Вопросы нейросетям">
      {panel.questions.map((q, i) => (
        <li key={q.key}>
          {edit?.key === q.key ? (
            <form className="stack" onSubmit={(e) => { e.preventDefault(); onSave(q.key, edit.text.trim()); }}>
              <textarea className="input" rows={3} maxLength={300} aria-label={`Вопрос ${i + 1}`} value={edit.text} disabled={busy} autoFocus
                onChange={(e) => setEdit({ key: q.key, text: e.target.value })} />
              <div className="row">
                <button type="submit" className="btn sm" disabled={busy}>Сохранить</button>
                <button type="button" className="btn ghost sm" disabled={busy} onClick={() => setEdit(null)}>Отмена</button>
              </div>
            </form>
          ) : (
            <div className="probe-q">
              <span>{q.text}</span>
              {editable && (
                <span className="probe-act">
                  <button type="button" className="btn ghost sm" disabled={busy || edit !== null} aria-label={`Изменить вопрос ${i + 1}`} onClick={() => setEdit({ key: q.key, text: q.text })}>Изменить</button>
                  {(q.kind === "branded" || spare) && <button type="button" className="btn ghost sm" disabled={busy || edit !== null} aria-label={`Убрать вопрос ${i + 1}`} onClick={() => onRemove(q.key)}>Убрать</button>}
                </span>
              )}
            </div>
          )}
        </li>
      ))}
    </ol>
  );
}
