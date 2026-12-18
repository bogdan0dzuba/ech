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
