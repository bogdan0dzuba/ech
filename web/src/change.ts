/**
 * Порог базы для процента изменения (решение 163, п. 3): тот же, что у недельного отчета, общий для Главной и «Аналитики».
 * Ниже порога процент вводит в заблуждение (1 -> 4 перехода это «+300%»), поэтому показываем «было N, стало M» без процента.
 * Пороги внутренняя мера, меняются вместе с правилами отчета.
 */
export const MIN_BASE: Readonly<Record<string, number>> = {
  clicks: 20,
  impressions: 100,
  visits: 20,
  visits_no_robots: 20,
  sessions: 20,
  leads: 5,
};

/** Изменение средней позиции сравниваем только при стольких показах в обоих периодах (решение 163, п. 3). */
export const MIN_POSITION_IMPRESSIONS = 50;

const known = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);

/**
 * Можно ли показать процент изменения: у показателя есть порог и прошлое значение известно и не меньше порога.
 * Прошлое значение неизвестно = процента нет (не утверждаем рост без базы).
 */
export function pctAllowed(key: string, prev: number | null | undefined): boolean {
  const min = MIN_BASE[key];
  return min !== undefined && known(prev) && prev >= min;
}

/** Есть порог у показателя и база ниже него: вместо процента «было, стало». */
export function smallBase(key: string, prev: number | null | undefined): boolean {
  return MIN_BASE[key] !== undefined && known(prev) && prev < MIN_BASE[key];
}

/** «было N <где>, стало M; для процента мало данных»; одно из чисел неизвестно: только оговорка. */
export function smallBaseText(prev: number | null | undefined, cur: number | null | undefined, fmt: (n: number) => string, where = ""): string {
  if (!known(prev) || !known(cur)) return "для процента мало данных";
  return `было ${fmt(prev)}${where ? " " + where : ""}, стало ${fmt(cur)}; для процента мало данных`;
}

/** Позицию сравниваем, только если показов не меньше порога в обоих периодах. */
export function positionComparable(curImpr: number | null | undefined, prevImpr: number | null | undefined): boolean {
  return known(curImpr) && known(prevImpr) && curImpr >= MIN_POSITION_IMPRESSIONS && prevImpr >= MIN_POSITION_IMPRESSIONS;
}

// ---------- цвет изменения (Issue 865) ----------

/**
 * Заметная доля изменения, %: меньше нее изменение показывается нейтрально. Та же граница, что у блока «Что изменилось»
 * (NOTABLE_PCT блока из PR 871: docs/WHAT-CHANGED.md, app/echo_api/insights.py после его слияния), чтобы цвет плитки
 * счетного показателя не спорил с выводом блока.
 */
export const NOTABLE_PCT = 10;
/** Изменение средней позиции, которое называем: не меньше 1,0 после округления разницы до 0,1 (решение 163, п. 3; блок PR 871). */
export const MIN_POSITION_DELTA = 1;

/**
 * В пределах естественных колебаний (правило шума блока «Что изменилось», PR 871): у счетного числа стандартное
 * отклонение разницы двух сумм около √(было + стало), поэтому разница не больше 2 × √(было + стало) это колебание.
 */
export function withinNoise(prev: number, cur: number): boolean {
  return Math.abs(cur - prev) <= 2 * Math.sqrt(Math.max(0, cur) + Math.max(0, prev));
}

/** good: лучше (зеленый), bad: хуже (красный), neutral: колебание, мало данных или нечем сравнить (серый). */
export type Trend = "good" | "bad" | "neutral";

export interface DeltaInput {
  key: string;
  /** int: счетное (переходы, визиты); dec: позиция и другие дроби; pct: доля в процентах (CTR). */
  kind: "int" | "dec" | "pct";
  prev: number | null | undefined;
  cur: number | null | undefined;
  /** Лучше, когда число меньше (средняя позиция). */
  lowerIsBetter?: boolean;
  /** Для позиции: показы в обоих периодах (позицию сравниваем только при MIN_POSITION_IMPRESSIONS). */
  impressions?: { prev: number | null | undefined; cur: number | null | undefined };
}

