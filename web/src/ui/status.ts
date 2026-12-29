import type { ArticleStatus, ArticleSummary, ConnectionStatus, IndexStop, PublishTarget, ReleaseStop } from "../api/types";
import { platformOf } from "../found";
import type { Tone } from "./kit";

export const CONNECTION_STATUS: Record<ConnectionStatus, { label: string; tone?: Tone }> = {
  not_connected: { label: "Не подключено" },
  connected: { label: "Подключено", tone: "ok" },
  action_required: { label: "Нужно действие", tone: "warn" },
  error: { label: "Ошибка подключения", tone: "crit" },
  revoked: { label: "Отозвано" },
};

export const ARTICLE_STATUS: Record<ArticleStatus, { label: string; tone?: Tone }> = {
  draft: { label: "Черновик" },
  in_review: { label: "Ждет вашего решения", tone: "warn" },
  approved: { label: "Утверждена", tone: "ok" },
  scheduled: { label: "В расписании", tone: "accent" },
  awaiting_merge: { label: "Ждет слияния", tone: "accent" },
  awaiting_page: { label: "Ждет открытия страницы", tone: "accent" },
  published: { label: "Опубликована", tone: "ok" },
  revision_requested: { label: "Отправлена на правки", tone: "accent" },
  rejected: { label: "Отклонена" },
  failed: { label: "Не удалось опубликовать", tone: "crit" },
  withdrawn: { label: "Снята с выпуска", tone: "warn" },
};

/** Утвержденная или запланированная статья, которой выйти некуда: площадки нет или доступ не работает (Issue #574). Нет данных о площадке: не блокируем. */
export const publishBlocked = (status: ArticleStatus, target: PublishTarget | null | undefined): boolean =>
  (status === "approved" || status === "scheduled") && target?.ready === false && target.reason !== "format_pending" && target.reason !== "server_pending" && target.reason !== "manual_section";

/** Статьи выходят в разделе сайта, куда их ставит сам клиент (решение 768, решение 94): не блок доступа, а ручная публикация. */
export const manualSection = (status: ArticleStatus, target: PublishTarget | null | undefined): boolean =>
  (status === "approved" || status === "scheduled") && target?.reason === "manual_section";

/** Доступ к репозиторию есть, а формат статьи еще не подтвержден: чей ход, говорит «Подключение блога» (решение 131; №1206, замечание 48). */
export const formatPending = (status: ArticleStatus, target: PublishTarget | null | undefined): boolean =>
  (status === "approved" || status === "scheduled") && target?.reason === "format_pending";

/** Тильда подключена, а подключение на сервере еще настраиваем мы (решение 813): ждем мы, клиенту делать нечего, доступ просить не надо. */
export const serverPending = (status: ArticleStatus, target: PublishTarget | null | undefined): boolean =>
  (status === "approved" || status === "scheduled") && target?.reason === "server_pending";

/** Ждет решения владельца. Статья, которую примут автоматически, решения не ждет: до выхода остаются правки и отклонение. */
export const needsDecision = (a: Pick<ArticleSummary, "status" | "auto_accept">): boolean => a.status === "in_review" && !a.auto_accept;
export const AUTO_ACCEPT_BADGE: { label: string; tone?: Tone } = { label: "Решение не нужно", tone: "accent" };

/** Статус для вопросов о выходе: принятая автоматически статья выйдет так же, как утвержденная. */
export const releaseStatus = (a: Pick<ArticleSummary, "status" | "auto_accept">): ArticleStatus => (a.auto_accept ? "approved" : a.status);

