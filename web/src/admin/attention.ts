// Тексты и правила экрана «Ждет решения» (Issue #621, решение 150). Без React и без сети.
import { ApiRequestError, type AdminAttentionArticle, type AdminAttentionPublication, type AttentionChannel } from "../api/types";
import { aiKeyErrorText } from "./aiKeys";
import { REAUTH_TEXT } from "./totp";

export const CHANNEL_LABEL: Record<AttentionChannel, string> = {
  site: "Сайт",
  tg: "Telegram",
  max: "MAX",
  vk: "ВКонтакте",
  ok: "Одноклассники",
  dzen: "Дзен",
};

export const PUBLICATION_STATUS: Record<AdminAttentionPublication["status"], { label: string; tone: "warn" | "crit" }> = {
  unknown: { label: "Неясно, вышла ли", tone: "warn" },
  failed: { label: "Не вышла", tone: "crit" },
  awaiting: { label: "Ждет слияния PR", tone: "warn" },
};

export const ARTICLE_STATUS: Record<AdminAttentionArticle["status"], { label: string; tone: "warn" | "crit" }> = {
  revision_requested: { label: "Просит правки", tone: "warn" },
  rejected: { label: "Отказ", tone: "crit" },
};

export const CONFIRM_NOT_PUBLISHED = "Я проверил площадку: статьи там нет. Повтор создаст пост";
export const CONFIRM_RETRY = "Прошлая попытка могла выйти. Я проверил площадку: поста нет";
export const PII_NOTE = "В комментарии найдены персональные данные: автору он не выгрузится";

/** Адрес для ссылки: только https, иначе null (ничего подозрительного в href не попадает). */
export function safeHttpsUrl(v: string | null | undefined): string | null {
  if (!v) return null;
  try {
    const u = new URL(v.trim());
    return u.protocol === "https:" && u.hostname ? u.toString() : null;
  } catch {
    return null;
  }
}

export function attentionErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "reauth_required":
        return REAUTH_TEXT;
      case "section_closed":
        return "Раздел «Клиенты» вам не открыт.";
      case "not_found":
        return "Такой публикации нет. Обновите список.";
      case "not_waiting":
        return "Публикацию уже решили: обновите список.";
      case "bad_outcome":
        return "Такого решения для этой публикации нет.";
      case "confirm_required":
        return "Нужно подтверждение: отметьте, что проверили площадку.";
      case "invalid_url":
        return "Адрес: полный, с https://, без логина, до 400 знаков, без # и utm_ (адрес сайта станет ссылкой в анонсах).";
      case "foreign_host":
        return "Адрес не на сайте клиента и не на площадке этого канала.";
      case "super_admin_only":
        return "Правки для автора выгружает только владелец платформы (суперадмин).";
      case "service_hold":
        return "У клиента остановлены процессы по заявке на удаление данных: выгрузка недоступна.";
    }
  }
  return aiKeyErrorText(e);
}
