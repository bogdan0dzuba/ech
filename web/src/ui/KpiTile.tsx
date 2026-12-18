import type { ReactNode } from "react";
import type { DeltaView } from "../change";
import { Sparkline } from "./Sparkline";

/** Плашка изменения: зеленая лучше, красная хуже, серая неопределенно (Issue 865). Полный текст в подсказке. */
export function DeltaChip({ d }: { d: DeltaView }) {
  return (
    <span className={`delta delta-${d.trend}`} title={d.title} data-trend={d.trend}>
      {d.trend === "good" || d.trend === "bad" ? <span aria-hidden="true">{d.text.startsWith("\u2212") ? "\u2193 " : "\u2191 "}</span> : null}
      <span>{d.text}</span>
      <span className="sr">{` (${d.title})`}</span>
    </span>
  );
}

export interface KpiTileProps {
  label: string;
  value: string;
  delta?: DeltaView | null;
  spark?: (number | null)[];
  lowerIsBetter?: boolean;
  /** Строка под числом: источник и коротко о сравнении. */
  foot?: ReactNode;
  /** Предупреждение (дни без данных, причина «нет данных»): приглушенным янтарным. */
  warn?: ReactNode;
  selected?: boolean;
  /** Нажатие выбирает показатель основного графика. Без него плитка не кнопка. */
  onSelect?: () => void;
  busy?: boolean;
  /** Атрибуты для тестов и сквозных проверок (data-source, data-metric). */
  data?: Record<string, string>;
}

/**
 * Плитка показателя в ряду плиток (Аналитика, Главная): название, число, плашка изменения, мини-график, источник.
 * Плитки идут одним рядом без вложенных карточек (docs/DESIGN-SYSTEM.md).
 */
export function KpiTile(p: KpiTileProps) {
  const dataAttrs = Object.fromEntries(Object.entries(p.data ?? {}).map(([k, v]) => [`data-${k}`, v]));
  const body = (
    <>
      <span className="kpi-label">{p.label}</span>
      <span className="kpi-row">
        <span className="kpi-val">{p.busy ? <span className="skeleton" style={{ display: "inline-block", width: 64, height: 22 }} /> : p.value}</span>
        {!p.busy && p.delta ? <DeltaChip d={p.delta} /> : null}
      </span>
      {p.spark ? <Sparkline values={p.spark} lowerIsBetter={p.lowerIsBetter} active={p.selected} /> : null}
      {p.foot ? <span className="kpi-foot">{p.foot}</span> : null}
      {p.warn ? <span className="kpi-warn">{p.warn}</span> : null}
    </>
  );
  if (p.onSelect) {
    return (
      <button type="button" className="kpi" aria-pressed={Boolean(p.selected)} aria-busy={p.busy || undefined} onClick={p.onSelect} {...dataAttrs}>
        {body}
      </button>
    );
  }
  return (
    <div className="kpi" aria-busy={p.busy || undefined} {...dataAttrs}>
      {body}
    </div>
  );
}

/** Ряд плиток: сетка на всю ширину, на телефоне два столбца. */
export function KpiRow({ children, label }: { children: ReactNode; label: string }) {
  return (
    <div className="kpi-grid" role="group" aria-label={label}>
      {children}
    </div>
  );
}