/** Бейдж статьи в работе: у автоматически принимаемой решение не нужно, но препятствие для выхода не прячем. */
export function workBadge(a: ArticleSummary): { label: string; tone?: Tone } {
  // подпись рядом (articleSiteNote) говорит то же: слитый или неизвестный запрос слияния уже не ждет (#764)
  if (a.status === "awaiting_merge" && a.site_state?.kind === "awaiting") {
    if (a.site_state.held) return { label: "Ждет выпуска", tone: "accent" };
    if (a.site_state.merged === true) return { label: "Ждет выкладки сайта", tone: "accent" };
    if (a.site_state.merged !== false) return { label: "Проверьте запрос", tone: "warn" };
  }
  const badge = articleBadge(releaseStatus(a), a.publish_target);
  return a.auto_accept && badge === ARTICLE_STATUS.approved ? AUTO_ACCEPT_BADGE : badge;
}

/** Бейдж статуса: «В расписании» не показываем статье, которая никуда не выйдет. */
export function articleBadge(status: ArticleStatus, target: PublishTarget | null | undefined): { label: string; tone?: Tone } {
  if (formatPending(status, target)) return { label: "Ждет настройки формата", tone: "accent" };
  if (serverPending(status, target)) return { label: "Ждет настройки Echo AI", tone: "accent" };
  if (manualSection(status, target)) return { label: "Поставьте на сайт", tone: "accent" };
  return publishBlocked(status, target) ? { label: "Ждет подключения блога", tone: "warn" } : ARTICLE_STATUS[status];
}

/** Сайт на адресе платформы (client.tilda.ws, name.github.io): своего домена нет, блог на поддомене подключить нельзя (№1206). */
export const noSubdomain = (target: PublishTarget, siteUrl?: string | null): boolean => target.kind === "blog" && target.reason === "no_access" && Boolean(siteUrl && platformOf(siteUrl));
export const NO_SUBDOMAIN_NOTE = "Блог не подключен: у сайта нет своего домена, поэтому поддомен для статей завести нельзя. Способы для такого сайта на экране «Подключение блога».";

/** Почему статья не выйдет и что сделать. Без обещаний сверх известного: пауза и другие условия публикатора здесь не видны. */
export function publishBlockText(target: PublishTarget, siteUrl?: string | null): string {
  if (noSubdomain(target, siteUrl)) return `Статья готова, но не выйдет. ${NO_SUBDOMAIN_NOTE}`;
  if (target.kind === "tilda") {
    if (target.reason === "server_pending") return "Подключение к блогу на Тильде мы еще настраиваем. От вас ничего не нужно, ставить статью самим не надо: она выйдет, когда мы закончим настройку.";
    if (target.reason === "place_conflict") return "Статья готова, но не выйдет: вы ответили, что статьи выходят не в разделе вашего сайта, а подключение к блогу на Тильде включено. Мы ждем: поменяйте ответ на «В разделе моего сайта» на экране «Подключение блога» (раздел «Другие способы и настройки») или напишите нам, и мы отключим Тильду.";
    if (target.reason === "engine_changed") return "Статья готова, но не выйдет: движок сайта изменился, а подключение к блогу на Тильде осталось. Проверьте движок на шаге «Сайт»; если сайт теперь не на Тильде, напишите нам, и мы отключим подключение.";
    if (target.reason === "needs_attention") return "Статья готова, но не выйдет: у вас одновременно доступ к репозиторию сайта и подключение к блогу на Тильде. Напишите нам, какой способ оставить: мы отключим лишний.";
  }
  if (target.reason === "place_conflict") return "Статья готова, но не выйдет: " + (target.kind === "repo" ? "вы ответили, что статьи выходят на поддомене, а доступ к репозиторию сайта еще подключен. Мы ждем: отключите доступ к репозиторию на экране «Подключение блога» или поменяйте ответ на «В разделе моего сайта»." : "вы ответили, что статьи выходят в разделе сайта, а блог на поддомене еще включен. Чтобы не было двух одинаковых статей, мы ждем: выключите блог в его карточке на экране «Подключение блога» или поменяйте ответ.");
  if (target.kind === "repo") {
    return target.reason === "needs_attention"
      ? "Статья готова, но не выйдет, пока не заработает доступ к репозиторию сайта: он перестал работать или выдан для другого адреса. Откройте «Подключение блога» и нажмите «Проверить подключение»: после этого статья встанет в очередь публикации."
      : "Статья готова, но не выйдет, пока нет доступа к репозиторию сайта. Подключите его на экране «Подключение блога», и статья встанет в очередь публикации.";
  }
  if (target.reason === "place_unknown") return "Статья готова, но не выйдет, пока блог не подключен. Откройте «Подключение блога» и нажмите главную кнопку подключения.";
  if (target.reason === "needs_attention") return "Статья готова, но не выйдет, пока не заработает подключение блога: проверка доступа WordPress не прошла или он выдан для другого адреса. Обновите доступ на экране «Подключение блога», и статья встанет в очередь публикации.";
  if (target.reason === "engine_unknown") return "Статья готова, но не выйдет: у сайта не определен движок, а доступ WordPress подключен. Укажите на шаге «Сайт», что сайт на WordPress. Доступ отключать не нужно.";
  if (target.reason === "engine_changed") return "Статья готова, но не выйдет: движок сайта изменился, а доступ WordPress остался прежним. Проверьте движок на шаге «Сайт»; если сайт теперь не на WordPress, отключите прежний доступ и подключите блог на экране «Подключение блога».";
  if (target.kind === "blog") return "Статья готова, но не выйдет, пока не подключен блог на поддомене: на ваш сайт мы публиковать не можем. Подключите блог, и статья встанет в очередь публикации.";
  return "Статья готова, но не выйдет, пока блог не подключен. Выдайте доступ WordPress на экране «Подключение блога», и статья встанет в очередь публикации.";
}

