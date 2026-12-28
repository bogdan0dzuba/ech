import type { BlogView, Connection, Me, PublishConnection, RepoAccess, WebmasterRights, WordPressAccess } from "./api/types";
import { google, googleAddAdvice, googleGrants, googleNotOfferedText, googleOffers, googleVisible, gscLabel } from "./google";
import { webmasterHostName } from "./domain/url";
import { accessLostText } from "./accessLink";
import { publishKind } from "./blogPlace";
import { BLOG_BLOCKED_NOTE, blogBlockedByDns } from "./dnsGuide";
import { LEAD_LOADING, type SetupLead, type SetupLeads } from "./setupLead";

/** unknown: сервер этого не сообщает. Такой шаг не считается ни сделанным, ни оставшимся. */
export type StepState = "done" | "todo" | "attention" | "unknown" | "skipped" | "not_offered";
export interface SetupStep {
  id: "login" | "site" | "metrika" | "webmaster" | "search_console" | "ga4" | "access" | "brief";
  title: string;
  state: StepState;
  /** По желанию: аналитика Яндекса и Google не условие начала работы, такой шаг не считается «осталось до запуска». */
  optional?: boolean;
  /** Что видит клиент под названием шага. */
  note: string;
  /** Шаг клиента сделан, но дальше ждем команду Echo AI (формат статьи репозитория сайта): статьи пока не выходят. */
  waitingUs?: boolean;
  /** Место для статей это раздел сайта, куда статьи ставит сам клиент: сами мы не публикуем (решение 94). */
  manual?: boolean;
  /** Подключение блога клиент передал помощнику (ИИ-агенту или разработчику), статьи пока не выходят: ждем его. */
  helper?: boolean;
  /** Шаг ведет «Настройка сайта»: куда идти вместо ручного выбора и нужен ли сейчас человек (Issue #1206). */
  lead?: SetupLead;
}

/**
 * К какой готовности относится шаг (решение 926): base нужен для всего (вход, сайт), analytics для чисел Яндекса и Google,
 * articles для статей (бриф и место публикации). Готовность аналитики не ждет статей: блог, который еще не подключен,
 * не держит ни подключение Яндекса и Google, ни «Нужно от вас» про них.
 */
export type ReadinessTrack = "base" | "analytics" | "articles";
export const TRACK: Record<SetupStep["id"], ReadinessTrack> = {
  login: "base",
  site: "base",
  metrika: "analytics",
  webmaster: "analytics",
  search_console: "analytics",
  ga4: "analytics",
  access: "articles",
  brief: "articles",
};

/** Готовность одним словом и фразой для клиента. ready: готово; waiting_us: от клиента ничего не нужно, ждет команду Echo AI. */
export interface Readiness {
  state: "ready" | "partial" | "todo" | "attention" | "unknown" | "skipped" | "waiting_us" | "waiting_helper" | "manual";
  text: string;
}

const titles = (xs: SetupStep[]) => xs.map((s) => s.title).join(", ");

/**
 * Две готовности (решение 926): «Аналитика» и «Публикация статей» считаются отдельно, ни одна не ждет другую.
 * Аналитика готова, когда подключены и Метрика, и Вебмастер (как этап «Аналитика подключена» в админке); любой
 * подключенный источник уже дает числа (partial). Статьи готовы, когда сделаны бриф и место публикации и публикуем мы;
 * раздел сайта, куда статьи ставит клиент, это manual («Ставите сами»), формат репозитория за нами это waiting_us.
 * Нет ответа сервера = unknown («нет данных»), а не «не готово».
 */
