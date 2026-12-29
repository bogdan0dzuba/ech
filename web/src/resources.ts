// Какие ресурсы аналитики показывать клиенту (Issue #494, docs/CONNECT-AUTO.md, раздел 4.2). Чистые функции без экрана.
// Сервер уже отдал по каждому ресурсу признак `fits` (подходит к сайту клиента), а у счетчиков Метрики и ресурсов GA4 еще
// `in_other_project` (уже подключен в другом проекте этого же аккаунта). Здесь только разбор этих признаков: решение
// о привязке принимает сервер, кабинет лишь не предлагает заведомо неподходящее.

import type { OtherProject } from "./api/types";

export interface ResourceFlags {
  /** true: относится к сайту; false: к другому сайту; null: проверить не удалось (GA4). Нет поля: ответ старого сервера. */
  fits?: boolean | null;
  /** Счетчик другого адреса, но визиты здешние: спрашиваем человека, сами не выбираем. null: о визитах узнать не удалось. */
  by_data?: boolean | null;
  in_other_project?: OtherProject | null;
  /** Это ресурс, уже выбранный клиентом. */
  selected?: boolean;
  /** Старое поле: до появления `fits` сервер отмечал так совпадение с сайтом. */
  suggested?: boolean;
}

/**
 * fit: подходит, выбирается. in_other_project: подходит, но занят другим проектом, не выбирается.
 * by_data: адрес другой, а визиты с сайта клиента: выбирается, но только самим человеком.
 * unchecked: не удалось проверить, не выбирается. foreign: относится к другому сайту.
 */
export type ResourceKind = "fit" | "in_other_project" | "by_data" | "unchecked" | "foreign";

export function resourceKind(x: ResourceFlags): ResourceKind {
  // Ответ без `fits` (сервер старее кабинета): прежнее правило, решение все равно за сервером при сохранении.
  const fits = x.fits !== undefined ? x.fits : x.suggested === false ? false : true;
  if (fits === false && !x.by_data) return x.by_data === null ? "unchecked" : "foreign";
  if (x.in_other_project) return "in_other_project";
  if (fits === false) return "by_data";
  if (fits === null) return "unchecked";
  return "fit";
}

/** Подходит и ничем не занят: именно такой ресурс клиент может выбрать (плюс условия экрана: сайт подтвержден и так далее). */
export const isFit = (x: ResourceFlags) => resourceKind(x) === "fit";

export interface ResourceSplit<T> {
  /** Видны сразу: подходящие и занятые другим проектом; выбранное раньше, но непроверяемое. */
  list: T[];
  /** Выбираются из `list` и `asked`: подходящие, не занятые, прошедшие условие экрана (и выбранные раньше непроверенные при checkUncheckedOnSave). */
  pickable: T[];
  /** За ссылкой «Показать другие ресурсы»: чужие и непроверяемые, не выбранные раньше. */
  hidden: T[];
  /** Выбранное раньше и теперь не относящееся к сайту: не снимается молча, показывается с предложением заменить. */
  stale: T[];
  /** Счетчики другого адреса с визитами этого сайта, не выбранные раньше: видны отдельным вопросом, выбираются без предвыбора. */
  asked: T[];
  /** Единственный подходящий: предвыбирается, клиент нажимает «Все верно». */
  sole: T | null;
  /**
   * Не прочитаны потоки (GA4: сервер проверяет не больше 20 ресурсов за поиск), только при opts.checkUncheckedOnSave: видны в списке
   * отдельной группой и выбираются без предвыбора; принадлежность сайту сервер проверит при сохранении (точечно, Issue #704).
   */
  tryable: T[];
}

export interface SplitOptions {
  /** Непроверенные не выбранные раньше ресурсы не прячутся, а идут в `tryable`: выбор проверит сервер при сохранении; выбранный раньше остается выбираемым. */
  checkUncheckedOnSave?: boolean;
}

