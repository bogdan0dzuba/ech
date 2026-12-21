import { useState } from "react";
import type { AnalyticsPeriod, DateRange, MetricPeriod } from "../../api/types";
import { Segmented } from "../../ui/Segmented";

export type HomePeriod = MetricPeriod | "7" | "custom";
export interface HomeRange { choice: HomePeriod; period: AnalyticsPeriod; range: DateRange | null }

const todayMoscow = () => new Date(Date.now() + 3 * 3600_000).toISOString().slice(0, 10);
const shifted = (day: string, n: number) => new Date(Date.parse(`${day}T00:00:00Z`) + n * 86400_000).toISOString().slice(0, 10);
const dayText = (day: string) => `${day.slice(8, 10)}.${day.slice(5, 7)}`;
/**
 * Последний день «7 дней»: числа для анализа собраны по «сегодня минус 3» (metric_days.DAY_SOURCES), а итог есть только
 * за полный период. Суточный сбор идет в 06:30 МСК (echo-token-health.timer), до 07:00 МСК берем на день раньше.
 */
export const weekEnd = (now = Date.now()) => shifted(new Date(now + (3 - 7) * 3600_000).toISOString().slice(0, 10), -3);
const SHOWN: Record<HomePeriod, string> = { "7": "7 дней", "28": "28 дней", "90": "90 дней", start: "С начала работы", custom: "Свои даты" };

export function homeRangeError(from: string, to: string, today = todayMoscow()): string | null {
  const valid = (s: string) => /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(`${s}T00:00:00Z`)) && shifted(s, 0) === s;
  if (!valid(from) || !valid(to)) return "Укажите обе даты.";
  if (from > to) return "Первая дата позже второй.";
  if (to > today) return "Выберите даты не позже сегодняшнего дня.";
  if ((Date.parse(to) - Date.parse(from)) / 86400_000 + 1 > 366) return "Диапазон длиннее 366 дней.";
  return null;
}

export function V10Period({ value, onChange }: { value: HomeRange; onChange: (v: HomeRange) => void }) {
  const [editing, setEditing] = useState(false);
  const [from, setFrom] = useState(value.choice === "custom" ? value.range?.from ?? "" : "");
  const [to, setTo] = useState(value.choice === "custom" ? value.range?.to ?? "" : "");
  const [tried, setTried] = useState(false);
  const err = homeRangeError(from, to);
  const select = (choice: HomePeriod) => {
    setTried(false);
    if (choice === "custom") { setEditing(true); return; }
    setEditing(false);
    if (choice === "7") {
      const end = weekEnd();
      onChange({ choice, period: "custom", range: { from: shifted(end, -6), to: end } });
    } else onChange({ choice, period: choice, range: null });
  };
  return <div className="v10-period">
    <Segmented<HomePeriod> label="Период" value={editing ? "custom" : value.choice}
      options={[{ id: "7", label: "7 дней" }, { id: "28", label: "28 дней" }, { id: "90", label: "90 дней" },
        { id: "start", label: "С начала работы" }, { id: "custom", label: "Свои даты" }]}
      onChange={select} size="sm" />
    {!editing && value.choice === "7" && value.range && <p className="small muted" data-role="week-note">
      7 дней с готовыми числами, по {dayText(value.range.to)}: свежие дни сервисы еще уточняют.
    </p>}
    {editing && value.choice !== "custom" && <p className="small muted" data-role="range-pending">Пока даты не выбраны, показан период «{SHOWN[value.choice]}».</p>}
    {editing && <form className="v10-range-form" aria-label="Свои даты" noValidate onSubmit={(e) => {
      e.preventDefault(); setTried(true);
      if (!err) { onChange({ choice: "custom", period: "custom", range: { from, to } }); setEditing(false); }
    }}>
      <label>С <input type="date" value={from} max={to || todayMoscow()} aria-invalid={tried && Boolean(err) || undefined} aria-describedby={tried && err ? "v10-range-err" : undefined} onChange={(e) => setFrom(e.target.value)} /></label>
      <label>По <input type="date" value={to} min={from || undefined} max={todayMoscow()} aria-invalid={tried && Boolean(err) || undefined} aria-describedby={tried && err ? "v10-range-err" : undefined} onChange={(e) => setTo(e.target.value)} /></label>
      <button className="btn sm" type="submit">Показать</button>
      <button className="btn sm" type="button" onClick={() => setEditing(false)}>Отмена</button>
      {tried && err && <p id="v10-range-err" role="alert" className="small">{err}</p>}
    </form>}
  </div>;
}