export function readiness(steps: SetupStep[]): { analytics: Readiness; articles: Readiness } {
  const site = steps.find((s) => s.id === "site");
  const noSite = !site || site.state !== "done";
  const an = steps.filter((s) => TRACK[s.id] === "analytics" && s.state !== "not_offered");
  const ar = steps.filter((s) => TRACK[s.id] === "articles");
  const of = (xs: SetupStep[], st: SetupStep["state"]) => xs.filter((s) => s.state === st);
  let analytics: Readiness;
  if (noSite) analytics = { state: "todo", text: "Сначала укажите сайт" };
  else if (of(an, "attention").length > 0) analytics = { state: "attention", text: `Нужно действие: ${titles(of(an, "attention"))}` };
  else {
    const done = of(an, "done");
    const yandexDone = ["metrika", "webmaster"].every((id) => done.some((s) => s.id === id));
    const rest = an.filter((s) => s.state === "todo");
    if (yandexDone) analytics = { state: "ready", text: `Подключена: ${titles(done)}` };
    else if (done.length > 0) analytics = { state: "partial", text: `Подключено: ${titles(done)}${rest.length > 0 ? `. Можно добавить: ${titles(rest)}` : ""}` };
    else if (rest.length > 0) analytics = { state: "todo", text: `Не подключена: ${titles(rest)}` };
    else if (of(an, "unknown").length > 0) analytics = { state: "unknown", text: `Нет данных: ${titles(of(an, "unknown"))}` };
    else analytics = { state: "skipped", text: "Пропущено: подключить можно позже" };
  }
  let articles: Readiness;
  const access = ar.find((s) => s.id === "access");
  if (noSite) articles = { state: "todo", text: "Сначала укажите сайт" };
  else if (of(ar, "attention").length > 0) articles = { state: "attention", text: `Нужно действие: ${titles(of(ar, "attention"))}` };
  else if (access?.state === "skipped") articles = { state: "skipped", text: `Статьи не будут выходить: пропущен шаг «${access.title}»` };
  else if (of(ar, "todo").length > 0) articles = { state: "todo", text: `Осталось: ${titles(of(ar, "todo"))}` };
  else if (of(ar, "unknown").length > 0) articles = { state: "unknown", text: `Нет данных: ${titles(of(ar, "unknown"))}` };
  else if (access?.waitingUs) articles = { state: "waiting_us", text: access.note };
  else if (access?.helper) articles = { state: "waiting_helper", text: access.note };
  // раздел сайта без нашей публикации: не «готова», статьи ставит клиент (решение 94, приемка PR 926, Д1)
  else if (access?.manual) articles = { state: "manual", text: "Ставите сами: статьи выходят в разделе сайта, сами мы их не публикуем" };
  else articles = { state: "ready", text: "Готова: бриф заполнен, место для статей подключено" };
  return { analytics, articles };
}

/**
 * Что клиенту сказать о правах на сайт Вебмастера, если последняя проверка или сбор их не подтвердили (Issue #454).
 * what: суть, ее же показывает шаг мастера; note: то же с действием для строки в «Подключениях» и «Обзоре».
 */
type Rights = WebmasterRights | "setup";
/** Права для показа. setup: их подтвердит идущая настройка, вторую просьбу рядом с ее карточкой не пишем. */
export function webmasterRights(site: Me["site"] | undefined): Rights | null {
  const rights = site?.webmaster_rights ?? null;
  return rights === "needs_confirm" && site?.webmaster_by_setup ? "setup" : rights;
}

export const WEBMASTER_RIGHTS: Record<Exclude<Rights, "ok">, { what: string; note: string }> = {
  needs_confirm: {
    what: "Нет доступа к данным сайта в Вебмастере: Яндекс не дал их прочитать",
    note: "Нет доступа к данным сайта в Вебмастере: Яндекс не дал их прочитать. Откройте шаг «Вебмастер», там написано, что сделать, и нажмите «Проверить права»",
  },
  host_missing: {
    what: "Этого сайта нет в Вебмастере: добавьте его и подтвердите права",
    note: "Этого сайта нет в Вебмастере: добавьте его и подтвердите права. Откройте шаг «Вебмастер»",
  },
  setup: {
    what: "Ждет код на сайте: права подтвердим сами, когда он появится",
    note: "Ждет код на сайте: он в «Подключениях», в карточке «Настройка сайта». Права подтвердим сами",
  },
  checking: {
    what: "Яндекс проверяет права на сайт, это обычно недолго",
    note: "Яндекс проверяет права на сайт, это обычно недолго. Потом нажмите «Проверить права»",
  },
  unavailable: {
    what: "Яндекс не ответил при проверке прав на сайт, мы проверим еще раз сами",
    note: "Яндекс не ответил при проверке прав на сайт, мы проверим еще раз сами. Можно и нажать «Проверить права» на шаге «Вебмастер»",
  },
};