/**
 * Разбор списка ресурсов. isSaved: ресурс уже сохранен в проекте (помимо флага `selected` сервера).
 * canPick: дополнительное условие экрана (сайт Вебмастера подтвержден).
 */
export function splitResources<T extends ResourceFlags>(items: readonly T[], isSaved: (x: T) => boolean = () => false, canPick: (x: T) => boolean = () => true, opts: SplitOptions = {}): ResourceSplit<T> {
  const list: T[] = [];
  const tryable: T[] = [];
  const hidden: T[] = [];
  const stale: T[] = [];
  const asked: T[] = [];
  for (const x of items) {
    const kind = resourceKind(x);
    // Флаг selected из ответа поиска может устареть (клиент снял выбор, а ответ в памяти страницы прежний): при checkUncheckedOnSave
    // непроверенному ресурсу верим только сохраненному в проекте (isSaved), иначе он оказался бы в списке невыбираемым.
    const saved = isSaved(x) || (x.selected === true && !(opts.checkUncheckedOnSave === true && kind === "unchecked"));
    if (kind === "foreign") (saved ? stale : hidden).push(x);
    else if (kind === "by_data" && !saved) asked.push(x);
    else if (kind === "unchecked" && !saved) (opts.checkUncheckedOnSave ? tryable : hidden).push(x);
    else list.push(x);
  }
  // Выбранный раньше непроверенный ресурс при checkUncheckedOnSave уже прошел проверку сервера при сохранении: он остается выбранным и выбираемым.
  const trusted = (x: T) => opts.checkUncheckedOnSave === true && resourceKind(x) === "unchecked" && isSaved(x);
  const sure = list.filter((x) => (isFit(x) || resourceKind(x) === "by_data" || trusted(x)) && canPick(x));
  return { list, pickable: [...sure, ...asked.filter(canPick)], hidden, stale, tryable, asked, sole: sure.length === 1 ? sure[0] : null };
}

/** Подпись ссылки, раскрывающей скрытое. */
export const showOthersLabel = (n: number) => `Показать другие ресурсы этого аккаунта (${n})`;
export const hideOthersLabel = "Скрыть другие ресурсы";
/** Одна строка над раскрытым списком (docs/CONNECT-AUTO.md, 4.2). */
export const OTHERS_NOTE = "относятся к другому сайту";
/** Группа счетчиков с другим адресом, но с визитами этого сайта. */
export const ASKED_TITLE = "Похоже, это счетчик вашего сайта";
export const ASKED_NOTE = "Адрес в его настройках другой, но за последние 28 дней не меньше половины посещений началось на вашем сайте. Если счетчик ваш, выберите его.";
/** Заголовок группы ресурсов, у которых адрес сайта не читали (GA4, ресурсов больше предела проверки). */
export const TRYABLE_TITLE = "Ресурсы, у которых адрес сайта мы не проверили";
export const TRYABLE_NOTE =
  "Адрес сайта мы прочитали не у всех ресурсов GA4: за один поиск их проверяется ограниченное число, или Google ответил медленно. Найдите нужный в списке или введите его номер ниже: мы проверим его при сохранении. Если ресурс окажется от другого сайта, он не сохранится.";
export const tryableNote = "проверим при сохранении";
export const UNCHECKED_NOTE = "не удалось проверить, относится ли ресурс к вашему сайту";
export const inOtherProjectNote = (p: OtherProject) => `уже подключен в проекте «${p.name}»`;

/** Длина списка ресурсов, при которой сервер считает его обрезанным (google_api.MAX_ITEMS): отсутствие в нем ресурса ничего не доказывает. */
export const LIST_CUT_AT = 100;

/** Выбранный раньше ресурс отсутствует в обрезанном списке (на аккаунте больше LIST_CUT_AT ресурсов, выбор сделан номером): он есть, просто не показан. */
export function savedOutsideCutList<T>(items: readonly T[], saved: string | null, idOf: (x: T) => string): boolean {
  return saved !== null && items.length >= LIST_CUT_AT && !items.some((x) => idOf(x) === saved);
}
