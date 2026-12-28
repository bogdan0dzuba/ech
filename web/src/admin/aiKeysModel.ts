// Логика экрана «Ключи ИИ»: проверка формы, тексты ошибок, сбор тела запроса. Без React, без обращений к сети.
// Сам ключ здесь только проходит через функции и нигде не сохраняется, не логируется и не попадает в адрес.
import { ApiRequestError, type AiKey, type AiKeyInput, type AiKeyPatch } from "../api/types";

export const DEFAULT_NAME = "Шлюз ИИ";

export interface FormValues {
  name: string;
  base_url: string;
  model: string;
  /** Только введенное сейчас значение. При изменении пусто: пусто = ключ не меняем. */
  key: string;
  is_primary: boolean;
}
export type FormErrors = Partial<Record<"name" | "base_url" | "model" | "key" | "form", string>>;

export const emptyForm = (first: boolean): FormValues => ({ name: DEFAULT_NAME, base_url: "", model: "", key: "", is_primary: first });
export const formFrom = (k: AiKey): FormValues => ({ name: k.name, base_url: k.base_url, model: k.model, key: "", is_primary: k.is_primary });

const trimUrl = (u: string) => u.trim().replace(/\/+$/, "");
export const sameBaseUrl = (a: string, b: string) => trimUrl(a) === trimUrl(b);

/** Быстрая проверка адреса в интерфейсе: https, доменное имя, порт 443, без логина и пароля. Решает все равно сервер. */
export function isGoodBaseUrl(u: string): boolean {
  try {
    const x = new URL(u.trim());
    return (
      x.protocol === "https:" &&
      x.hostname.includes(".") &&
      !x.hostname.includes(":") &&
      !/^\d+(\.\d+){3}$/.test(x.hostname) &&
      !x.username &&
      !x.password &&
      (x.port === "" || x.port === "443")
    );
  } catch {
    return false;
  }
}

export const BAD_URL_TEXT = "Нужен адрес вида https://api.example.com/v1: https, доменное имя, порт 443, без логина и пароля в адресе.";
export const KEY_FOR_NEW_URL_TEXT = "Вы меняете адрес API: вставьте ключ заново. Старый ключ нельзя отправить на другой адрес.";

/** original = null: добавление ключа. Иначе изменение: ключ нужен только при смене адреса. */
export function validateForm(v: FormValues, original: AiKey | null): FormErrors {
  const e: FormErrors = {};
  if (!v.name.trim()) e.name = "Укажите название.";
  if (!v.base_url.trim()) e.base_url = "Укажите адрес API.";
  else if (!isGoodBaseUrl(v.base_url)) e.base_url = BAD_URL_TEXT;
  // Модель необязательна (как на сервере): ее можно выбрать после проверки из списка шлюза.
  if (!original) {
    if (!v.key.trim()) e.key = "Вставьте ключ.";
  } else if (!sameBaseUrl(v.base_url, original.base_url) && !v.key.trim()) {
    e.key = KEY_FOR_NEW_URL_TEXT;
  }
  return e;
}

export function buildCreate(v: FormValues): AiKeyInput {
  return { name: v.name.trim(), base_url: v.base_url.trim(), model: v.model.trim(), key: v.key.trim(), is_primary: v.is_primary };
}

/** Только измененные поля. Пустой результат = менять нечего. Адрес уходит, только если он правда другой. */
export function buildPatch(original: AiKey, v: FormValues): AiKeyPatch {
  const p: AiKeyPatch = {};
  if (v.name.trim() !== original.name) p.name = v.name.trim();
  if (!sameBaseUrl(v.base_url, original.base_url)) p.base_url = v.base_url.trim();
  if (v.model.trim() !== original.model) p.model = v.model.trim();
  if (v.key.trim()) p.key = v.key.trim();
  if (v.is_primary !== original.is_primary) p.is_primary = v.is_primary;
  return p;
}