/**
 * Сайт в Вебмастере подтвержден, а Яндекс не дает читать его данные (403): один вывод и шаги для новичка,
 * вместо двух противоречащих плашек. Причина не доказана (список сайтов тем же доступом читается, чтение одного сайта получает 403):
 * называем возможные и первым шагом даем переподключение. Логин не называем: подключенный Яндекс ID мог отличаться от того, под которым входят в кабинет.
 */
export function webmasterReadRefused(): { title: string; why: string; steps: string[] } {
  return {
    title: "Сайт подтвержден в Вебмастере, но Яндекс не дает нам читать его данные",
    why: "Точную причину Яндекс не называет. Возможные: доступ к Яндексу выдан не полностью или устарел, либо подключен не тот Яндекс ID, что указан владельцем сайта.",
    steps: [
      "Нажмите «Подключить Яндекс заново» ниже и разрешите все запрошенные права.",
      "В окне Яндекса выберите тот Яндекс ID, который указан владельцем сайта: в Вебмастере откройте сайт и раздел «Управление доступом». Если выберете другой Яндекс ID, выбор сайта в Вебмастере сбросится, выберите сайт на этом шаге заново; Метрика тоже будет читаться этим Яндекс ID, у него должен быть доступ к вашему счетчику. Поисковые запросы после этого мы прочитаем заново сами.",
      "Вернитесь сюда и нажмите «Проверить права»: кнопка проверит подтверждение сайта и прочитает сводку сайта у Яндекса, как начало ежедневного сбора. Остальные числа соберет ближайший сбор.",
    ],
  };
}

/** Шаг «Вебмастер» в «Обзоре»: сделан, только если права на сайт не опровергнуты. Нет данных о правах ничего не меняет. */
function webmasterStep(me: Me, base: Pick<SetupStep, "state" | "note">): Pick<SetupStep, "state" | "note"> {
  const rights = webmasterRights(me.site);
  if (base.state !== "done" || !rights || rights === "ok") return base;
  const note = WEBMASTER_RIGHTS[rights].note;
  if (rights === "checking" || rights === "setup") return { state: "todo", note };
  if (rights === "unavailable") return { state: "unknown", note };
  return { state: "attention", note };
}

/** Как назвать вошедшего: логин Яндекса, иначе почта, иначе имя. */
export function loginName(me: Me): string {
  return me.user.yandex_login ?? me.user.email ?? me.user.display_name;
}

/** Строка для вошедшего по почте, у которого нет подключения Метрики и Вебмастера. */
export const EMAIL_USER_YANDEX_HINT = "Чтобы подключить Метрику и Вебмастер, войдите в Яндекс ID на следующем шаге: тот аккаунт, где ваш счетчик Метрики.";
export function needsYandexHint(me: Me): boolean {
  return !me.user.yandex_linked && yandex(me)?.status !== "connected";
}

export function yandex(me: Me): Connection | undefined {
  return me.connections.find((c) => c.provider === "yandex");
}

