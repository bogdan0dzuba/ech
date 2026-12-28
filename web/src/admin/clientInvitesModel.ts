import { ApiRequestError, type ClientInvite, type ClientInviteInput, type ClientInviteMailStatus, type InviteStartMode, type PackageKind, type SeenTerms } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";

/** Тексты и правила блока «Пригласить без сайта» (раздел «Клиенты», миграция 0083). Логика на сервере, здесь только слова. */

export const CABINET_LOGIN_URL = "https://app.echo-ai.tech/login";

/** Адрес входа того же кабинета, где открыта админка (на стенде стенд, на сервере рабочий), как у письма (app_origin). */
export function cabinetLoginUrl(): string {
  const origin = typeof window !== "undefined" ? window.location?.origin : "";
  return origin && origin !== "null" ? `${origin}/login` : CABINET_LOGIN_URL;
}

export const SIGNUP_CLOSED_NOTE =
  "Регистрация сейчас закрыта. Приглашение сохранится, но клиент сможет зарегистрироваться только после того, как суперадмин откроет регистрацию (по списку или для всех) или пригласит клиента сам.";

export const INVITE_HINT =
  "Клиент сам заведет кабинет и добавит сайт. Ему придет письмо со ссылкой, код для входа придет отдельно.";
export const SITE_HINT = "Только для вас: в кабинете клиент введет адрес сам.";
export const PLAN_HINT = "Это еще не оплата. Дни начнут идти не раньше регистрации клиента.";
export const NOTE_HINT = "Видят админы с разделом «Клиенты», клиент нет.";
export const CONTACT_HINT = "Появится в карточке клиента. В письмо не уходит.";

export const START_LABEL: Record<InviteStartMode, string> = {
  signup: "С регистрации клиента",
  admin: "После активации администратором",
  date: "С даты",
};
export const START_HINT: Record<InviteStartMode, string> = {
  signup: "Тариф начнется в день, когда клиент впервые войдет.",
  admin: "При регистрации тариф не начнется. В карточке клиента появится «Тариф ждет активации» и кнопка «Активировать».",
  date: "Тариф начнется с этой даты. Если клиент зарегистрируется позже, то с дня регистрации.",
};
export const KIND_SHORT: Record<PackageKind, string> = { paid: "платный", trial: "пробный", free: "бесплатно" };

/** Условия тарифа в строке приглашения: «Старт, пробный 14 дн., после активации». */
export function termsText(inv: Pick<ClientInvite, "plan_title" | "kind" | "term_months" | "trial_days" | "start_mode" | "start_on" | "price_minor">, rub: (m: number | null | undefined) => string): string {
  if (!inv.plan_title) return "без тарифа";
  const parts = [`Тариф: ${inv.plan_title}`];
  if (inv.kind) parts.push(KIND_SHORT[inv.kind]);
  if (inv.kind === "paid" && inv.price_minor !== undefined) parts.push(`${rub(inv.price_minor)} в месяц`);
  if (inv.kind === "trial" && inv.trial_days) parts.push(`${inv.trial_days} дн.`);
  else if (inv.term_months) parts.push(`${inv.term_months} мес.`);
  if (inv.start_mode === "admin") parts.push("после активации");
  else if (inv.start_mode === "date" && inv.start_on) parts.push(`с ${inv.start_on.split("-").reverse().join(".")}`);
  return parts.join(", ");
}

export interface InviteFormValues {
  email: string;
  company: string;
  site: string;
  contactName: string;
  contactPhone: string;
  note: string;
  plan: string;
  kind: PackageKind;
  /** Цена в месяц, рубли как ввел админ; пусто: из тарифа. */
  price: string;
  months: string;
  trialDays: string;
  startMode: InviteStartMode;
  startOn: string;
}

const PLAN_GONE = "Выбранного тарифа больше нет в списке. Выберите заново.";

/** Условия, которые человек видел: тариф поправили, пока форма открыта, сервер откажет plan_changed. */
export const seenTerms = (p: SeenTerms): SeenTerms => ({ articles_per_month: p.articles_per_month, term_months: p.term_months, price_minor: p.price_minor });

/** Тело запроса из формы. Ошибка ввода: строка с текстом для админа. Условия тарифа уходят только вместе с тарифом. */
export function inviteInput(v: InviteFormValues, plans: (SeenTerms & { id: string })[]): ClientInviteInput | string {
  const out: ClientInviteInput = { email: v.email.trim() };
  const put = (key: "company" | "site_url" | "contact_name" | "contact_phone" | "note", raw: string) => {
    if (raw.trim()) out[key] = raw.trim();
  };
  put("company", v.company);
  put("site_url", v.site);
  put("contact_name", v.contactName);
  put("contact_phone", v.contactPhone);
  put("note", v.note);
  if (!v.plan) return out;
  const plan = plans.find((p) => p.id === v.plan);
  if (!plan) return PLAN_GONE; // на экране его уже нет: не отправлять то, чего человек не видит
  out.plan_id = v.plan;
  out.seen = seenTerms(plan);
  out.kind = v.kind;
  if (v.kind === "paid" && v.price.trim()) {
    const n = Number(v.price.replace(/\s/g, "").replace(",", "."));
    if (!Number.isFinite(n) || n <= 0 || n > 1_000_000_000) return "Цена в месяц: положительное число рублей, например 12 300.";
    out.price_minor = Math.round(n * 100);
  }
  if (v.kind === "trial") {
    const d = Number(v.trialDays);
    if (!Number.isInteger(d) || d < 1 || d > 366) return "Пробный период: от 1 до 366 дней.";
    out.trial_days = d;
  } else if (v.months.trim()) {
    const m = Number(v.months);
    if (!Number.isInteger(m) || m < 1 || m > 36) return "Срок: от 1 до 36 месяцев.";
    out.months = m;
  }
  out.start_mode = v.startMode;
  if (v.startMode === "date") {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(v.startOn)) return "Укажите дату начала обслуживания.";
    out.start_on = v.startOn;
  }
  return out;
}
export const COMPANY_HINT = "Станет названием клиента в кабинете и в этом списке.";
export const REAUTH_TEXT = "Чтобы приглашать клиентов, подтвердите вход.";
export const REAUTH_HINT = "После этого повторите отправку.";
export const REAUTH_OFF = "Подтвердите вход: войдите заново, вы вернетесь на эту страницу.";
export const REAUTH_NEAR = "Ничего не отправлено: сервер просит подтвердить вход. Подтвердите его в плашке над формой и повторите.";

