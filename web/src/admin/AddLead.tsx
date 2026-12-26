import { useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLead } from "../api/types";
import { Banner } from "../ui/kit";
import { contactKind, salesErrorText, SOURCES } from "./salesModel";
import type { SaleSource } from "./salesTypes";

/** Заявка от человека, который позвонил, написал или пришел по совету. Сайт сервер проверяет сам. */
export default function AddLead({ onAdded, onFind, onClose, onRejected }: {
  onAdded: (lead: AuditLead) => void; onFind: (site: string) => void; onClose: () => void; onRejected: (e: unknown) => boolean;
}) {
  const api = useApi();
  const [site, setSite] = useState("");
  const [contact, setContact] = useState("");
  const [source, setSource] = useState<SaleSource | "">("");
  const [asked, setAsked] = useState(false);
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
            <input id="lead-site" className="input" autoFocus required maxLength={300} placeholder="company.ru" autoCapitalize="off"
              value={site} onChange={(e) => setSite(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="lead-contact">Телефон или @имя в Telegram</label>
            <input id="lead-contact" className="input" required maxLength={64} autoComplete="off" autoCapitalize="off"
              value={contact} onChange={(e) => setContact(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="lead-source">Откуда пришла</label>
            <select id="lead-source" className="input" required value={source} onChange={(e) => setSource(e.target.value as SaleSource | "")}>
              <option value="">Выберите</option>
              {Object.entries(SOURCES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </div>
        </div>
        <label className="check-row">
          <input type="checkbox" required checked={asked} onChange={(e) => setAsked(e.target.checked)} />
          <span>Человек обратился сам и ждет ответа</span>
        </label>
        {error !== null && (
          <Banner kind="crit">{salesErrorText(error)}{" "}
            {error instanceof ApiRequestError && error.code === "lead_exists" &&
              <button type="button" className="btn sm" onClick={() => onFind(site.trim())}>Найти</button>}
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