const REASON_TEXT: Record<string, string> = {
  scopes_missing: "При подключении Яндекса выданы не все права. Подключите заново и разрешите доступ к Метрике и Вебмастеру.",
  refresh_rejected: "Доступ к Яндексу перестал работать: его отозвали в настройках Яндекс ID или истек срок. Подключите заново.",
  no_refresh_token: "Доступ к Яндексу перестал работать. Подключите заново.",
  api_rejected: "Метрика или Вебмастер не принимают доступ. Подключите заново тем Яндекс-аккаунтом, где ваш счетчик и сайт.",
};

/** Плашка «Подключить заново» (Issue #111): только когда сервер сказал «нужно действие». Писем клиенту не шлем. */
export function reconnectNotice(me: Me): { text: string; canReconnect: boolean; byLink?: boolean } | null {
  const ya = yandex(me);
  if (ya?.status !== "action_required") return null;
  const owner = me.membership_role === "owner";
  if (ya.delegated) return { text: accessLostText("Яндексу", owner), canReconnect: false, byLink: owner };
  const text = REASON_TEXT[ya.reason ?? ""] ?? "Доступ к Яндексу перестал работать. Подключите заново.";
  return { text: owner ? text : `${text} Подключить заново может владелец проекта.`, canReconnect: owner };
}

/** Ответ сервера о блоге на поддомене: loading и failed дают «нет данных», не «не подключено». */
export type BlogLoad = { status: "loading" } | { status: "failed" } | { status: "ready"; data: BlogView };

/**
 * Шаг «Доступ» у сайта не на WordPress: доступа в сайт нет, статьи выходят в блоге на поддомене, и состояние шага это состояние блога.
 * Нет ответа сервера (не запрашивали, грузится, сбой) = unknown: «нет данных», а не «не сделано».
 */
function blogStep(me: Me, blog: BlogLoad | undefined, skipped: ReadonlySet<string> | undefined): Pick<SetupStep, "state" | "note" | "manual" | "waitingUs"> {
  if (!me.site) return { state: "todo", note: "Сначала укажите сайт, потом подключите блог" };
  // Пропуск прячет «нет данных» и «ждет подтверждения» так же, как строка «Блог» на «Подключениях» (withSkip); проблему не прячет.
  const isSkipped = Boolean(skipped?.has("blog") || skipped?.has("access"));
  // Сначала ответ «где выходят статьи» (решение 768): без него поддомен не предлагаем.
  if (!me.site.blog_place) return isSkipped ? { state: "skipped", note: "Пропущено: блог не подключен, подключить можно позже" } : { state: "todo", note: "Подключите блог: кабинет сам найдет его на сайте, нажмите главную кнопку подключения" };
  if (me.site.blog_place === "path") return me.site.tilda_connected ? { state: "done", note: `Статьи в разделе ${me.site.blog_url ?? "сайта"}: на Тильде их ставим мы` } : { state: "done", manual: true, note: `Статьи в разделе ${me.site.blog_url ?? "сайта"}. Мы не публикуем сами: вы или помощник ставите страницу и вносите адрес` };
  const skippedStep = { state: "skipped" as const, note: "Пропущено, статьи без блога не выйдут: подключить можно позже" };
  if (blog?.status === "failed" && isSkipped) return skippedStep;
  if (!blog || blog.status !== "ready") return { state: "unknown", note: blog?.status === "loading" ? "Проверяем состояние блога" : "Нет данных о состоянии блога" };
  const v = blog.data;
  const blocked = blogBlockedByDns(v);
  if (blocked === "client") return { state: "attention", note: BLOG_BLOCKED_NOTE.client };
  if (blocked === "team") return { state: "done", waitingUs: true, note: BLOG_BLOCKED_NOTE.team };
  if (v.state === "ready") return { state: "done", note: v.host ? `Блог ${v.host}, домен подтвержден` : "Блог подключен, домен подтвержден" };
  if (v.state === "blocked") return { state: "attention", note: "Блог не запускается: нужно исправить записи домена или адрес сайта" };
  if (isSkipped) return skippedStep;
  if (v.state === "unverified") return { state: "todo", note: "Блог ждет подтверждения домена: добавьте запись и нажмите «Проверить запись»" };
  return { state: "todo", note: "Подключите блог: так будут выходить статьи (доступ в сайт не нужен)" };
}

