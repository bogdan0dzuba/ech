import { CONNECTION_CHANGED } from "./expectedSite";
import type { VkAccess } from "./api/types";

// Версия текста согласия из сборки. При изменении текста менять вместе с сервером (vk_access.CONSENT_VERSION).
export const VK_CONSENT_VERSION = "2026-12-22.1";
export const VK_CONSENT_TEXT = "Подключая, вы разрешаете Echo AI публиковать на стене этого сообщества анонсы новых статей после их выхода на сайте. Отключить можно в любой момент.";

/** club123 или короткое имя из того, что вставил человек, null: это не адрес сообщества. Те же правила на сервере
 * (vk_page.name_in) и на странице по ссылке клиента (access_social_page). */
export function vkName(address: string): string | null {
  const name = address.trim().replace(/^(https?:\/\/)?((www|m)\.)?vk\.(com|ru)\//i, "").replace(/^@/, "")
    .split(/[?#]/)[0].replace(/\/+$/, "").replace(/^(public|event|club)?([1-9][0-9]{0,14})$/i, "club$2");
  if (!/^[a-z0-9_.]{2,64}$/i.test(name) || !/[a-z]/i.test(name)) return null;
  return /^(id[0-9]+|feed|im|groups|settings|.*\.(com|ru|me))$/i.test(name) ? null : name;
}

/** Страница ключей сообщества («Работа с API»). */
export const vkPage = (name: string) => `https://vk.ru/${name}?act=tokens`;
/** Номер уже в адресе: спрашивать сервер не о чем. */
export const vkNumbered = (name: string) => /^club[1-9][0-9]{0,14}$/.test(name);

const REASONS: Record<string, string> = {
  key_format: "Это не похоже на ключ сообщества. Скопируйте его целиком.",
  key_invalid: "Ключ не действует: его удалили или скопировали не полностью. Создайте новый.",
  not_community_key: "Нужен ключ сообщества, а не личный. Создайте его в настройках сообщества.",
  no_wall_right: "У ключа нет доступа к стене. Создайте новый ключ и отметьте доступ к стене сообщества.",
  group_taken: "Это сообщество уже подключено к другому проекту. Сначала отключите его там.",
  group_released: "Это сообщество подключили к другому проекту.",
  no_site: "Сначала укажите адрес сайта проекта.",
  not_open: "Подключение ВКонтакте скоро откроется.",
  network: "ВКонтакте не отвечает. Повторите позже.",
  busy: "Сейчас много проверок. Повторите через 10 секунд.",
  rate_limited: "Слишком часто. Повторите через 10 секунд.",
  consent_required: "Нужно согласие на публикации.",
  consent_outdated: "Кабинет обновился. Перезагрузите страницу.",
  connection_changed: CONNECTION_CHANGED,
  not_connected: "Сообщество не подключено.",
  service_hold: "Проект остановлен, подключить сообщество нельзя.",
  owner_only: "Сообществом управляет владелец проекта.",
  support_forbidden: "В режиме поддержки изменения недоступны.",
  project_not_found: "Проект недоступен. Выберите его заново.",
};

export function vkReason(code: string | null): string | null {
  return code && Object.hasOwn(REASONS, code) ? REASONS[code] : null;
}

export function vkError(error: unknown): string {
  // произвольный ответ сервера не показываем
  const code = error && typeof error === "object" && "code" in error && typeof error.code === "string" ? error.code : null;
  return vkReason(code) ?? "Не получилось. Повторите позже.";
}

/** Сервер закрыл новые подключения (vk_access.OPEN): карточки нет, пока сообщество не подключено. */
export function vkHidden(data: VkAccess | null): boolean {
  return data !== null && data.status === "none" && !data.available;
}