/** Код сбоя проверки шлюза (check_error) по-русски. Незнакомый код показываем как есть, без догадок. */
const CHECK_ERRORS: Record<string, string> = {
  unauthorized: "Шлюз отклонил ключ. Проверьте, что ключ верный и не отозван, и вставьте его заново.",
  not_found: "По этому адресу нет списка моделей (/models). Проверьте адрес API: обычно он оканчивается на /v1.",
  unreachable: "Шлюз недоступен. Проверьте адрес API и повторите позже.",
  tls: "Не удалось установить защищенное соединение с шлюзом (ошибка сертификата TLS).",
  timeout: "Шлюз не ответил вовремя. Повторите проверку позже.",
  blocked_address: "Адрес внутренний или служебный: на такие адреса мы не отправляем запросы.",
  bad_response: "Ответ шлюза не похож на ответ OpenAI-совместимого API. Проверьте адрес API.",
  key_unreadable: "Сохраненный ключ не расшифровался. Вставьте ключ заново.",
  models_public:
    "Адрес верный, список моделей получен, но шлюз отдает его и без ключа, поэтому сам ключ так не проверить. Он проверится при первом запросе к модели.",
  no_list: "У этого сервиса нет списка моделей, поэтому заранее ключ не проверить. Он проверится при первом вопросе.",
};
/** Та же причина одной короткой фразой для карточки; полный текст в «Подробнее». */
const CHECK_SHORT: Record<string, string> = {
  unauthorized: "Шлюз отклонил ключ",
  not_found: "По адресу нет списка моделей",
  unreachable: "Шлюз недоступен",
  tls: "Ошибка защищенного соединения",
  timeout: "Шлюз не ответил вовремя",
  blocked_address: "Адрес внутренний, запрос запрещен",
  bad_response: "Ответ не похож на OpenAI-совместимый",
  key_unreadable: "Ключ не расшифровался, вставьте заново",
  models_public: "Адрес работает, ключ проверится при первом запросе",
  no_list: "Ключ проверится при первом вопросе",
  no_models: "шлюз вернул пустой список",
};
export function checkShortText(code: string | null): string {
  if (!code) return "Причина не указана";
  return CHECK_SHORT[code] ?? `Незнакомый ответ проверки (код: ${code.slice(0, 40)})`;
}

/** Статус ключа одним словом для значка карточки. */
export function statusLabel(status: string): { tone: "ok" | "warn" | "crit" | undefined; label: string } {
  if (status === "ok") return { tone: "ok", label: "Ключ работает" };
  if (status === "failed") return { tone: "crit", label: "Ошибка" };
  if (status === "unverified") return { tone: "warn", label: "Не подтвержден" };
  return { tone: undefined, label: "Не проверен" };
}

export function checkErrorText(code: string | null): string {
  if (!code) return "Причина не указана.";
  return CHECK_ERRORS[code] ?? `Проверка не прошла (код: ${code.slice(0, 40)}).`;
}

export const SECTION_CLOSED_TEXT = "Суперадмин не открыл вам этот раздел.";
export const REAUTH_TEXT = "Для изменения ключей подтвердите вход кодом из приложения.";

/** Ошибка запроса к админке ключей по-русски. Тело ответа и сам ключ не показываем. */
export function aiKeyErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "admin_only":
        return "Раздел только для администраторов.";
      case "super_admin_only":
        return "Менять ключи может только суперадмин.";
      case "section_closed":
        return SECTION_CLOSED_TEXT;
      case "reauth_required":
        return REAUTH_TEXT;
      case "bad_base_url":
        return BAD_URL_TEXT;
      case "key_required":
        return KEY_FOR_NEW_URL_TEXT;
      case "name_taken":
        return "Ключ с таким названием уже есть. Выберите другое название.";
      case "conflict":
        return "Другой администратор только что изменил ключи. Обновите страницу и повторите.";
      case "primary_required":
        return "Нельзя просто снять отметку «Основной»: отметьте основным другой ключ.";
      case "bad_key":
        return "Ключ не подходит: нужны латинские буквы, цифры и знаки без пробелов, от 8 до 500 символов.";
      case "bad_name":
        return "Название: от 1 до 64 символов.";
      case "bad_model":
        return "Модель: латинские буквы, цифры и знаки . _ : / @ + -, до 200 символов, без пробелов.";
      case "not_found":
        return "Такого ключа уже нет. Обновите страницу.";
      case "rate_limited":
        return "Проверку можно запускать не чаще раза в 10 секунд. Подождите и повторите.";
      case "invalid_request":
        return "Проверьте поля формы: что-то заполнено неверно.";
      case "storage_unavailable":
        return "На сервере не настроен ключ шифрования: ключи сейчас сохранять и читать нельзя. Напишите разработчику.";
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

export const isReauth = (e: unknown) => e instanceof ApiRequestError && e.code === "reauth_required";
export const isSectionClosed = (e: unknown) => e instanceof ApiRequestError && e.code === "section_closed";
export const isAdminOnly = (e: unknown) => e instanceof ApiRequestError && e.code === "admin_only";

/** Дата и время ISO в вид «08.12.2026, 15:00 МСК». Нет данных = «нет данных». */
export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  return `${d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" })} МСК`;
}

export const yesNo = (v: boolean | null): string => (v === null ? "нет данных" : v ? "да" : "нет");