const SKIPPED_PUBLISHING_WP: Pick<SetupStep, "state" | "note"> = { state: "skipped", note: "Пропущено, статьи на сайт не выйдут: подключить можно позже" };

/** Ответ сервера о доступе WordPress (GET /api/connections/wordpress): loading и failed дают «нет данных», не «не выдан». */
export type WordPressLoad = { status: "loading" } | { status: "failed" } | { status: "ready"; data: WordPressAccess };

/**
 * Шаг «Доступ» у сайта на WordPress (Issue #568): состояние по ответу сервера о пароле приложения, те же правила, что у строки
 * «Подключение блога» на «Подключениях» (connections.ts, accessState). Раньше шаг всегда был «нет данных», и «Обзор»
 * не говорил, что без доступа утвержденные статьи не выйдут. Нет ответа (не запрашивали, грузится, сбой) = unknown.
 */
function wordpressStep(wp: WordPressLoad | undefined, skipped: ReadonlySet<string> | undefined): Pick<SetupStep, "state" | "note"> {
  if (!wp || wp.status === "loading") return { state: "unknown", note: "Проверяем состояние доступа" };
  // Пропуск прячет «нет данных» так же, как строка «Подключений» (withSkip): одно утверждение на экране, а не четыре.
  if (wp.status === "failed") return skipped?.has("access") ? SKIPPED_PUBLISHING_WP : { state: "unknown", note: "Состояние доступа получить не удалось" };
  if (wp.data.status === "connected") return { state: "done", note: "Пароль приложения WordPress сохранен" };
  if (wp.data.status === "action_required") return { state: "attention", note: "Доступ к WordPress перестал работать: проверьте или выдайте заново. Пока он не работает, статьи на сайт не выйдут" };
  if (skipped?.has("access")) return SKIPPED_PUBLISHING_WP;
  return { state: "todo", note: "Пароль приложения WordPress не выдан: без него статьи на сайт не выйдут" };
}


/** Ответ сервера о доступе к репозиторию сайта (GET /api/repo-access): loading и failed дают «нет данных», не «не выдан». */
export type RepoLoad = { status: "loading" } | { status: "failed" } | { status: "ready"; data: RepoAccess };

const SKIPPED_PUBLISHING_REPO: Pick<SetupStep, "state" | "note"> = { state: "skipped", note: "Пропущено, статьи на сайт не выйдут: подключить можно позже" };

/**
 * Шаг «Доступ» у сайта из репозитория GitHub (решение 131): состояние по ответу сервера о токене, те же правила, что у строки
 * «Подключение блога» на «Подключениях» (решение 874). Нет ответа (не запрашивали, грузится, сбой) = unknown.
 */
function repoStep(repo: RepoLoad | undefined, skipped: ReadonlySet<string> | undefined): Pick<SetupStep, "state" | "note" | "waitingUs"> {
  if (!repo || repo.status === "loading") return { state: "unknown", note: "Проверяем состояние доступа" };
  if (repo.status === "failed") return skipped?.has("access") ? SKIPPED_PUBLISHING_REPO : { state: "unknown", note: "Состояние доступа получить не удалось" };
  const s = repo.data.status;
  if (s === "active") return { state: "done", note: "Блог подключен: статьи приходят в файлы сайта на GitHub" };
  if (s === "needs_action") return { state: "attention", note: "Подключение блога перестало работать: откройте «Подключение блога» и нажмите «Проверить подключение». Пока оно не работает, статьи на сайт не выйдут" };
  // Доступ выдан, дальше ждем нас (команда Echo AI подтверждает формат): шаг клиента сделан, но статьи пока не выходят, и это сказано в заметке
  if (s === "no_format") return { state: "done", waitingUs: true, note: "Доступ сохранен; формат статьи подтверждает команда Echo AI, до этого статьи не выходят" };
  if (skipped?.has("access")) return SKIPPED_PUBLISHING_REPO;
  return { state: "todo", note: "Блог не подключен: пока его не подключите, статьи на сайт сами не выйдут" };
}

