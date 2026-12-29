// Последний отказ сервера на открытой странице: его код прикладывается к обращению «Написать нам» (Issue #560).
// Помним только код, проект и страницу с шагом: ни текста ответа, ни параметров адреса.
import { activeProject } from "./api/project";

const FRESH_MS = 10 * 60_000;
const last = new Map<string, { code: string; at: number }>();

/** Страница и шаг мастера, без остальных параметров. */
export function placeOf(pathname: string, search: string): string {
  const step = new URLSearchParams(search).get("step");
  return `${pathname}${step && /^[a-z]{1,20}$/.test(step) ? `?step=${step}` : ""}`;
}

const keyOf = (place: string) => `${activeProject() ?? ""} ${place}`;
/** Где человек сейчас. Берем до запроса: пока ждали ответ, он мог уйти на другой шаг или в другой проект. */
export const here = () => keyOf(placeOf(window.location.pathname, window.location.search));

export function noteError(code: unknown, where = here()): void {
  if (typeof code === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(code)) last.set(where, { code, at: Date.now() });
}

/** Отказ внутри успешного ответа: поиск счетчиков и сайтов отдает {status: "error", error}, проверка WordPress поле problem. */
export function refusalIn(raw: unknown): unknown {
  if (typeof raw !== "object" || raw === null) return null;
  const failed = Object.values(raw).find((x) => typeof x === "object" && x !== null && x.status === "error");
  return failed?.error ?? (raw as { problem?: unknown }).problem;
}

/** Код отказа на этой странице и шаге, пока он свежий. На другом шаге и в другом проекте прежняя ошибка ни при чем. */
export function lastErrorAt(place: string): string | null {
  const found = last.get(keyOf(place));
  return found && Date.now() - found.at < FRESH_MS ? found.code : null;
}

/** Вышли или вошел другой человек: чужая ошибка в его обращение не попадает. */
export const forgetErrors = () => last.clear();
