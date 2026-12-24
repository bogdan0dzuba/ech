import { CONNECTION_CHANGED } from "./expectedSite";
import type { Me, VkAccess } from "./api/types";

// Версия текста согласия из сборки. При изменении текста менять вместе с сервером (vk_access.CONSENT_VERSION).
export const VK_CONSENT_VERSION = "2026-12-22.1";
export const VK_CONSENT_TEXT = "Подключая, вы разрешаете Echo AI публиковать на стене этого сообщества анонсы новых статей после их выхода на сайте. Отключить можно в любой момент.";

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

/** Подключение пока открыто только сотрудникам Echo AI и во внутренних проектах (docs/VK.md): клиенту его не показываем, в том числе при сбое ответа. */
export function vkHidden(me: Me, data: VkAccess | null): boolean {
  return data ? data.status === "none" && !data.available : me.platform_role === "client";
}