/**
 * Шаги Search Console и GA4: по желанию, рядом с Вебмастером и Метрикой. Появляются, только если Google настроен на сервере или уже подключен.
 * GA4 необязателен (счетчик есть не у всех сайтов), право на него просится вместе с Search Console: его шаг есть, только когда ресурс GA4 уже выбран
 * (тогда видно, работает ли он) или когда сервер предлагает один GA4 без Search Console. Невыбранный GA4 не попадает ни в «осталось», ни в «Нужно от вас».
 */
function googleSteps(me: Me): SetupStep[] {
  if (!googleVisible(me)) return [];
  const g = google(me);
  const grants = googleGrants(g);
  const offers = googleOffers(me);
  const site = me.site;
  const make = (id: "search_console" | "ga4", title: string, right: boolean | null, offered: boolean, chosen: string | null | undefined, chosenNote: string): SetupStep => {
    const base = { id, title, optional: true as const };
    // Не предлагается и не выдано: действия по сервису нет, даже если у подключения «нужно действие».
    if (!offered && right !== true) return { ...base, state: "not_offered", note: googleNotOfferedText(id === "ga4" ? "ga4" : "gsc") };
    if (g?.status === "action_required" || g?.status === "error") return { ...base, state: "attention", note: "Нужно действие: проверьте подключение Google" };
    if (g?.status !== "connected") return { ...base, state: "todo", note: "Google не подключен" };
    if (right === false) return { ...base, state: "todo", note: `Доступ к этому сервису не выдан. ${googleAddAdvice(g, offers)}` };
    if (right === null) return { ...base, state: "unknown", note: "Нет данных о выданных правах" };
    if (!site) return { ...base, state: "todo", note: "Сначала укажите сайт" };
    if (chosen) return { ...base, state: "done", note: chosenNote };
    return { ...base, state: "todo", note: id === "search_console" && me.google_site_add ? "Закончите подключение в мастере" : "Выберите в мастере подключения" };
  };
  const steps = [make("search_console", "Google Search Console", grants.gsc, offers.gsc, site?.gsc_site_url, `Сайт ${site?.gsc_site_url ? gscLabel(site.gsc_site_url).title : ""}`)];
  if (site?.ga4_property_id || (offers.ga4 && !offers.gsc)) steps.push(make("ga4", "Google Analytics 4 (GA4)", grants.ga4, offers.ga4, site?.ga4_property_id, `Ресурс №${site?.ga4_property_id ?? ""}`));
  return steps;
}

export type PublishConnectionLoad = { status: "loading" } | { status: "failed" } | { status: "ready"; data: PublishConnection };

/**
 * Шаг места публикации по единому статусу сервера GET /api/publish-connection (приемка PR 926, С1): тот же источник, что у
 * экрана «Подключение блога», поэтому Главная не пишет «Готова», когда сервер говорит «настраивает команда» или «ошибка».
 * Локальные ответы (доступ WordPress, репозиторий, блог, раздел сайта) дают только текст шага, итог решает сервер:
 * error = нужно действие; team_pending и остановленный у нас публикатор = настраиваем мы; developer_pending = ждем помощника;
 * manual = ставите сами; action_required = не сделано; нет ответа = нет данных. Пропуск клиента сохраняется, кроме ошибки.
 */
export function applyPublishConnection(steps: SetupStep[], pc: PublishConnectionLoad | undefined): SetupStep[] {
  if (!pc || pc.status === "loading") return steps;
  return steps.map((s) => (s.id === "access" ? accessFromServer(s, pc) : s));
}

