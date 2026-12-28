import type { Connection, Me } from "./api/types";
import { accessLostText } from "./accessLink";
import { CONNECT_SUPERSEDED } from "./expectedSite";

/** Права на чтение, которые запрашивает сервер (app/echo_api/google_oauth.py). В Connection.scopes приходят полными адресами. */
export const GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly";
export const GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly";

/** Право добавить сайт в Search Console; чтение в него входит. Просим его только у кнопки с GOOGLE_ADD_NOTE. */
export const GSC_WRITE_SCOPE = "https://www.googleapis.com/auth/webmasters";

/** Стоит у каждой кнопки подключения, пока сервер сам добавляет сайт (`Me.google_site_add`): это и есть согласие. */
export const GOOGLE_ADD_NOTE =
  "Если этого сайта в вашем Search Console нет, мы сами добавим его и подтвердим, что он ваш: на WordPress поставим код подтверждения через плагин, на другом сайте дадим готовый код. Другие сайты и настройки не меняем. На странице Google поставьте все галочки, сами они не стоят.";

/** Просить ли право добавить сайт: сервер умеет, сайт задан, а в Search Console еще не выбран. */
export const asksAdd = (me: Pick<Me, "google_site_add" | "site">): boolean => me.google_site_add === true && !!me.site && !me.site.gsc_site_url;

/** Просим или уже имеем право добавить сайт: слов «только на чтение» рядом быть не должно (решение 1507). */
export const mayAdd = (me: Pick<Me, "google_site_add" | "site" | "connections">): boolean =>
  asksAdd(me) || me.connections.some((c) => c.provider === "google" && c.status !== "revoked" && c.scopes.includes(GSC_WRITE_SCOPE));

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

/** Какие сервисы Google сервер предлагает сейчас (настройка ECHO_GOOGLE_SCOPES). */
export interface GoogleOffers {
  gsc: boolean;
  ga4: boolean;
}
export const OFFERS_BOTH: GoogleOffers = { gsc: true, ga4: true };

/**
 * Что сервер предлагает. Нет поля (старый сервер) или пустой список (Google выключен или настройка недопустима): ничего не утверждаем и считаем,
 * что предлагаются оба сервиса, чтобы не написать клиенту «этого сервиса нет» без данных.
 */
export function googleOffers(me: Pick<Me, "google_offered">): GoogleOffers {
  const o = me.google_offered;
  if (!o || o.length === 0) return OFFERS_BOTH;
  return { gsc: o.includes("gsc"), ga4: o.includes("ga4") };
}

/**
 * Что считать доступным в текстах экрана: предлагаемое сейчас плюс уже выданное (решение 103, п. 2: клиент, раньше выдавший GA4,
 * после переключения сервера на `gsc` продолжает работать, GA4 читается до переподключения). «Не подключаем» говорим только про сервис,
 * который не предлагается И право на который не выдано.
 */
export function googleAvailable(me: Pick<Me, "google_offered" | "connections">): GoogleOffers {
  const offers = googleOffers(me);
  const g = me.connections.find((c) => c.provider === "google");
  if (g?.status !== "connected" && g?.status !== "action_required") return offers;
  const grants = googleGrants(g);
  return { gsc: offers.gsc || grants.gsc === true, ga4: offers.ga4 || grants.ga4 === true };
}

/** Название подключения на экране: GA4 называем, только если его предлагают, он выдан или выбран. */
export function googleTitle(me: Pick<Me, "google_offered" | "connections" | "site">): string {
  return showsGa4(me) ? "Google: Search Console и GA4" : "Google: Search Console";
}
export function showsGa4(me: Pick<Me, "google_offered" | "connections" | "site">): boolean {
  return googleAvailable(me).ga4 || Boolean(me.site?.ga4_property_id);
}

/** Сервис, который сервер сейчас не предлагает: не ошибка и не «нет данных», переподключаться ради него незачем. */
export function googleNotOfferedText(service: "gsc" | "ga4"): string {
  return service === "ga4"
    ? "GA4 сейчас не подключаем: для продвижения достаточно Search Console, Яндекс Вебмастера и Метрики."
    : "Пока подключаем только GA4, Search Console появится позже.";
}

/**
 * GA4: доступ на чтение просим вместе с Search Console при подключении Google (решение владельца 19.12: берем сразу все, что
 * нужно для работы; отдельного согласия больше нет). Подключаем только уже установленный счетчик клиента, новый не ставим и не
 * предлагаем (решение 802 в этой части остается). Тексты осторожные: юридических выводов и гарантий не даем.
 */
