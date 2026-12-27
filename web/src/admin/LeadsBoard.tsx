import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import type { AuditLead, AuditLeadCounts, LeadStatus } from "../api/types";
import { nextStatus } from "./leadsModel";
import "./LeadsBoard.css";

export const STAGES: { id: LeadStatus; label: string }[] = [
  { id: "new", label: "Новые" },
  { id: "in_work", label: "В работе" },
  { id: "done", label: "Обработанные" },
];

interface Props<Row> {
  rows: Row[];
  counts: AuditLeadCounts;
  busy: boolean;
  hint: string;
  onAdvance: (lead: AuditLead) => void;
  /** Содержимое карточки; grip: точки, за которые ее переносят, или null. */
  card: (row: Row, grip: ReactNode) => ReactNode;
}

interface Drag {
  pointer: number;
  id: string;
  x: number;
  y: number;
  target: LeadStatus;
  over: boolean;
  /** Куда едет страница, пока палец у края: -1 вверх, 1 вниз, 0 стоит. */
  edge: -1 | 0 | 1;
  /** Куда несут карточку, и самая дальняя точка в эту сторону: от нее считается разворот. */
  way: number;
  far: number;
}
/** Дрожание пальца это не разворот. */
const TURN_PX = 12;
/** Точек за шаг: около 500 в секунду. */
const STEP_PX = 8;
const STEP_MS = 16;

export default function LeadsBoard<Row extends { lead: AuditLead; expired: boolean }>({ rows, counts, busy, hint, onAdvance, card }: Props<Row>) {
  const board = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const unknown = rows.filter(({ lead }) => !lead.status).length;

  // карточку под пальцем убрали или она сменила этап: события к нам больше не придут, перенос заканчиваем сами
  const held = !drag || (!busy && rows.some(({ lead, expired }) => lead.id === drag.id && !expired && nextStatus(lead.status)?.to === drag.target));
  useEffect(() => { if (!held) setDrag(null); }, [held]);

  function start(e: PointerEvent<HTMLSpanElement>, lead: AuditLead) {
    const step = nextStatus(lead.status);
    if (!step || busy || drag || e.button !== 0 || !e.isPrimary) return;
    board.current?.focus({ preventScroll: true });
    e.currentTarget.setPointerCapture(e.pointerId);
    setDrag({ pointer: e.pointerId, id: lead.id, target: step.to, x: e.clientX, y: e.clientY, over: false, edge: 0, way: 0, far: e.clientY });
  }

  function overTarget(x: number, y: number, target: LeadStatus) {
    const column = document.elementFromPoint(x, y)?.closest("[data-lead-column]");
    return !!column && !!board.current?.contains(column) && column.getAttribute("data-lead-column") === target;
  }

  function move(e: PointerEvent<HTMLSpanElement>) {
    if (!drag || drag.pointer !== e.pointerId) return;
    const el = board.current;
    if (el && e.clientX > el.getBoundingClientRect().right - 36) el.scrollLeft += 20;
    // на телефоне следующий этап ниже и бывает за краем экрана: страница едет туда, куда несут карточку, и не едет навстречу
    const y = e.clientY, way = Math.abs(y - drag.far) >= TURN_PX ? Math.sign(y - drag.far) : drag.way;
    const far = way !== drag.way ? y : way > 0 ? Math.max(drag.far, y) : way < 0 ? Math.min(drag.far, y) : drag.far;
    const at = window.innerWidth > 640 ? 0 : y > window.innerHeight - 110 ? 1 : y < 150 ? -1 : 0;
    setDrag({ ...drag, x: e.clientX, y, way, far, edge: way === at ? at : 0, over: overTarget(e.clientX, y, drag.target) });
  }

  // палец замер у края: событий больше нет, а страница едет дальше
  const edge = drag?.edge ?? 0;
  useEffect(() => {
    if (!edge) return;
    const timer = window.setInterval(() => {
      window.scrollBy(0, edge * STEP_PX);
      setDrag((d) => d && { ...d, over: overTarget(d.x, d.y, d.target) });
    }, STEP_MS);
    return () => window.clearInterval(timer);
  }, [edge]);

  function drop(e: PointerEvent<HTMLSpanElement>, lead: AuditLead) {
    if (!drag || drag.pointer !== e.pointerId || drag.id !== lead.id) return;
    setDrag(null);
    if (!busy && nextStatus(lead.status)?.to === drag.target && overTarget(e.clientX, e.clientY, drag.target)) onAdvance(lead);
  }

  return (
    <>
      <p className="small faint" style={{ margin: 0 }}>
        {hint}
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
              {group.map((row) => {
                const { lead, expired } = row;
                return (
                <article key={lead.id} aria-label={lead.domain} id={`lead-card-${lead.id}`} tabIndex={-1}>
                  {card(row, !expired && !busy && nextStatus(lead.status) ? (
                    <span className="lead-grip" title="Перетащить в следующую колонку" aria-hidden="true"
                      onPointerDown={(e) => start(e, lead)} onPointerMove={move}
                      onPointerUp={(e) => drop(e, lead)} onPointerCancel={() => setDrag(null)}
                      onLostPointerCapture={() => setDrag(null)}>
                      <svg viewBox="0 0 16 24" width="16" height="24" fill="currentColor">
                        {[5, 12, 19].map((y) => <g key={y}><circle cx="5" cy={y} r="1.8" /><circle cx="11" cy={y} r="1.8" /></g>)}
                      </svg>
                    </span>
                  ) : null)}
                  {drag?.id === lead.id && (
                    <span className="lead-drag" aria-hidden="true" style={{ left: drag.x, top: drag.y }}>{lead.domain}</span>
                  )}
                </article>
                );
              })}
            </section>
          );
        })}
      </div>
    </>
  );
}