function accessFromServer(s: SetupStep, pc: Exclude<PublishConnectionLoad, { status: "loading" }>): SetupStep {
  const plain: SetupStep = { id: s.id, title: s.title, state: s.state, note: s.note, ...(s.optional ? { optional: true } : {}) };
  const keepSkip = s.state === "skipped";
  // свой ответ шага уже «нет данных» с причиной: его текст точнее общего
  if (pc.status === "failed") return keepSkip || s.state === "unknown" ? s : { ...plain, state: "unknown", note: "Нет данных: статус подключения блога не получен" };
  const d = pc.data;
  switch (d.state) {
    case "error":
      if (d.fix === "blog_dns") return { ...plain, state: "attention", note: BLOG_BLOCKED_NOTE.client };
      return { ...plain, state: "attention", note: "Публикация статей остановилась: откройте «Подключение блога», там написано, что исправить" };
    case "team_pending":
      if (d.reason === "blog_address") return { ...plain, state: "done", waitingUs: true, note: BLOG_BLOCKED_NOTE.team };
      if (d.reason === "format_pending" && d.format_wait === "article") return { ...plain, state: "attention", note: "Доступ сохранен; чтобы проверить адрес статей, на сайте нужна одна статья" };
      if (d.reason === "format_pending" && d.format_wait === "confirm") return { ...plain, state: "attention", note: "Доступ сохранен; формат статей подтверждает владелец кабинета на экране «Подключение блога»" };
      return {
        ...plain,
        state: "done",
        waitingUs: true,
        note: d.reason === "server_pending" ? "Доступ предоставлен; публикацию в Тильду включает команда Echo AI, до этого статьи не выходят" : "Доступ сохранен; формат статьи подтверждает команда Echo AI, до этого статьи не выходят",
      };
    case "developer_pending":
      return { ...plain, state: "done", helper: true, note: "Подключение передано помощнику: когда он закончит, нажмите «Проверить подключение» на экране «Подключение блога»" };
    case "manual":
      return keepSkip ? s : { ...plain, state: "done", manual: true, note: s.state === "done" ? s.note : "Статьи ставите вы: своего канала публикации для этого сайта у нас нет, подробнее на экране «Подключение блога»" };
    case "connected": {
      if (d.publisher === "hold") return { ...plain, state: "done", waitingUs: true, note: "Подключено, но публикация у нас приостановлена для проверки: от вас ничего не нужно, статьи подождут" };
      if (d.publisher === "off") return { ...plain, state: "done", waitingUs: true, note: "Подключено; автоматическую публикацию на нашей стороне еще не запустили: от вас ничего не нужно" };
      if (d.kind === "repo" && d.merge === "manual") return { ...plain, state: "done", note: "Подключено: статьи приходят запросом на слияние в репозиторий и выходят, когда вы его сливаете" };
      return { ...plain, state: "done", note: s.state === "done" && !s.manual && !s.waitingUs ? s.note : "Подключено: статьи публикуем мы" };
    }
    default:
      return keepSkip ? s : { ...plain, state: "todo", note: s.state === "todo" ? s.note : "Нужно ваше действие: откройте «Подключение блога»" };
  }
}

