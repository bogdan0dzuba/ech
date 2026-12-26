import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import "../styles/finance.css";

export interface LinkItem { to: string; label: string; note: string; badge?: ReactNode }

/** Карточка со ссылками на редкие экраны: название и что там внутри. */
export function LinkCard({ title, items }: { title: string; items: LinkItem[] }) {
  if (items.length === 0) return null;
  return (
    <section className="card">
      <div className="panel-title"><h2>{title}</h2></div>
      <ul className="list fin-more-list">
        {items.map((it) => (
          <li key={it.to} className="fin-more">
            <span className="fin-more-text"><Link to={it.to}>{it.label}</Link><span className="small muted">{it.note}</span></span>
            {it.badge}
          </li>
        ))}
      </ul>
    </section>
  );
}