/** Почему готовые статьи не выходят: одна фраза для списка и карточки. */
export const RELEASE_STOP_NOTE: Record<ReleaseStop, string> = {
  held: "Работа по сайту остановлена, поэтому статьи не выходят.",
  paused: "Выпуск статей на паузе. Готовые статьи выйдут, когда ее снимут.",
  place: "Статьи начнут выходить, когда сайт будет подключен.",
  setup: "Статьи начнут выходить, когда мы закончим подключение сайта. От вас ничего не нужно.",
  index: "Новые статьи пока не выходят: Google взял в поиск мало страниц или последних статей сайта, или свежих данных об этом нет.",
  publisher: "Выпуск статей сейчас остановлен на нашей стороне. Готовые статьи подождут, от вас ничего не нужно.",
  merge: "Статьи на сайт сами не выходят: каждая приходит запросом в GitHub, и принять его должен владелец сайта.",
};
const INDEX_WHY: Record<IndexStop["why"], string> = {
  share: "по нашим проверкам Google взял в поиск мало страниц сайта",
  recent: "по нашим проверкам Google не взял в поиск многие из последних статей",
  both: "по нашим проверкам Google взял в поиск мало страниц сайта и не взял многие из последних статей",
  low: "по нашим проверкам Google взял в поиск мало страниц сайта",
  unchecked: "еще не все страницы сайта проверены в Google",
  stale: "нет свежей проверки страниц сайта в Google",
  no_data: "страницы сайта еще не проверены в Google",
};
const INDEX_UNTIL: Record<IndexStop["why"], string> = {
  share: "Google не возьмет больше страниц", low: "Google не возьмет больше страниц",
  recent: "Google не возьмет больше последних статей", both: "Google не возьмет больше страниц и последних статей",
  unchecked: "проверка не покажет, что страниц в поиске достаточно", stale: "проверка не покажет, что страниц в поиске достаточно", no_data: "проверка не покажет, что страниц в поиске достаточно",
};
/**
 * Фраза об остановке: причина, что дальше и день следующей проверки, если он известен. one: речь об одной статье (карточка).
 * «Действует, пока»: выпуск могут держать сразу несколько запретов, поэтому «снимется, когда» обещать нельзя.
 */
