// Логика экрана «Команда»: тексты ошибок и подписи. Без React, без обращений к сети.
import { ApiRequestError, type AdminInviteMailStatus, type SignupMode } from "../api/types";

export const TEAM_REAUTH_TEXT = "Подтвердите вход кодом из приложения.";
/** Короткая подсказка рядом с кнопкой действия: плашка повторного входа стоит вверху страницы и может быть вне экрана. */
export const TEAM_REAUTH_NEAR_TEXT = "Ничего не изменено: сервер просит подтвердить вход. Подтвердите вход в плашке вверху страницы и повторите.";
/** То же для опасных действий: им нужен вход или код не старше 10 минут. */
export const TEAM_STRICT_NEAR_TEXT = "Ничего не изменено: для этого действия вход или ввод кода должен быть не старше 10 минут. Подтвердите вход в плашке вверху страницы и повторите.";
export const TEAM_REAUTH_HINT = "Сброс приложения админа, разделы с деньгами и ключами (в том числе включение входа такому админу) и режим «Открыта всем» требуют входа или кода не старше 10 минут.";
/** Админ без приложения для кодов: подтвердить можно только новым входом, страница и введенное сохраняются. */
export const TEAM_OFF_REAUTH = "Для сброса приложения, разделов с деньгами, включения входа такому админу и режима «Открыта всем» нужен вход не старше 10 минут. Войдите заново: вы вернетесь на эту страницу, введенный логин сохранится.";

export const EMPTY_LOGIN_TEXT = "Введите логин Яндекса или e-mail.";

/** Режимы регистрации: код сервера, название, пояснение. */
export const SIGNUP_MODES: { mode: SignupMode; label: string; hint: string }[] = [
  { mode: "closed", label: "Закрыта", hint: "Новые пользователи не регистрируются." },
  { mode: "allowlist", label: "По списку", hint: "Регистрируются только логины из списка ниже." },
  { mode: "open", label: "Открыта всем", hint: "Зарегистрироваться может любой человек с Яндекс ID или e-mail." },
];
export const OPEN_WARNING = "Открывайте, когда готовы тексты согласия и оферты.";
export const SERVER_SOURCE_TEXT = "Сейчас режим задан на сервере, выбор здесь его заменит.";

export const GRANTED_TEXT = "Права выданы, действуют сразу.";
export const INVITED_TEXT = "Пользователя еще нет. Приглашение на 7 дней: права появятся при первом входе.";
export const INVITE_CABINET_URL = "https://app.echo-ai.tech/";
export function inviteMailText(status?: AdminInviteMailStatus): string {
  switch (status) {
    case "accepted": return "Письмо принято Яндекс Postbox; доставка в ящик не подтверждена.";
    case "unknown": return "Не удалось подтвердить прием письма. Не повторяйте отправку; передайте адрес кабинета вручную.";
    case "rejected": return "Postbox отклонил письмо. Передайте адрес кабинета вручную.";
    case "disabled": return "Письмо не отправлено: отправка приглашений выключена или не заданы ключи почты. Передайте адрес кабинета вручную.";
    case "rate_limited": return "Письмо не отправлено: достигнут лимит отправки. Передайте адрес кабинета вручную.";
    case "no_email": return "Письмо не отправлено: указан только логин Яндекса. Передайте адрес кабинета вручную.";
    case "inactive": return "Приглашение уже не действует, письмо не отправлено.";
    default: return "Нет данных об отправке письма. При необходимости передайте адрес кабинета вручную.";
  }
}

export const ACCESS_TITLE = "Доступы";
export const ALL_SECTIONS_TEXT = "Все разделы";

/** Набор разделов после переключения одного: порядок по каталогу, чужие (не из каталога) ключи остаются в конце. */
export function toggleSection(current: string[], key: string, on: boolean, catalog: { key: string }[]): string[] {
  const next = new Set(current);
  if (on) next.add(key);
  else next.delete(key);
  const known = catalog.map((c) => c.key).filter((k) => next.has(k));
  const rest = [...next].filter((k) => !catalog.some((c) => c.key === k));
  return [...known, ...rest];
}

type Catalog = { key: string; default_for_admin: boolean; grantable: boolean }[];
/** Разделы, за которыми пока нет ни экрана, ни данных: выдавать нечего. Выданные раньше видны, пока их не снимут. */
const NO_SCREEN = ["articles", "api", "settings"];
/** «Статьи» открыты всем по умолчанию: о них на экране не говорим вовсе, в наборе они остаются как были. */
const SILENT = "articles";
/** Деньги компании выбирают одним списком: шире просмотра только весь раздел. */
export const FINANCE_KEYS = ["finance", "finance_view"];
export const OWN_LEVEL = "Свои права";
interface Level { key: string; label: string; sections: string[] }
/** Готовые наборы. Уровень нигде не хранится: его узнаем по набору разделов. */
const LEVELS: Level[] = [
  { key: "manager", label: "Менеджер", sections: ["clients", "service_packages", "tariffs", "receipts", "leads"] },
  { key: "partner", label: "Совладелец", sections: ["clients", "finance_view", "leads"] },
  { key: "clients", label: "Только клиенты", sections: ["clients"] },
  { key: "tech", label: "Технический специалист", sections: ["clients", "ai_keys", "audit"] },
];
export const rightsOnScreen = <T extends { key: string; grantable: boolean }>(catalog: T[], granted: string[] = []): T[] =>
  catalog.filter((c) => c.grantable && (!NO_SCREEN.includes(c.key) || (c.key !== SILENT && granted.includes(c.key))));