export const GA4_ABOUT =
  "GA4 (Google Analytics 4) это счетчик посещаемости Google, как Яндекс Метрика. Для продвижения он не обязателен: достаточно Search Console, Яндекс Вебмастера и Метрики. Доступ к нему мы просим вместе с Search Console и читаем, только если счетчик уже стоит на вашем сайте.";
export const GA4_WHY_NOT_ALL =
  "Подходит он не всем. Стандартный счетчик Google Analytics передает данные посетителей сайта в Google, за пределы России; для российских сайтов это может считаться трансграничной передачей персональных данных, у которой свои требования закона. Чаще GA4 нужен международным проектам.";
export const GA4_ONLY_EXISTING =
  "Мы подключаем только счетчик, который уже стоит на вашем сайте, и только читаем общую статистику. Ставить новый счетчик не предлагаем. Подходит ли он вашему сайту по закону, решаете вы; если сомневаетесь, сначала уточните у своего юриста.";
/** Строка GA4 в карточке Google, пока он не подключен: не ошибка и не «частично». */
export const GA4_NOT_CONNECTED = "GA4: не подключен (только если счетчик уже стоит на сайте)";

/** Какие права на чтение выданы. null: список прав не пришел, это «нет данных», а не «не выдано». */
export function googleGrants(c: Connection | undefined): { gsc: boolean | null; ga4: boolean | null } {
  if (!c || c.scopes.length === 0) return { gsc: null, ga4: null };
  return { gsc: c.scopes.includes(GSC_SCOPE), ga4: c.scopes.includes(GA4_SCOPE) };
}

const SERVICE_NAME = { gsc: "Search Console", ga4: "GA4" } as const;

/**
 * Выданные права, которые повторное подключение потеряет: новое согласие просит только предлагаемые сейчас права и заменяет права
 * подключения (решение 103, п. 2; google_oauth.start, include_granted_scopes=false). Выдан сервис, который сервер сейчас не предлагает:
 * после «подключите заново» его право пропадет и сбор по нему остановится (Issue #561). Нет данных о правах: пусто.
 */
export function googleReconnectLoses(c: Connection | undefined, offers: GoogleOffers): ("gsc" | "ga4")[] {
  const grants = googleGrants(c);
  const lost: ("gsc" | "ga4")[] = [];
  if (grants.gsc === true && !offers.gsc) lost.push("gsc");
  if (grants.ga4 === true && !offers.ga4) lost.push("ga4");
  return lost;
}

/** Ресурс GA4 работает, а новое согласие его не попросит: говорим об этом у каждой кнопки подключения (решение 1531). */
export const losesGa4 = (me: Me): boolean =>
  Boolean(me.site?.ga4_property_id) && googleActive(google(me)) && googleReconnectLoses(google(me), googleOffers(me)).includes("ga4");
export const GA4_LOST_NOTE = "Google Analytics (GA4) мы больше не подключаем: после нового подключения его числа перестанут обновляться.";

/**
 * Как добавить сервис, на который право не выдано (он предлагается сейчас). Без потерь: «подключите заново и отметьте право».
 * Если повторное подключение отнимет выданное, так не советуем, а говорим честно (Issue #561).
 * Новое согласие просит все предложенные права на чтение (решение владельца 19.12.2026), поэтому «отметьте оба права», когда предлагаются оба.
 */
export function googleAddAdvice(c: Connection | undefined, offers: GoogleOffers): string {
  const lost = googleReconnectLoses(c, offers);
  if (lost.length > 0) {
    const names = lost.map((x) => SERVICE_NAME[x]).join(" и ");
    return `Сейчас его можно подключить только вместо ${names}: после повторного подключения ${names} перестанет собираться.`;
  }
  return `Чтобы добавить его, подключите Google заново и ${offers.gsc && offers.ga4 ? "отметьте оба права" : "отметьте это право"}.`;
}

/**
 * Рабочее подключение, где выдан только GA4, а Search Console нет: честно говорим, что Search Console не подключен (он нужен для продвижения).
 * Совет «подключите заново» только когда недостающий сервис предлагается и переподключение не отнимает выданное: если сервер его не
 * предлагает, совета нет; если отнимает, говорим об этом (Issue #561).
 */
export function googlePartialText(c: Connection | undefined, offers: GoogleOffers = OFFERS_BOTH): string | null {
  if (c?.status !== "connected") return null;
  const { gsc, ga4 } = googleGrants(c);
  // Search Console без GA4 это полное подключение: счетчик GA4 есть не у всех сайтов, а галочку GA4 клиент мог снять в Google.
  if (gsc === true && ga4 === false) return null;
  if (gsc === false && ga4 === true) return offers.gsc ? `Выдан доступ только к GA4. Search Console не подключен. ${googleAddAdvice(c, offers)}` : null;
  return null;
}