export function releaseStopText(stopped: ReleaseStop, index: IndexStop | null | undefined, fmt: (iso: string) => string, one = false): string {
  if (stopped !== "index" || !index || !INDEX_WHY[index.why]) return RELEASE_STOP_NOTE[stopped];
  const lead = `${one ? "Статья готова, но ее выпуск приостановлен" : "Выпуск новых статей приостановлен"}: ${INDEX_WHY[index.why]}.`;
  if (!index.checking) {
    return `${lead} ${index.needs_google ? "Новой проверки не будет, пока в «Подключениях» нет доступа к Google и выбранного сайта."
      : index.starts_itself ? "Проверка страниц включится сама в ближайшие сутки, тогда решим заново." : "Проверка страниц сейчас выключена, без нее ограничение не снимется. Возобновить выпуск может владелец проекта."}`;
  }
  return `${lead} Проверяем раз в день${index.next_check ? `, следующая проверка ${fmt(index.next_check)}` : ""}. Ограничение действует, пока ${INDEX_UNTIL[index.why]}.${index.then_merge ? " Потом каждую статью еще нужно будет принять в GitHub." : ""}`;
}
/** Где точная причина и что с ней сделать. null: идти некуда, все сказано фразой. */
export const releaseStopLink = (stopped: ReleaseStop, team: boolean): string | null =>
  stopped === "merge" ? "/connect?step=access" : stopped === "index" ? (team ? "/analytics?tab=pages#team-tools" : "/analytics?tab=pages") : null;
/** Перед первой статьей система ждет числа сайта для исходного среза, до 26 часов (решение 1313). Срок не обещаем точно. */
export const NUMBERS_WAIT_SHORT = "ждем числа сайта";
export const NUMBERS_WAIT_NOTE = "Перед первой статьей собираем числа сайта, чтобы потом сравнить «до и после». Обычно это не дольше суток, потом статьи пойдут по очереди. Сейчас от вас ничего не нужно.";

/** Куда вести кнопку под плашкой: при неопределенном движке на шаг «Сайт», иначе на шаг «Доступ». */
export const publishBlockLink = (target: PublishTarget): string => (target.reason === "engine_unknown" || target.reason === "engine_changed" ? "/connect?step=site" : "/connect?step=access");

/**
 * Честная подпись даты статьи (A-UI-01, Issue 379): «Выйдет» только для утвержденной
 * и запланированной статьи при рабочей площадке (Issue #574); для остальных дата плановая, у отклоненной даты нет.
 * Возвращает null, если подписывать нечем (тогда показывают «Обновлена»).
 */
export function articleDateCaption(status: ArticleStatus, publishAt: string | null, fmt: (iso: string) => string, target?: PublishTarget | null, waitsNumbers = false, stopped?: ReleaseStop | null): string | null {
  if (serverPending(status, target)) return "Выйдет после того, как команда Echo AI настроит подключение к блогу на Тильде";
  if (formatPending(status, target)) return "Выйдет после подтверждения формата статьи";
  if (publishBlocked(status, target)) return "Не выйдет, пока не подключен блог";
  const ready = status === "approved" || status === "scheduled";
  if (ready && stopped === "index") return "Готова, выпуск приостановлен";
  if (ready && stopped && stopped !== "merge") return "Готова, ждет выпуска";
  if (waitsNumbers) return stopped === "merge" ? "Готова, ждет чисел сайта" : "Выйдет, когда соберем числа сайта";
  if (!publishAt || status === "rejected") return null;
  if (status === "published") return `Опубликована: ${fmt(publishAt)}`;
  if (ready && stopped === "merge") return `Придет запросом в GitHub: ${fmt(publishAt)}`;
  if (ready) return `Выйдет: ${fmt(publishAt)}`;
  return `План: ${fmt(publishAt)}`;
}
