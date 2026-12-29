/**
 * Метрика не называет страницы, на которые зашло мало людей, но считает эти визиты в итоге сайта. Если такие визиты есть,
 * число статей это нижняя граница, а отсутствие числа не ноль.
 */
export const UNNAMED_WHY = "Метрика не называет страницы, на которые зашло мало людей";

type Unnamed = Record<string, number> | null | undefined;

export const hasUnnamed = (unnamed: Unnamed, key: string): boolean => (unnamed?.[key] ?? 0) > 0;

/** «не меньше 12», когда часть визитов без названной страницы; иначе само число. */
export const atLeast = (text: string, unnamed: Unnamed, key: string): string => (hasUnnamed(unnamed, key) ? `не меньше ${text}` : text);
