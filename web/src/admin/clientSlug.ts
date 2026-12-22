// Переименование slug клиента в админке (Issue #457): проверка формы и тексты отказов. Без React и без сети.
// Решает сервер: проверка в интерфейсе только экономит запрос.
import { ApiRequestError } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";
import { REAUTH_TEXT } from "./totpModel";

/** Как на сервере (app/echo_api/client_slug.py): 3-32 знака, латиница нижнего регистра, цифры и дефис, не с дефиса. */
export const SLUG_RE = /^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$/;
export const SLUG_RULES = "От 3 до 32 знаков: латинские буквы нижнего регистра, цифры и дефис, начало и конец буква или цифра.";
export const SLUG_NOTE = "Имя папки статей content/<имя>/ в закрытом репозитории, каталога клиента и журналов. Менять можно только до первой статьи: потом имя привязано к файлам.";

/** null: можно отправлять. */
export function slugProblem(value: string, current: string): string | null {
  if (!SLUG_RE.test(value)) return SLUG_RULES;
  if (value === current) return "Это имя уже стоит.";
  return null;
}

const LOCKED: Record<string, string> = {
  slug_has_articles: "У клиента уже есть статьи: имя привязано к папке content/<имя>/. Смена после первой статьи отдельная задача с переносом папок.",
  slug_has_blog: "У клиента подключен блог на поддомене: имя передано в выгрузку блога. Переименовать нельзя.",
  slug_has_brief_export: "Облачный бриф клиента уже выгружен: путь файла содержит имя. Переименовать нельзя.",
  slug_public_repo: "Папка этого клиента лежит в публичном репозитории ech (content/<имя>/). Переименовать нельзя, пока она не перенесена в закрытый ech-content.",
  slug_domain_move_pending: "Идет подготовка перехода на другой домен. Сначала завершите или отмените ее, затем меняйте имя.",
};

/** Подпись у недоступной кнопки; null, когда переименовать можно. */
export function lockedText(code: string | null): string | null {
  if (code === null) return null;
  return LOCKED[code] ?? "Переименовать сейчас нельзя.";
}

export function slugErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "invalid_slug":
      case "invalid_request":
        return SLUG_RULES;
      case "slug_reserved":
        return "Это имя зарезервировано или похоже на случайное (c- и 8 шестнадцатеричных знаков): выберите другое.";
      case "slug_taken":
        return "Такое имя уже занято другим клиентом.";
      case "slug_was_used":
        return "Это имя раньше носил другой клиент: в папке content/<имя>/ могли остаться его файлы. Выберите другое имя.";
      case "slug_unchanged":
        return "Это имя уже стоит.";
      case "reauth_required":
        return REAUTH_TEXT; // ActionError заменит его полем кода из приложения
      case "super_admin_only":
        return "Переименовать может только суперадмин.";
      case "not_found":
        return "Клиент не найден. Обновите список.";
      default:
        if (e.code in LOCKED) return LOCKED[e.code];
    }
  }
  return aiKeyErrorText(e);
}