export const STATUS: Record<ClientInvite["status"], { label: string; tone?: "ok" | "warn" }> = {
  invited: { label: "Приглашен" },
  expired: { label: "Срок истек", tone: "warn" },
  registered: { label: "Зарегистрирован", tone: "ok" },
};

/** Срок продлевает только ушедшее письмо, а новое приглашение на тот же адрес заменяет истекшее. */
export const EXPIRED_NO_MAIL = "Срок приглашения истек. Отмените его и пригласите клиента заново.";

/** Что стало с письмом: что произошло и что делать. expired: письмо не ушло, и срок остался истекшим. */
export function mailText(status: ClientInviteMailStatus | null, expired = false): string {
  if (expired && status === "disabled") return `Письмо не отправлено: отправка писем выключена. ${EXPIRED_NO_MAIL}`;
  if (expired && status === "rejected") return `Почтовый сервис отклонил письмо: проверьте адрес. ${EXPIRED_NO_MAIL}`;
  if (expired && status === "unknown") return `Не удалось подтвердить отправку последнего письма. ${EXPIRED_NO_MAIL}`;
  if (expired && status === "rate_limited") return `Письмо не отправлено: за последний час отправлено слишком много приглашений. Срок приглашения истек, клиент по нему не войдет. Отправьте позже: срок продлится вместе с письмом.`;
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
  prepared_client_required: "Выберите карточку клиента с оплаченным тарифом.",
  paid_plan_required: "Назначьте действующий платный тариф.",
  payment_required: "Нужны действующий платный тариф и оплата текущего периода. Оплату отмечает сотрудник с доступом к финансам.",
  client_unavailable: "Карточка занята, уже приглашена или недоступна. Обновите список.",
  mode_changed: "Изменился порядок регистрации. Обновите страницу.",
  signup_closed: "Сейчас выдавать приглашения может только суперадмин.",
  invalid_email: "Нужен адрес электронной почты, например name@company.ru.",
  invalid_company: "Название компании: до 200 символов, без ссылок, адресов почты и служебных символов.",
  invalid_site: "Похоже, это не адрес сайта (страница в соцсети не подойдет). Пример: company.ru",
  already_registered: "С этим адресом уже есть аккаунт. Найдите клиента в списке ниже: второй аккаунт мы не создаем.",
  already_invited: "Этому адресу уже отправлено действующее приглашение. Его можно отправить повторно в списке приглашений.",
  plan_not_found: "Такого тарифа нет. Обновите страницу.",
  plan_inactive: "Тариф в архиве. Выберите другой, верните его из архива в «Финансы» → «Тарифы» и повторите попытку.",
  plan_changed: "Пока форма была открыта, тариф поменяли. Ничего не сохранено. Проверьте новую цену, срок и число статей и отправьте еще раз.",
  resend_too_soon: "Письмо уже отправлено недавно. Повторить можно через 10 минут после прошлой отправки.",
  resend_limit: "На этот адрес отправлено 5 писем, больше не отправляем. Передайте клиенту текст приглашения сами.",
  invite_save_failed: "Не удалось подтвердить сохранение. Обновите список перед повторной попыткой.",
  not_found: "Приглашения уже нет: его отменили. Список обновлен.",
  bad_name: "Имя контакта: до 200 символов, без ссылок и адресов почты.",
  bad_phone: "Телефон: цифры, пробелы, +, -, скобки, до 32 символов.",
  invalid_note: "Комментарий: до 500 символов, без служебных символов.",
  bad_price: "Цена задается только платному тарифу: положительное число рублей.",
  bad_term: "Срок: от 1 до 36 месяцев у платного и бесплатного, днями у пробного.",
  trial_needs_days: "Пробный период: от 1 до 366 дней.",
  bad_kind: "Неизвестный вид тарифа. Обновите страницу.",
  bad_start_mode: "Неизвестный способ начала. Обновите страницу.",
  bad_start: "Дата начала: не раньше сегодняшнего дня и не дальше 400 дней вперед.",
  terms_without_plan: "Условия задаются вместе с тарифом: выберите тариф.",
  invited_elsewhere: "Этот адрес уже приглашен в другой проект. Дождитесь входа или отмените то приглашение в «Клиентах».",
  seat_invited: "В этот кабинет уже приглашен другой адрес, место одно. Ваше приглашение не создано, письмо не отправлено.",
  staff_account: "Это адрес сотрудника Echo AI: он и так видит кабинет. Нужна почта клиента.",
  account_disabled: "Аккаунт с этим адресом отключен. Укажите другую почту.",
  client_owns: "Клиент сам владеет этим кабинетом: приглашать не нужно. Обновите страницу.",
  already_joined: "Клиент уже вошел в этот кабинет. Обновите страницу.",
  project_unavailable: "В этот проект пригласить нельзя: он внутренний, удаляется или без ведущего.",
  section_closed: "Тариф, цену и срок в приглашении задает сотрудник, которому открыты тарифы.",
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
