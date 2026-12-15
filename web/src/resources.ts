// Какие ресурсы аналитики показывать клиенту (Issue #494, docs/CONNECT-AUTO.md, раздел 4.2). Чистые функции без экрана.
// Сервер уже отдал по каждому ресурсу признак `fits` (подходит к сайту клиента), а у счетчиков Метрики и ресурсов GA4 еще
// `in_other_project` (уже подключен в другом проекте этого же аккаунта). Здесь только разбор этих признаков: решение
// о привязке принимает сервер, кабинет лишь не предлагает заведомо неподходящее.

import type { OtherProject } from "./api/types";

export interface ResourceFlags {
  /** true: относится к сайту; false: к другому сайту; null: проверить не удалось (GA4). Нет поля: ответ старого сервера. */
  fits?: boolean | null;
  in_other_project?: OtherProject | null;
  /** Это ресурс, уже выбранный клиентом. */
  selected?: boolean;
  /** Старое поле: до появления `fits` сервер отмечал так совпадение с сайтом. */
  suggested?: boolean;
}

/**
 * fit: подходит, выбирается. in_other_project: подходит, но занят другим проектом, не выбирается.
 * unchecked: не удалось проверить, не выбирается. foreign: относится к другому сайту.
 */
export type ResourceKind = "fit" | "in_other_project" | "unchecked" | "foreign";

export function resourceKind(x: ResourceFlags): ResourceKind {
  // Ответ без `fits` (сервер старее кабинета): прежнее правило, решение все равно за сервером при сохранении.
  const fits = x.fits !== undefined ? x.fits : x.suggested === false ? false : true;
  if (fits === false) return "foreign";
  if (x.in_other_project) return "in_other_project";
  if (fits === null) return "unchecked";
  return "fit";
}

/** Подходит и ничем не занят: именно такой ресурс клиент может выбрать (плюс условия экрана: сайт подтвержден и так далее). */
export const isFit = (x: ResourceFlags) => resourceKind(x) === "fit";

export interface ResourceSplit<T> {
  /** Видны сразу: подходящие и занятые другим проектом; выбранное раньше, но непроверяемое. */
  list: T[];
  /** Выбираются из `list`: подходящие, не занятые, прошедшие условие экрана. */
  pickable: T[];
  /** За ссылкой «Показать другие ресурсы»: чужие и непроверяемые, не выбранные раньше. */
  hidden: T[];
  /** Выбранное раньше и теперь не относящееся к сайту: не снимается молча, показывается с предложением заменить. */
  stale: T[];
  /** Единственный подходящий: предвыбирается, клиент нажимает «Все верно». */
  sole: T | null;
}

/**
 * Разбор списка ресурсов. isSaved: ресурс уже сохранен в проекте (помимо флага `selected` сервера).
 * canPick: дополнительное условие экрана (сайт Вебмастера подтвержден).
 */
export function splitResources<T extends ResourceFlags>(items: readonly T[], isSaved: (x: T) => boolean = () => false, canPick: (x: T) => boolean = () => true): ResourceSplit<T> {
  const list: T[] = [];
  const hidden: T[] = [];
  const stale: T[] = [];
  for (const x of items) {
    const kind = resourceKind(x);
    const saved = x.selected === true || isSaved(x);
    if (kind === "foreign") (saved ? stale : hidden).push(x);
    else if (kind === "unchecked" && !saved) hidden.push(x);
    else list.push(x);
  }
  const pickable = list.filter((x) => isFit(x) && canPick(x));
  return { list, pickable, hidden, stale, sole: pickable.length === 1 ? pickable[0] : null };
}

/** Подпись ссылки, раскрывающей скрытое. */
export const showOthersLabel = (n: number) => `Показать другие ресурсы этого аккаунта (${n})`;
export const hideOthersLabel = "Скрыть другие ресурсы";
/** Одна строка над раскрытым списком (docs/CONNECT-AUTO.md, 4.2). */
export const OTHERS_NOTE = "относятся к другому сайту";
export const UNCHECKED_NOTE = "не удалось проверить, относится ли ресурс к вашему сайту";
export const inOtherProjectNote = (p: OtherProject) => `уже подключен в проекте «${p.name}»`;