/** Причина «нужно действие». Если сервер предлагает один сервис, называем только его и не просим «отметить оба права». */
export function googleReasonText(reason: string | null | undefined, offers: GoogleOffers = OFFERS_BOTH, advice = true): string {
  const text = reasonBase(reason, offers);
  return advice ? `${text.cause} ${text.advice}` : text.cause;
}

function reasonBase(reason: string | null | undefined, offers: GoogleOffers): { cause: string; advice: string } {
  const only = offers.gsc && !offers.ga4 ? "gsc" : offers.ga4 && !offers.gsc ? "ga4" : null;
  const name = only === "gsc" ? "Search Console" : "GA4";
  switch (reason) {
    case "scopes_missing":
      return only
        ? { cause: `Google не выдал право на чтение ${name} (или вы сняли его в аккаунте Google).`, advice: "Подключите заново и отметьте его." }
        : { cause: "Google не выдал права на чтение Search Console и GA4 (или вы сняли их в аккаунте Google).", advice: "Подключите заново и отметьте хотя бы одно из двух." };
    case "refresh_rejected":
      return { cause: "Доступ к Google перестал работать: его отозвали в аккаунте Google или истек срок.", advice: "Подключите заново." };
    case "no_refresh_token":
      return { cause: "Google выдал доступ без постоянного разрешения, он перестанет работать в течение часа.", advice: "Подключите заново и подтвердите доступ целиком." };
    case "api_rejected":
      return only
        ? { cause: `${name} не принимает доступ.`, advice: `Подключите заново тем аккаунтом Google, где ваш ${only === "gsc" ? "сайт" : "ресурс"}.` }
        : { cause: "Search Console или GA4 не принимают доступ.", advice: "Подключите заново тем аккаунтом Google, где ваш сайт и ресурс." };
    default:
      return { cause: "Доступ к Google перестал работать.", advice: "Подключите заново." };
  }
}

/** Плашка «нужно действие» для Google: отдельно от Яндекса, свои причины. Подключить заново может только владелец и только пока приложение Google настроено. */
export function googleReconnectNotice(me: Me): { text: string; canReconnect: boolean; byLink?: boolean } | null {
  const g = google(me);
  if (g?.status !== "action_required") return null;
  const owner = me.membership_role === "owner";
  const available = me.google_available === true;
  if (g.delegated) return { text: accessLostText("Google", owner, !owner || me.google_available !== false), canReconnect: false, byLink: owner && available };
  // Приложение Google на сервере выключено: «подключите заново» не пишем, иначе рядом «заново подключить нельзя».
  const text = googleReasonText(g.reason, googleAvailable(me), available);
  if (owner && !available) return { text: `${text} Сейчас подключение Google недоступно: заново подключить нельзя. Отключить Google можно в настройках.`, canReconnect: false };
  return { text: owner ? text : `${text} Подключить заново может владелец проекта.`, canReconnect: owner && available };
}

