import { ApiRequestError, type ClientInvite, type ClientInviteMailStatus } from "../api/types";
import { aiKeyErrorText } from "./aiKeys";

/** Тексты и правила блока «Пригласить клиента» (раздел «Клиенты», миграция 0083). Логика на сервере, здесь только слова. */

export const CABINET_LOGIN_URL = "https://app.echo-ai.tech/login";

/** Адрес входа того же кабинета, где открыта админка (на стенде стенд, на сервере рабочий), как у письма (app_origin). */
export function cabinetLoginUrl(): string {
  const origin = typeof window !== "undefined" ? window.location?.origin : "";
  return origin && origin !== "null" ? `${origin}/login` : CABINET_LOGIN_URL;
}

export const SIGNUP_CLOSED_NOTE =
  "Регистрация сейчас закрыта. Приглашение сохранится, но клиент сможет зарегистрироваться только после того, как суперадмин откроет регистрацию (по списку или для всех) или пригласит клиента сам.";

export const INVITE_HINT =
  "Клиент получит письмо со ссылкой на кабинет и войдет по коду, который придет на этот адрес. Регистрация для него откроется сама, список «Команда → Регистрация» трогать не нужно.";
export const SITE_HINT = "Для вас и для поиска. Адрес сайта клиент введет в кабинете сам: там проверка и первая диагностика.";
export const PLAN_HINT = "Назначится в день регистрации клиента.";
export const COMPANY_HINT = "Станет названием клиента в кабинете и в этом списке.";
export const REAUTH_TEXT = "Чтобы приглашать клиентов, подтвердите вход.";
export const REAUTH_HINT = "Приглашать, отправлять повторно и отменять можно 12 часов после входа или ввода кода; приглашение с тарифом требует входа не старше 10 минут.";
export const REAUTH_OFF = "Нужен свежий вход: для приглашения не старше 12 часов, для приглашения с тарифом не старше 10 минут. Войдите заново: вы вернетесь на эту страницу.";
export const REAUTH_NEAR = "Ничего не отправлено: нужен более свежий вход. Подтвердите вход в плашке над формой и повторите.";

export const STATUS: Record<ClientInvite["status"], { label: string; tone?: "ok" | "warn" }> = {
  invited: { label: "Приглашен" },
  expired: { label: "Срок истек", tone: "warn" },
  registered: { label: "Зарегистрирован", tone: "ok" },
};

/** Что стало с письмом. Одно предложение: что произошло и что делать. */
export function mailText(status: ClientInviteMailStatus | null): string {
  switch (status) {
    case "accepted":
      return "Письмо принято почтовым сервисом. Доставку в ящик сервис не подтверждает.";
    case "unknown":
      return "Не удалось подтвердить отправку письма. Не отправляйте повторно сразу: скопируйте текст приглашения и передайте клиенту сами.";
    case "rejected":
      return "Почтовый сервис отклонил письмо. Проверьте адрес или передайте клиенту текст приглашения сами.";
    case "disabled":
      return "Письмо не отправлено: отправка писем выключена. Приглашение действует, передайте клиенту текст приглашения сами.";
    case "rate_limited":
      return "Письмо не отправлено: за последний час отправлено слишком много приглашений. Приглашение действует, отправьте позже или передайте текст сами.";
    case "inactive":
      return "Приглашение отменили до отправки, письма нет.";
    default:
      return "Письмо еще не отправлялось.";
  }
}

/** Короткая отметка в строке списка. */
export function mailShort(status: ClientInviteMailStatus | null): { label: string; tone?: "ok" | "warn" | "crit" } {
  switch (status) {
    case "accepted":
      return { label: "Письмо отправлено", tone: "ok" };
    case "disabled":
    case "rate_limited":
      return { label: "Письмо не отправлено", tone: "warn" };
    case "rejected":
      return { label: "Письмо отклонено", tone: "crit" };
    case "unknown":
      return { label: "Отправка не подтверждена", tone: "warn" };
    default:
      return { label: "Письма нет" };
  }
}

export const ERROR_TEXT: Record<string, string> = {
  invalid_email: "Нужен адрес электронной почты, например name@company.ru.",
  invalid_company: "Название компании: до 200 символов, без ссылок, адресов почты и служебных символов.",
  invalid_site: "Похоже, это не адрес сайта. Пример: company.ru",
  already_registered: "С этим адресом уже есть аккаунт. Найдите клиента в списке ниже: второй аккаунт мы не создаем.",
  already_invited: "Этому адресу уже отправлено действующее приглашение. Его можно отправить повторно в списке приглашений.",
  plan_not_found: "Такого тарифа нет. Обновите страницу.",
  plan_inactive: "Тариф выключен. Выберите другой или пригласите без тарифа.",
  resend_too_soon: "Письмо уже отправлено недавно. Повторить можно через 10 минут после прошлой отправки.",
  resend_limit: "На этот адрес отправлено 5 писем, больше не отправляем. Передайте клиенту текст приглашения сами.",
  invite_save_failed: "Не удалось подтвердить сохранение. Обновите список перед повторной попыткой.",
  not_found: "Приглашения уже нет: его отменили. Список обновлен.",
};

export function inviteErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && ERROR_TEXT[e.code]) return ERROR_TEXT[e.code];
  return aiKeyErrorText(e);
}

/** Дата по Москве без времени. */
export function dayText(iso: string | null): string {
  if (!iso) return "нет данных";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "нет данных";
  return d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Europe/Moscow" });
}

/** Текст, который админ может переслать клиенту сам (мессенджер, своя почта), если письмо не ушло. */
export function inviteCopyText(inv: Pick<ClientInvite, "email" | "expires_at" | "company">, loginUrl = cabinetLoginUrl()): string {
  const what = inv.company ? `сайт компании «${inv.company}»` : "ваш сайт";
  return [
    `Здравствуйте! Приглашаем подключить ${what} к Echo AI.`,
    `Откройте ${loginUrl} и введите адрес ${inv.email}: на него придет код для входа.`,
    `Приглашение действует до ${dayText(inv.expires_at)}.`,
  ].join("\n");
}

/** Сколько ждать до повторной отправки, по-человечески. null: можно сейчас. */
export function resendWait(inv: Pick<ClientInvite, "resend_after">, nowMs = Date.now()): string | null {
  if (!inv.resend_after) return null;
  const left = Date.parse(inv.resend_after) - nowMs;
  if (!Number.isFinite(left) || left <= 0) return null;
  const minutes = Math.ceil(left / 60_000);
  return `Повторно через ${minutes} мин.`;
}

/** Действующие и истекшие наверху (их ведет админ), зарегистрированные отдельно. */
export function splitInvites(items: ClientInvite[]): { open: ClientInvite[]; registered: ClientInvite[] } {
  return { open: items.filter((i) => i.status !== "registered"), registered: items.filter((i) => i.status === "registered") };
}
