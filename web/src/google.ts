import type { Connection, Me } from "./api/types";

/** Права на чтение, которые запрашивает сервер (app/echo_api/google_oauth.py). В Connection.scopes приходят полными адресами. */
export const GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly";
export const GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly";

export const GOOGLE_PERMISSIONS_URL = "https://myaccount.google.com/permissions";

export function google(me: Me): Connection | undefined {
  return me.connections.find((c) => c.provider === "google");
}

/** Подключение еще что-то значит для клиента: работает, просит действия или сломано. Отозванное и отсутствующее нет. */
export function googleActive(c: Connection | undefined): boolean {
  return c?.status === "connected" || c?.status === "action_required" || c?.status === "error";
}

/**
 * Экран Google показываем, только если сервер его настроил или у клиента уже есть подключение (его надо видеть и уметь отключить).
 * Иначе ни кнопки, ни «скоро».
 */
export function googleVisible(me: Me): boolean {
  return me.google_available === true || googleActive(google(me));
}

/** Какие права на чтение выданы. null: список прав не пришел, это «нет данных», а не «не выдано». */
export function googleGrants(c: Connection | undefined): { gsc: boolean | null; ga4: boolean | null } {
  if (!c || c.scopes.length === 0) return { gsc: null, ga4: null };
  return { gsc: c.scopes.includes(GSC_SCOPE), ga4: c.scopes.includes(GA4_SCOPE) };
}

/** Рабочее подключение, где выдано только одно право из двух: честно говорим, какой сервис не подключен. */
export function googlePartialText(c: Connection | undefined): string | null {
  if (c?.status !== "connected") return null;
  const { gsc, ga4 } = googleGrants(c);
  if (gsc === true && ga4 === false) return "Выдан доступ только к Search Console. GA4 не подключен. Чтобы добавить его, подключите Google заново и отметьте оба права.";
  if (gsc === false && ga4 === true) return "Выдан доступ только к GA4. Search Console не подключен. Чтобы добавить его, подключите Google заново и отметьте оба права.";
  return null;
}

const REASON_TEXT: Record<string, string> = {
  scopes_missing: "Google не выдал права на чтение Search Console и GA4 (или вы сняли их в аккаунте Google). Подключите заново и отметьте хотя бы одно из двух.",
  refresh_rejected: "Доступ к Google перестал работать: его отозвали в аккаунте Google или истек срок. Подключите заново.",
  no_refresh_token: "Google выдал доступ без постоянного разрешения, он перестанет работать в течение часа. Подключите заново и подтвердите доступ целиком.",
  api_rejected: "Search Console или GA4 не принимают доступ. Подключите заново тем аккаунтом Google, где ваш сайт и ресурс.",
};

export function googleReasonText(reason: string | null | undefined): string {
  return REASON_TEXT[reason ?? ""] ?? "Доступ к Google перестал работать. Подключите заново.";
}

/** Плашка «нужно действие» для Google: отдельно от Яндекса, свои причины. Подключить заново может только владелец и только пока приложение Google настроено. */
export function googleReconnectNotice(me: Me): { text: string; canReconnect: boolean } | null {
  const g = google(me);
  if (g?.status !== "action_required") return null;
  const owner = me.membership_role === "owner";
  const text = googleReasonText(g.reason);
  return { text: owner ? text : `${text} Подключить заново может владелец проекта.`, canReconnect: owner && me.google_available === true };
}

/** Что сказать клиенту, вернувшемуся из Google на /?connected=google. Решает состояние подключения на сервере, а не сам возврат. */
export function googleReturnNotice(me: Me): { ok: boolean; text: string } {
  const g = google(me);
  if (!g || g.status === "revoked" || g.status === "not_connected") return { ok: false, text: "Нет данных о подключении Google. Откройте настройки и проверьте его состояние." };
  if (g.status !== "connected") return { ok: false, text: googleReasonText(g.reason) };
  const part = googlePartialText(g);
  if (part) return { ok: true, text: `Google подключен частично. ${part} Сайт и ресурс можно выбрать в мастере подключения.` };
  return { ok: true, text: "Google подключен. Теперь выберите сайт Search Console и ресурс GA4 в мастере подключения." };
}

/** Возврат с подключения Google: ?connect_error=<код>&provider=google. Незнакомый код показываем как есть. */
const CONNECT_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Google. Это необязательно: работа идет и без него.",
  scopes_missing: "Google не выдал ни одного права на чтение: нужен хотя бы Search Console или GA4. Подключите еще раз и отметьте нужные права.",
  session_expired: "Время подключения вышло. Начните еще раз.",
  storage: "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже.",
  oauth_failed: "Подключение к Google не удалось. Повторите позже.",
};
export function googleConnectErrorText(code: string | null): string | null {
  if (!code) return null;
  return CONNECT_ERRORS[code] ?? `Не удалось подключить Google (код: ${code.slice(0, 40)}).`;
}

/** Код сбоя одного сервиса в ответе discover. app_unavailable это сбой нашего приложения Google: клиента переподключать не просим. */
export function googleSourceErrorText(code: string): string {
  switch (code) {
    case "token_rejected":
      return "Google отклонил доступ. Подключите Google заново в настройках.";
    case "scope_missing":
      return "Для этого сервиса не хватает права. Подключите Google заново и отметьте его.";
    case "app_unavailable":
      return "Приложение Echo AI в Google сейчас недоступно. Это сбой на нашей стороне, подключать заново не нужно: повторите позже или напишите нам.";
    case "forbidden":
      return "Google не разрешил читать этот сервис с текущим доступом.";
    case "rate_limited":
      return "Google просит подождать: слишком много запросов. Повторите через несколько минут.";
    case "unavailable":
      return "Google не ответил. Повторите поиск через минуту.";
    default:
      return `Не удалось получить данные (код: ${code.slice(0, 40)}).`;
  }
}

/** Что подключение Google делает сегодня: честно, без обещаний про отчеты. */
export const GOOGLE_NOW = "Сейчас кабинет сохраняет доступ и ваш выбор сайта и ресурса. Показатели Search Console и GA4 в кабинете пока не выводятся.";

/** Итог отключения. false: у нас токены стерты, но Google отзыв не подтвердил. */
export const GOOGLE_REVOKE_OK = "Google отключен: токены стерты у нас, доступ отозван у Google.";
export const GOOGLE_REVOKE_UNCONFIRMED =
  "Токены стерты у нас, но Google не подтвердил отзыв доступа. Проверьте доступы в аккаунте Google и, если Echo AI там остался, уберите его вручную.";

/** Подсказка при отказе слияния аккаунтов (merge_needs_support): подключенный Google мешает слиянию. */
export const GOOGLE_MERGE_HINT = "Если в одном из аккаунтов подключен Google, сначала отключите его: Настройки, раздел Google.";

/** Как показать сайт Search Console: свойство домена и адрес-префикс называем по-разному, технический вид оставляем в подписи. */
export function gscLabel(siteUrl: string): { title: string; kind: string } {
  if (siteUrl.startsWith("sc-domain:")) return { title: siteUrl.slice("sc-domain:".length), kind: "Свойство домена: все поддомены и адреса" };
  return { title: siteUrl.replace(/^https?:\/\//, ""), kind: "Свойство с адресом" };
}