/** Что сказать клиенту, вернувшемуся из Google на /?connected=google. Решает состояние подключения на сервере, а не сам возврат. */
export function googleReturnNotice(me: Me): { ok: boolean; text: string } {
  const g = google(me);
  if (!g || g.status === "revoked" || g.status === "not_connected") return { ok: false, text: "Нет данных о подключении Google. Откройте настройки и проверьте его состояние." };
  const offers = googleAvailable(me);
  if (g.status !== "connected") return { ok: false, text: googleReasonText(g.reason, offers) };
  const part = googlePartialText(g, googleOffers(me)); // предлагаемое, а не доступное: совет «подключите заново» считается по тому, что просит новое согласие
  if (part) return { ok: true, text: `Google подключен частично. ${part} Сайт и ресурс можно выбрать в мастере подключения.` };
  // Ресурс GA4 выбран раньше, а доступ к GA4 в этот раз не выдан: числа GA4 не собираются, это и есть «частично».
  if (me.site?.ga4_property_id && googleGrants(g).ga4 === false && offers.ga4) {
    return { ok: true, text: "Google подключен частично. Ресурс GA4 у вас выбран, но доступ к GA4 в этот раз не выдан, поэтому числа GA4 не собираются. Подключите Google еще раз и отметьте доступ к GA4 или снимите выбор GA4 в мастере подключения." };
  }
  // Подходящее сервер выбирает сам сразу после подключения (решение 1322), поэтому называем, что именно берем. Просим
  // выбрать только то, чего нет: после переподключения прежний выбор остается (Issue #577).
  // Ресурс GA4 выбрать не зовем: счетчик GA4 есть не у всех сайтов, подходящий ресурс шаг Google выбирает сам.
  // Исключение: сервер предлагает только GA4, Search Console нет.
  const left = [offers.gsc && !me.site?.gsc_site_url ? "сайт Search Console" : null, !offers.gsc && offers.ga4 && !me.site?.ga4_property_id ? "ресурс GA4" : null].filter((x): x is string => x !== null);
  if (me.google_site_add && g.scopes.includes(GSC_WRITE_SCOPE) && offers.gsc && me.site && !me.site.gsc_site_url) return { ok: true, text: "Google подключен. Если этого сайта в вашем Search Console нет, мы его добавим: ход и что нужно от вас видно в карточке «Сайт в Google»." };
  if (left.length === 0) return { ok: true, text: me.site?.gsc_site_url || me.site?.ga4_property_id ? `Google подключен. Выбрано: ${[me.site.gsc_site_url && `Search Console ${gscLabel(me.site.gsc_site_url).title}`, me.site.ga4_property_id && `GA4 №${me.site.ga4_property_id}`].filter(Boolean).join(", ")}. Изменить выбор можно на шаге Google.` : "Google подключен." };
  return { ok: true, text: `Google подключен. Теперь выберите ${left.join(" и ")} в мастере подключения.` };
}

/** Возврат с подключения Google: ?connect_error=<код>&provider=google. Незнакомый код показываем как есть. */
const CONNECT_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Google. Это необязательно: работа идет и без него.",
  scopes_missing: "Google не выдал ни одного права на чтение: нужен хотя бы Search Console или GA4. Подключите еще раз и отметьте нужные права.",
  session_expired: "Время подключения вышло. Начните еще раз.",
  superseded: CONNECT_SUPERSEDED,
  gsc_unticked: "На странице Google не поставлена галочка Search Console, поэтому доступ оставили прежним. Нажмите «Подключить Google» еще раз и поставьте все галочки.",
  storage: "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже.",
  oauth_failed: "Подключение к Google не удалось. Повторите позже.",
};
export function googleConnectErrorText(code: string | null, offers: GoogleOffers = OFFERS_BOTH): string | null {
  if (!code) return null;
  if (code === "scopes_missing" && !(offers.gsc && offers.ga4)) {
    return `Google не выдал право на чтение ${offers.gsc ? "Search Console" : "GA4"}. Подключите еще раз и отметьте его.`;
  }
  return CONNECT_ERRORS[code] ?? `Не удалось подключить Google (код: ${code.slice(0, 40)}).`;
}

/** Код сбоя одного сервиса в ответе discover. app_unavailable это сбой нашего приложения Google: клиента переподключать не просим. */
export function googleSourceErrorText(code: string, c?: Connection, offers: GoogleOffers = OFFERS_BOTH): string {
  switch (code) {
    case "token_rejected":
      return "Google отклонил доступ. Подключите Google заново в «Подключениях».";
    case "scope_missing":
      return `Для этого сервиса не хватает права. ${googleAddAdvice(c, offers)}`;
    case "app_unavailable":
      return "Приложение Echo AI в Google сейчас недоступно. Это сбой на нашей стороне, подключать заново не нужно: повторите позже или напишите нам.";
    case "forbidden":
      return "Google не разрешил читать этот сервис с текущим доступом.";
    case "rate_limited":
      return "Google просит подождать: слишком много запросов. Повторите через несколько минут.";
    case "too_many":
      return "На этом аккаунте Google много ресурсов, проверить удалось не все, а среди проверенных подходящего нет. Попросите владельца открыть доступ аккаунту, где ресурсов меньше.";
    case "unavailable":
      return "Google не ответил. Повторите поиск через минуту.";
    default:
      return `Не удалось получить данные (код: ${code.slice(0, 40)}).`;
  }
}

/** Что подключение Google делает сегодня: честно, без обещаний про отчеты. */
export const GOOGLE_NOW = "Первые числа Search Console собираются сразу после выбора сайта, дальше раз в сутки, и выводятся в «Обзоре» и в «Аналитике» после подключения Google и выбора сайта. Позиции и трафик мы не обещаем: показываем то, что отдает Google, а где данных нет, так и пишем.";

