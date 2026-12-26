import { useState } from "react";
import type { AdminSection, AdminUser } from "../api/types";
import { ACCESS_TITLE, FINANCE_KEYS, OWN_LEVEL, levelOf, levelsFor, rightsOnScreen, sameRights, setFinance, setLevel, toggleSection } from "./teamModel";

/** Права одного сотрудника: готовый уровень или свой набор. На сервер уходит весь набор сразу, по кнопке. */
export default function TeamRights({ u, catalog, busy, locked, error, onSave, onClose }: {
  u: AdminUser; catalog: AdminSection[]; busy: boolean; locked: boolean; error: string | null; onSave: (sections: string[]) => void; onClose: () => void;
}) {
  // Нетронутое показывает то, что на сервере сейчас. Начатое помнит, от какого набора его начали: набор уходит целиком и иначе вернул бы снятое.
  const [edit, setEdit] = useState<{ from: string[]; to: string[] } | null>(null);
  const draft = edit?.to ?? u.sections;
  const setDraft = (to: string[]) => setEdit({ from: edit?.from ?? u.sections, to });
  const stale = edit !== null && !sameRights(edit.from, u.sections);
  const shown = rightsOnScreen(catalog, u.sections);
  const finance = shown.filter((c) => FINANCE_KEYS.includes(c.key));
  const levels = levelsFor(catalog);
  const level = levelOf(draft, levels);
  // «ДДС и финансы» шире просмотра: открыты оба, значит, открыто все
  const money = FINANCE_KEYS.find((k) => draft.includes(k)) ?? "";
  const id = `rights-${u.id}`;
  return (
    <fieldset className="access" disabled={locked} aria-busy={busy} aria-label={`${ACCESS_TITLE}: ${u.login}`}>
      <div className="field">
        <label htmlFor={`${id}-level`}>Уровень прав</label>
        <select id={`${id}-level`} className="input" value={level?.key ?? ""} onChange={(e) => setDraft(setLevel(draft, levels.find((l) => l.key === e.target.value), catalog))}>
          {!level && <option value="">{OWN_LEVEL}</option>}
          {levels.map((l) => <option key={l.key} value={l.key}>{l.label}</option>)}
        </select>
      </div>
      <div className="team-checks">
        {shown.filter((c) => !FINANCE_KEYS.includes(c.key)).map((sec) => (
          <label key={sec.key} className="check-row">
            <input type="checkbox" checked={draft.includes(sec.key)} onChange={(e) => setDraft(toggleSection(draft, sec.key, e.target.checked, catalog))} aria-labelledby={`${id}-${sec.key}-l`} aria-describedby={`${id}-${sec.key}-h`} />
            <span>
              <b id={`${id}-${sec.key}-l`} className="access-label">{sec.label}</b>
              {sec.hint && <span id={`${id}-${sec.key}-h`} className="xs muted access-hint">{sec.hint}</span>}
              {sec.key === "service_packages" && draft.includes(sec.key) && !draft.includes("clients") && (
                <span className="field-note warn" role="status">Откройте и «Клиенты»: без них назначить тариф негде.</span>
              )}
            </span>
          </label>
        ))}
      </div>
      {finance.length > 0 && (
        <div className="field">
          <label htmlFor={`${id}-money`}>Финансы компании</label>
          <select id={`${id}-money`} className="input" value={money} onChange={(e) => setDraft(setFinance(draft, e.target.value, catalog))} aria-describedby={`${id}-money-h`}>
            <option value="">Нет доступа</option>
            {finance.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
          </select>
          <span id={`${id}-money-h`} className="hint">{finance.find((c) => c.key === money)?.hint ?? "Прибыль, расходы и счет не видны."}</span>
        </div>
      )}
      {stale && <span className="error-text" role="alert">Права этого сотрудника уже изменили. Нажмите «Отмена», откройте их снова и отметьте нужное.</span>}
      {error && <span className="error-text" role="alert">{error}</span>}
      <div className="row">
        <button type="button" className="btn admin" disabled={stale || sameRights(draft, u.sections)} aria-label={`Сохранить права: ${u.login}`} onClick={() => onSave(draft)}>{busy ? "Сохраняем…" : "Сохранить права"}</button>
        <button type="button" className="btn ghost" aria-label={`Закрыть права: ${u.login}`} onClick={onClose}>Отмена</button>
      </div>
    </fieldset>
  );
}
