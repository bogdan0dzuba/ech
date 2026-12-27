import { useEffect, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLead } from "../api/types";
import { Banner } from "../ui/kit";
import { contactKind, salesErrorText, siteName, SOURCES } from "./salesModel";
import type { SaleSource } from "./salesTypes";
import { useLeaveGuard } from "./useLeaveGuard";

export interface LeadDraft { site: string; contact: string; source: SaleSource | ""; asked: boolean; /** Сайт подставлен из «Аудита для продаж»: сам по себе он не набранный текст. */ given?: string }
export const EMPTY_LEAD: LeadDraft = { site: "", contact: "", source: "", asked: false };

/** Заявка от человека, который позвонил, написал или пришел по совету. Сайт сервер проверяет сам.
 * draft живет в списке: открыли другую заявку и вернулись, а набранное на месте. */
export default function AddLead({ draft, setDraft, onAdded, onFind, onClose, onRejected }: {
  draft: LeadDraft; setDraft: Dispatch<SetStateAction<LeadDraft>>;
  onAdded: (lead: AuditLead) => void; onFind: (site: string) => void; onClose: () => void; onRejected: (e: unknown) => boolean;
}) {
  const api = useApi();
  const { site, contact, source, asked, given } = draft;
  const set = (change: Partial<LeadDraft>) => setDraft((old) => ({ ...old, ...change }));
  const typed = !!((site.trim() && site !== given) || contact.trim());
  const guard = useRef<(() => boolean) | null>(null);
  guard.current = () => !typed || window.confirm("Новая заявка не сохранена. Продолжить?");
  useLeaveGuard(guard);
  useEffect(() => {
    if (!typed) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [typed]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy || !source || !asked) return;
    setBusy(true);
    setError(null);
    try {
      onAdded(await api.addLead({ site: site.trim(), contact_kind: contactKind(contact), contact: contact.trim(), source, asked }));
    } catch (err) {
      setBusy(false);
      if (!onRejected(err)) setError(err);
    }
  }
  return (
    <section className="card stack" aria-labelledby="lead-add-h">
      <div className="panel-title"><h2 id="lead-add-h">Новая заявка</h2></div>
      <form className="stack" onSubmit={(e) => void submit(e)}>
        <div className="lead-fields">
          <div className="field">
            <label htmlFor="lead-site">Сайт</label>
            <input id="lead-site" className="input" disabled={busy} autoFocus required maxLength={300} placeholder="company.ru" autoCapitalize="off"
              value={site} onChange={(e) => set({ site: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="lead-contact">Телефон или @имя в Telegram</label>
            <input id="lead-contact" className="input" disabled={busy} required maxLength={64} autoComplete="off" autoCapitalize="off"
              value={contact} onChange={(e) => set({ contact: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="lead-source">Откуда пришла</label>
            <select id="lead-source" className="input" disabled={busy} required value={source} onChange={(e) => set({ source: e.target.value as SaleSource | "" })}>
              <option value="">Выберите</option>
              {Object.entries(SOURCES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </div>
        </div>
        <label className="check-row">
          <input type="checkbox" disabled={busy} required checked={asked} onChange={(e) => set({ asked: e.target.checked })} />
          <span>Человек обратился сам и ждет ответа</span>
        </label>
        {error !== null && (
          <Banner kind="crit">{salesErrorText(error)}{" "}
            {error instanceof ApiRequestError && error.code === "lead_exists" &&
              <button type="button" className="btn sm" onClick={() => onFind(siteName(site))}>Найти</button>}
          </Banner>
        )}
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy}>{busy ? "Добавляем…" : "Добавить заявку"}</button>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>Отмена</button>
          <span className="small faint">Сайт проверим сразу, отчет появится в заявке.</span>
        </div>
      </form>
    </section>
  );
}
