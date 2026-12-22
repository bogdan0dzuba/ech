import type { PlanItem, PlanPriority, PlanRole } from "../api/types";
import type { Tone } from "../ui/kit";
import { ApiRequestError } from "../api/types";
import { errorText } from "../errors";

/** Срочность пункта плана. Тон: красный только у «срочно»; «можно позже» без цвета. */
export const PRIORITY: Record<PlanPriority, { label: string; tone?: Tone }> = {
  high: { label: "Срочно", tone: "crit" },
  medium: { label: "Важно", tone: "warn" },
  low: { label: "Можно позже" },
};

/** Кто может исправить. */
export const ROLE: Record<PlanRole, string> = {
  client: "Вы вручную в админке сайта",
  developer: "Разработчик сайта",
  hosting: "Хостинг",
};

/** Почему обход остановился раньше конца (поле crawl.stop). */
const STOP: Record<string, string> = {
  cap: "достигнут предел числа страниц за один обход",
  budget: "закончилось время, отведенное на обход",
  errors: "сайт несколько раз подряд ответил ошибкой",
  limited: "сайт ограничил частоту запросов",
  delay: "сайт просит редких запросов (Crawl-delay), поэтому проверена только главная",
  robots: "robots.txt недоступен или закрывает страницы от робота",
  error: "обход прервала ошибка",
  internal: "обход прервала внутренняя ошибка",
};

export const stopText = (stop: string | null): string => (stop ? (STOP[stop] ?? "причина неизвестна") : "");

/** Сколько адресов показываем в строке таблицы, остальные считаются числом. */
export const SHOW_WHERE = 5;

export function whereText(item: Pick<PlanItem, "where" | "count">): { shown: string[]; more: number } {
  const shown = item.where.slice(0, SHOW_WHERE);
  return { shown, more: Math.max(0, Math.max(item.count, item.where.length) - shown.length) };
}

/** Текст ошибки запуска или чтения плана. Незнакомый код показывается общим текстом, причину не придумываем. */
export function planErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "no_site") return "Сначала сохраните адрес сайта на странице «Подключения».";
    if (e.code === "rate_limited") {
      const minutes = Math.max(1, Math.ceil((e.data.retry_after ?? 600) / 60));
      return `Проверять сайт можно не чаще раза в 10 минут. Повторите примерно через ${minutes} мин.`;
    }
    if (e.code === "busy") return "Сервер сейчас занят проверками. Повторите через полминуты.";
  }
  return errorText(e);
}