/** text: коротко для плашки; title: полностью для подсказки и чтения с экрана. */
export interface DeltaView {
  text: string;
  title: string;
  trend: Trend;
}

const ru = (n: number, digits = 0) => n.toLocaleString("ru-RU", { maximumFractionDigits: digits, minimumFractionDigits: 0 });
const sgn = (n: number, digits = 0) => `${n > 0 ? "+" : n < 0 ? "\u2212" : ""}${ru(Math.abs(n), digits)}`;

/**
 * Плашка изменения к прошлому периоду. Нет данных не ноль; процент только при базе (MIN_BASE); цвет только у заметного
 * изменения вне колебаний и с учетом направления (у позиции лучше меньше). Неопределенное всегда серое.
 */
export function deltaView(d: DeltaInput): DeltaView {
  const { cur, prev } = d;
  if (!known(cur)) return { text: "нет данных", title: "Нет данных за период: это не ноль.", trend: "neutral" };
  if (!known(prev)) return { text: "нет сравнения", title: "Прошлого периода для сравнения нет.", trend: "neutral" };
  // у позиции меньше значит лучше и сравнение только при показах, даже если вызывающий этого не передал
  const isPosition = d.key === "avg_position";
  const lower = d.lowerIsBetter ?? isPosition;
  const better = (up: boolean): Trend => (up !== lower ? "good" : "bad");
  if (d.kind === "dec") {
    if (isPosition && !d.impressions) {
      return { text: "мало показов", title: `Позицию сравниваем при ${MIN_POSITION_IMPRESSIONS} показах и больше в обоих периодах.`, trend: "neutral" };
    }
    if (d.impressions && !positionComparable(d.impressions.cur, d.impressions.prev)) {
      return { text: "мало показов", title: `Позицию сравниваем при ${MIN_POSITION_IMPRESSIONS} показах и больше в обоих периодах.`, trend: "neutral" };
    }
    // порог по разнице, округленной до 0,1, как round(a - b, 1) у блока выводов (PR 871): toFixed берет точное значение
    // числа, как round в Python, поэтому 9,1 - 8,1 = 0,99999... дает 1,0, а 0,95 (0,9499...) дает 0,9 в обоих местах
    const diff = Number((cur - prev).toFixed(1));
    const title = `было ${ru(prev, 1)}, стало ${ru(cur, 1)}`;
    if (diff === 0) return { text: "без изменений", title, trend: "neutral" };
    const trend = Math.abs(diff) >= MIN_POSITION_DELTA ? better(diff > 0) : "neutral";
    return { text: sgn(diff, 1), title: `${title}${lower ? "; чем меньше, тем выше в выдаче" : ""}`, trend };
  }
  if (d.kind === "pct") {
    const pp = Math.round((cur - prev) * 100) / 100;
    return { text: pp === 0 ? "без изменений" : `${sgn(pp, 2)} п. п.`, title: `было ${ru(prev, 2)}%, стало ${ru(cur, 2)}%`, trend: "neutral" };
  }
  const delta = cur - prev;
  const base = `было ${ru(prev)}, стало ${ru(cur)}`;
  if (smallBase(d.key, prev)) return { text: `было ${ru(prev)}`, title: `${base}; для процента мало данных`, trend: "neutral" };
  if (prev === 0 || !pctAllowed(d.key, prev)) {
    return { text: delta === 0 ? "без изменений" : sgn(delta), title: `${base}; процент не считаем`, trend: "neutral" };
  }
  const pct = (delta / prev) * 100;
  if (Math.round(pct * 10) === 0) return { text: "без изменений", title: base, trend: "neutral" };
  const calm = Math.abs(pct) < NOTABLE_PCT || withinNoise(prev, cur);
  return {
    text: `${sgn(Math.round(pct * 10) / 10, 1)}%`,
    title: `${base} (${sgn(delta)})${calm ? "; в пределах обычных колебаний" : ""}`,
    trend: calm ? "neutral" : better(delta > 0),
  };
}