/** Уровни, все разделы которых сервер умеет выдать. */
export const levelsFor = (catalog: Catalog) => LEVELS.filter((l) => l.sections.every((k) => catalog.some((c) => c.key === k && c.grantable)));
export const sameRights = (a: string[], b: string[]) => a.length === b.length && a.every((k) => b.includes(k));
export const levelOf = (sections: string[], levels: Level[] = LEVELS) => levels.find((l) => sameRights(l.sections, sections.filter((k) => k !== SILENT)));
const ordered = (next: string[], catalog: { key: string }[]) => [...catalog.map((c) => c.key).filter((k) => next.includes(k)), ...next.filter((k) => !catalog.some((c) => c.key === k))];
export const setLevel = (current: string[], level: Level | undefined, catalog: Catalog) =>
  level ? ordered([...level.sections, ...current.filter((k) => k === SILENT)], catalog) : current;
export const setFinance = (current: string[], key: string, catalog: Catalog) =>
  ordered([...current.filter((k) => !FINANCE_KEYS.includes(k)), ...(key ? [key] : [])], catalog);

/** Действия «Команды», которым нужен вход не старше 10 минут: новый раздел сверх умолчаний и режим «open». */
export const isStrictRights = (catalog: Catalog, before: string[], after: string[]) =>
  after.some((k) => !before.includes(k) && catalog.some((c) => c.key === k && !c.default_for_admin));
/** Включить вход админу с уже выданным разделом сверх умолчаний: вход не старше 10 минут (отключение хранит разделы). */
export const isStrictEnable = (catalog: { key: string; default_for_admin: boolean }[], sections: string[], disabled: boolean) =>
  disabled && sections.some((k) => catalog.some((c) => c.key === k && !c.default_for_admin));
export const isStrictMode = (mode: string) => mode === "open";

/** Нормализует сервер, интерфейс только обрезает пробелы. */
export const cleanLogin = (v: string) => v.trim();

export function serverAllowlistText(n: number): string | null {
  if (n <= 0) return null;
  const w = n % 100 > 10 && n % 100 < 20 ? "логинов" : n % 10 === 1 ? "логин" : n % 10 > 1 && n % 10 < 5 ? "логина" : "логинов";
  const verb = n % 10 === 1 && n % 100 !== 11 ? "разрешен" : "разрешены";
  return `Еще ${n} ${w} ${verb} в настройках сервера.`;
}

/** Ошибка запроса по-русски. Тело ответа не показываем. */
export function teamErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "invalid_login":
        return "Похоже, это не логин Яндекса и не e-mail.";
      case "invite_save_failed":
        return "Не удалось подтвердить сохранение приглашения. Обновите список перед повторной попыткой.";
      case "ambiguous_login":
        return "Этот логин у двух учетных записей. Такой случай разбираем на сервере.";
      case "already_admin":
        return "Этот пользователь уже админ.";
      case "already_invited":
        return "Приглашение на этот логин уже есть.";
      case "already_listed":
        return "Логин уже в списке.";
      case "user_disabled":
        return "Учетная запись отключена.";
      case "cannot_change_self":
        return "Свои права менять нельзя.";
      case "cannot_change_super_admin":
        return "Права суперадмина так не меняются.";
      case "not_admin":
        return "Этот пользователь не админ. Обновите страницу.";
      case "has_projects":
        return "Список сайтов этого человека изменился. Проверьте его и повторите.";
      case "super_admin_only":
        return "Только для суперадмина.";
      case "section_closed":
        return "Суперадмин не открыл вам этот раздел.";
      case "unknown_section":
        return "Такого раздела нет. Обновите страницу.";
      case "totp_not_enrolled":
        return "У этого админа приложение для кодов уже не подключено. Обновите список.";
      case "reauth_required":
        return TEAM_REAUTH_TEXT;
      case "not_found":
        return "Такой записи уже нет. Обновите страницу.";
      case "invalid_mode":
        return "Такого режима регистрации нет.";
      case "conflict":
        return "Кто-то изменил данные одновременно, обновите.";
      case "network":
        return "Нет связи с сервером. Проверьте интернет и повторите.";
      case "bad_response":
        return "Сервер ответил неожиданно. Повторите позже.";
    }
    if (e.status === 401) return "Сессия закончилась. Войдите заново.";
    if (e.status === 403) return "Нет прав на это действие.";
    if (e.status >= 500) return "Сервер не смог выполнить запрос. Повторите чуть позже.";
    return `Не получилось (код: ${e.code.slice(0, 40)}).`;
  }
  return "Не получилось. Повторите чуть позже.";
}

export const isSuperOnly = (e: unknown) => e instanceof ApiRequestError && e.code === "super_admin_only";
/** Данные на сервере изменились: список на экране устарел и его надо перечитать. */
export const isStale = (e: unknown) => e instanceof ApiRequestError && (e.code === "conflict" || e.code === "not_found" || e.code === "not_admin" || e.code === "has_projects" || e.code === "already_invited");
export const grantResultUnknown = (e: unknown) => !(e instanceof ApiRequestError) || e.code === "network" || e.code === "bad_response" || e.status >= 500;
export const GRANT_RESULT_UNKNOWN_TEXT = "Не удалось подтвердить результат. Проверьте список админов и приглашений перед повторным действием.";

/** Свежий вход: fresh_until пуст или уже прошел. */
export const needsReauth = (fresh: string | null) => fresh === null || !(Date.parse(fresh) > Date.now());

/** Что открыто админу, одной строкой: в свернутом виде доступы видны без раскрытия. */
export function openedText(grantable: { key: string; label: string }[], sections: string[]): string {
  const open = grantable.filter((c) => sections.includes(c.key)).map((c) => c.label);
  if (open.length === 0) return "Разделы не открыты";
  return open.length === grantable.length ? "Открыты все разделы, которые можно выдать" : `Открыто: ${open.join(", ")}`;
}