/** Экран Google «приложение не проверено» (Issue #557): Google показывает его при чувствительном праве GA4
 * (`analytics.readonly`), пока приложение не прошло проверку прав (решение 108, Issue #359). Право Search Console
 * (`webmasters.readonly`) не чувствительное: если сервер предлагает только Search Console, экрана нет и пояснения тоже.
 * Показывается у каждой кнопки подключения, пока сервер предлагает GA4 (warnsUnverified): без него запроса GA4 нет.
 * Названия ссылок Google на этом экране не сверены живьем: называем только «Дополнительные настройки» и переход к Echo AI. */
export const warnsUnverified = (me: Pick<Me, "google_offered">): boolean => googleOffers(me).ga4;
export const GOOGLE_UNVERIFIED_ADD_NOTE =
  "Google может показать экран о том, что приложение не прошло проверку Google: наше приложение ее еще не прошло. Чтобы продолжить, нажмите на этом экране «Дополнительные настройки» и ссылку перехода к Echo AI. Отключить доступ можно в любой момент.";
export const GOOGLE_UNVERIFIED_NOTE =
  "С доступом к GA4 Google может показать экран о том, что приложение не прошло проверку Google: наше приложение ее еще не прошло. Чтобы продолжить, нажмите на этом экране «Дополнительные настройки» и ссылку перехода к Echo AI. Доступ только на чтение, отключить его можно в любой момент.";

/** Итог отключения. false: у нас токены стерты, но Google отзыв не подтвердил. */
export const GOOGLE_REVOKE_OK = "Google отключен: токены и данные Google стерты у нас, доступ отозван у Google.";
/** Что удалит «Отключить Google» (Issue #502): показывается на экране подтверждения. Яндекс и остальное не затрагиваются. */
export const GOOGLE_DISCONNECT_ERASES =
  "Мы сотрем у нас токены, выбор сайта Search Console и ресурса GA4 и собранные числа Google (Search Console и GA4, включая отметки «нет данных») и попросим Google отозвать доступ Echo AI. Если Google подключен и у другого вашего сайта, разрешение в аккаунте Google оставим, чтобы тот сайт не отключился. Если мы добавляли сайт в Search Console, он там останется, код подтверждения на сайте тоже. Данные Яндекса и других сайтов в вашем аккаунте не изменятся. Подключить Google заново можно в любой момент: сайт и ресурс нужно будет выбрать заново, числа соберутся после выбора.";
export const GOOGLE_REVOKE_UNCONFIRMED =
  "Токены стерты у нас, но Google не подтвердил отзыв доступа. Проверьте доступы в аккаунте Google и, если Echo AI там остался, уберите его вручную.";
/** Разрешение аккаунта Google может быть нужно другому сайту (google_shared): у Google мы его не отзывали. */
export const GOOGLE_REVOKE_SHARED =
  "Google отключен: токены и данные Google этого сайта стерты у нас. Разрешение для Echo AI в аккаунте Google мы оставили: оно общее для всех сайтов, подключенных этим аккаунтом, и без него другой ваш сайт мог бы отключиться. Убирайте его, только если Google больше не нужен ни одному вашему сайту.";

/** Отключение доступа, который дал клиент по ссылке: разрешение в его аккаунте Google общее для всех его сайтов, поэтому сами его не отзываем. */
export const GOOGLE_DISCONNECT_ERASES_LINK =
  "Мы сотрем у нас токены, выбор сайта Search Console и ресурса GA4 и собранные числа Google. Разрешение для Echo AI в аккаунте Google останется: его убирает тот, кто давал доступ. Если мы добавляли сайт в Search Console, он там останется, код подтверждения на сайте тоже. Чтобы подключить Google снова, отправьте клиенту новую ссылку.";
export const GOOGLE_REVOKE_LINK =
  "Google отключен: токены и данные Google стерты у нас. Разрешение для Echo AI в аккаунте Google убирает тот, кто давал доступ.";

/** Подсказка при отказе слияния аккаунтов (merge_needs_support): подключенный Google мешает слиянию. */
export const GOOGLE_MERGE_HINT = "Если в одном из аккаунтов подключен Google, сначала отключите его: Настройки, раздел Google.";

/** Как показать сайт Search Console: свойство домена и адрес-префикс называем по-разному, технический вид оставляем в подписи. */
export function gscLabel(siteUrl: string): { title: string; kind: string } {
  if (siteUrl.startsWith("sc-domain:")) return { title: siteUrl.slice("sc-domain:".length), kind: "Свойство домена: все поддомены и адреса" };
  return { title: siteUrl.replace(/^https?:\/\//, ""), kind: "Свойство с адресом" };
}
