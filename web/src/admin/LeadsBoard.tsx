import { useRef, useState, type PointerEvent, type ReactNode } from "react";
import type { AuditLead, AuditLeadCounts, LeadStatus } from "../api/types";
import { fmtDateTime } from "./aiKeys";
import { nextStatus } from "./leads";
import "./LeadsBoard.css";

export const STAGES: { id: LeadStatus; label: string }[] = [
  { id: "new", label: "Новые" },
  { id: "in_work", label: "В работе" },
  { id: "done", label: "Обработанные" },
];

export interface LeadRow {
  lead: AuditLead;
  details: ReactNode;
  contact: ReactNode;
  expiry: ReactNode;
  actions: ReactNode;
  expired: boolean;
}

interface Props {
  rows: LeadRow[];
  counts: AuditLeadCounts;
  busy: boolean;
  onAdvance: (lead: AuditLead) => void;
}

interface Drag {
  pointer: number;
  id: string;
  x: number;
  y: number;
  target: LeadStatus;
  over: boolean;
}

export default function LeadsBoard({ rows, counts, busy, onAdvance }: Props) {
  const board = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const unknown = rows.filter(({ lead }) => !lead.status).length;

  function start(e: PointerEvent<HTMLSpanElement>, lead: AuditLead) {
    const step = nextStatus(lead.status);
    if (!step || busy || drag || e.button !== 0 || !e.isPrimary) return;
    board.current?.focus({ preventScroll: true });
    e.currentTarget.setPointerCapture(e.pointerId);
    setDrag({ pointer: e.pointerId, id: lead.id, target: step.to, x: e.clientX, y: e.clientY, over: false });
  }

  function overTarget(e: PointerEvent<HTMLSpanElement>, target: LeadStatus) {
    const column = document.elementFromPoint(e.clientX, e.clientY)?.closest("[data-lead-column]");
    return !!column && !!board.current?.contains(column) && column.getAttribute("data-lead-column") === target;
  }

  function move(e: PointerEvent<HTMLSpanElement>) {
    if (!drag || drag.pointer !== e.pointerId) return;
    const el = board.current;
    if (el && e.clientX > el.getBoundingClientRect().right - 36) el.scrollLeft += 20;
    setDrag({ ...drag, x: e.clientX, y: e.clientY, over: overTarget(e, drag.target) });
  }

  function drop(e: PointerEvent<HTMLSpanElement>, lead: AuditLead) {
    if (!drag || drag.pointer !== e.pointerId || drag.id !== lead.id) return;
    setDrag(null);
    if (!busy && nextStatus(lead.status)?.to === drag.target && overTarget(e, drag.target)) onAdvance(lead);
  }

  return (
    <>
      <p className="small faint" style={{ margin: 0 }}>
        Перетащите карточку за точки в соседнюю колонку справа или смените статус кнопкой. Вернуть прежний статус нельзя.
      </p>
      {unknown > 0 && <p className="small">Без статуса в списке остались заявки ({unknown}).</p>}
      <div className="leads-board" ref={board} role="region" aria-label="Доска заявок" tabIndex={0}
        onKeyDown={(e) => { if (e.key === "Escape") setDrag(null); }}>
        {STAGES.map(({ id, label }) => {
          const group = rows.filter(({ lead }) => lead.status === id);
          return (
            <section key={id} aria-label={label} data-lead-column={id}
              className={drag?.target === id ? (drag.over ? "target over" : "target") : ""}>
              <div className="panel-title">
                <h3>{label}</h3>
                <span className="small faint">{group.length < counts[id] ? `${group.length} из ${counts[id]}` : counts[id]}</span>
              </div>
              {group.length === 0 && <p className="small faint">{counts[id] ? "Загрузите более старые заявки" : "Нет заявок"}</p>}
              {group.map(({ lead, details, contact, expiry, actions, expired }) => (
                <article key={lead.id} aria-label={lead.domain} id={`lead-card-${lead.id}`} tabIndex={-1}>
                  <div className="lead-heading">
                    <div><strong>{lead.domain}</strong><div className="small faint">{fmtDateTime(lead.lead_at)}</div></div>
                    {!expired && !busy && nextStatus(lead.status) && (
                      <span className="lead-grip" title="Перетащить в следующую колонку" aria-hidden="true"
                        onPointerDown={(e) => start(e, lead)} onPointerMove={move}
                        onPointerUp={(e) => drop(e, lead)} onPointerCancel={() => setDrag(null)}
                        onLostPointerCapture={() => setDrag(null)}>
                        <svg viewBox="0 0 16 24" width="16" height="24" fill="currentColor">
                          {[5, 12, 19].map((y) => <g key={y}><circle cx="5" cy={y} r="1.8" /><circle cx="11" cy={y} r="1.8" /></g>)}
                        </svg>
                      </span>
                    )}
                  </div>
                  {(lead.checked_at || lead.claimed) && <div>{details}</div>}
                  <div className="small">{contact}</div>
                  <div className="small faint">Хранится до {expiry}</div>
                  {actions}
                  {drag?.id === lead.id && (
                    <span className="lead-drag" aria-hidden="true" style={{ left: drag.x, top: drag.y }}>{lead.domain}</span>
                  )}
                </article>
              ))}
            </section>
          );
        })}
      </div>
    </>
  );
}
