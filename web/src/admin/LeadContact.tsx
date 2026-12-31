import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLead } from "../api/types";
import { CopyButton } from "../screens/ProviderGuide";
import { KIND_LABEL, MAIL_NEWS_LABEL, MAIL_REPORT_LABEL } from "./leadsModel";
import { isExpired, salesErrorText } from "./salesModel";

/** Контакт заявки: закрыт, пока не попросили. Каждый показ сервер пишет в журнал. Открытый контакт прячем при уходе с
 * вкладки браузера, вместе с еще не пришедшим ответом. full: рядом действия с контактом. */
export default function LeadContact({ lead, full = false, onRejected }: {
  lead: AuditLead; full?: boolean; onRejected: (e: unknown) => boolean;
}) {
  const api = useApi();
  const [shown, setShown] = useState<{ value: string; email: string | null } | null>(null);
  const value = shown?.value ?? null;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const turn = useRef(0);
  const hide = () => {
    turn.current++;
    setShown(null);
    setBusy(false);
  };
  useEffect(() => {
    const away = () => { if (document.hidden) hide(); };
    document.addEventListener("visibilitychange", away);
    return () => {
      turn.current++;
      document.removeEventListener("visibilitychange", away);
    };
  }, []);

  async function reveal() {
    const mine = ++turn.current;
    setBusy(true);
    setError(null);
    try {
      if (!lead.lead_at) throw new ApiRequestError("lead_changed", 409);
      const contact = await api.revealAuditLead(lead.id, lead.lead_at);
      if (turn.current !== mine) return;
      setShown(contact);
    } catch (e) {
      if (turn.current !== mine) return;
      if (!onRejected(e)) setError(e);
    }
    setBusy(false);
  }

  const kind = lead.contact_kind ? KIND_LABEL[lead.contact_kind] : "Контакт";
  return (
    <div className="lead-contact">
      <span className="small">
        <span className="faint">{kind} · </span>
        {value !== null ? <b className="mono" data-testid="contact-value">{value}</b>
          : lead.contact_readable === false ? "не расшифровался" : <span className="mono">{lead.contact_masked ?? "нет данных"}</span>}
      </span>
      {value === null ? (
        lead.contact_readable !== false && !isExpired(lead) && (
          <button type="button" className="lead-link" disabled={busy} onClick={() => void reveal()}>Показать контакт</button>
        )
      ) : <>
        {full && <CopyButton value={value} what="контакт" />}
        {full && (lead.contact_kind === "telegram"
          ? <a className="btn sm" href={`https://t.me/${encodeURIComponent(value.replace(/^@/, ""))}`} target="_blank" rel="noopener noreferrer">Написать в Telegram</a>
          : <a className="btn sm" href={`tel:${value}`}>Позвонить</a>)}
        <button type="button" className="lead-link" autoFocus onClick={hide}>Скрыть</button>
      </>}
      {lead.mail && <span className="small" data-testid="lead-mail">
        <span className="faint">Почта · </span>
        {shown?.email ? <b className="mono">{shown.email}</b> : <span className="mono">{lead.mail.masked ?? "не расшифровалась"}</span>}
        <span className="faint"> · {MAIL_REPORT_LABEL[lead.mail.report]} · {MAIL_NEWS_LABEL[lead.mail.news]}</span>
      </span>}
      {full && shown?.email && <CopyButton value={shown.email} what="почту" />}
      {error !== null && <span className="small lead-late" role="alert">{salesErrorText(error)}</span>}
    </div>
  );
}