/** Шаги запуска по docs/CABINET.md, раздел 1. Состояние берется только из ответа сервера. */
export function computeSteps(me: Me, opts: { briefFilled: boolean | null; skipped?: ReadonlySet<string>; blog?: BlogLoad; wordpress?: WordPressLoad; repo?: RepoLoad; leads?: SetupLeads }): SetupStep[] {
  const ya = yandex(me);
  const yaOk = ya?.status === "connected";
  const yaBad = ya && (ya.status === "error" || ya.status === "action_required" || ya.status === "revoked");
  const site = me.site;
  const bySite = (ok: boolean, what: string): Pick<SetupStep, "state" | "note"> => {
    if (!yaOk) return { state: yaBad ? "attention" : "todo", note: ya?.status === "revoked" ? "Доступ к Яндексу отозван: подключите заново" : yaBad ? "Нужно действие: проверьте подключение Яндекса" : "Нужен доступ к Метрике и Вебмастеру: подключите Яндекс на экране «Подключения»" };
    return ok ? { state: "done", note: what } : { state: "todo", note: "Не выбрано" };
  };
  // Пропущенное клиентом не считается «не сделано» (Issue #437): так и показываем, подключить можно позже. Проблемное (отозван доступ) не прячем.
  const skipIfTodo = (id: string, s: Pick<SetupStep, "state" | "note">): Pick<SetupStep, "state" | "note"> =>
    opts.skipped?.has(id) && s.state === "todo" ? { state: "skipped", note: "Пропущено, можно подключить позже" } : s;
  // Настройка сайта сама ищет счетчик и подтверждает сайт: говорим ее словами, а не «Не выбрано». Ответ еще идет: нет данных.
  const led = (s: Pick<SetupStep, "state" | "note">, lead: SetupLead | "loading" | null | undefined): Pick<SetupStep, "state" | "note" | "lead"> =>
    !lead || s.state === "skipped" ? s : lead === "loading" ? { state: "unknown", note: LEAD_LOADING } : { state: "todo", note: lead.note, lead };
  // пропуск до и после: «нужно действие» настройка превращает в обычный шаг, а его можно отложить
  const skipLed = (id: "metrika" | "webmaster", s: Pick<SetupStep, "state" | "note">, lead: SetupLead | "loading" | null | undefined): Pick<SetupStep, "state" | "note" | "lead"> => {
    const v = led(skipIfTodo(id, s), lead);
    const kept = skipIfTodo(id, v);
    return kept.state === "skipped" ? kept : v;
  };
  return [
    { id: "login", title: me.user.yandex_login ? "Вход через Яндекс ID" : me.user.email ? "Вход по почте" : "Вход", state: "done", note: `Вы вошли как ${loginName(me)}` },
    { id: "site", title: "Сайт и движок", state: site ? "done" : "todo", note: site ? site.url : "Адрес сайта и на чем он сделан" },
    { id: "metrika", title: "Яндекс Метрика", optional: true, ...skipLed("metrika", bySite(Boolean(site?.metrika_counter_id), `Счетчик ${site?.metrika_counter_id ?? ""}`), opts.leads?.metrika) },
    { id: "webmaster", title: "Яндекс Вебмастер", optional: true, ...skipLed("webmaster", webmasterStep(me, bySite(Boolean(site?.webmaster_host_id), webmasterHostName(site?.webmaster_host_id) ?? "Сайт выбран")), opts.leads?.webmaster) },
    // Пропуск Google на экране «Подключения» один на два шага (карточка «google»).
    ...googleSteps(me).map((s) => ({ ...s, ...skipIfTodo("google", s) })),
    site && publishKind(site.engine, site.blog_place, site.repo_kept) === "repo"
      ? { id: "access", title: "Подключение блога", ...repoStep(opts.repo, opts.skipped) }
      : site && site.engine !== "wordpress"
      ? { id: "access", title: site.blog_place === "path" ? "Статьи в разделе сайта" : site.blog_place ? "Блог для публикации статей" : "Подключение блога", ...blogStep(me, opts.blog, opts.skipped) }
      : site
        ? { id: "access", title: "Подключение блога", ...wordpressStep(opts.wordpress, opts.skipped) }
        : { id: "access", title: "Подключение блога", state: "todo", note: "Сначала укажите сайт: от движка зависит, как будут выходить статьи" },
    {
      id: "brief",
      title: "Бриф о компании",
      state: opts.briefFilled === null ? "unknown" : opts.briefFilled ? "done" : "todo",
      note: opts.briefFilled === null ? "Нет данных" : opts.briefFilled ? "Заполнен" : "Расскажите о компании, услугах и тоне текстов",
    },
  ];
}
