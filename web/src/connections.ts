// Модель экрана «Подключения» (Issue #437, решение 101): состояние каждого сервиса и пометка «пропущено».
// Чистые функции без экрана, чтобы каждый случай проверялся тестом. Состояние берется только из ответов сервера;
// пометка «пропущено» это выбор клиента, она хранится в браузере и никогда не выдается за факт подключения.
// Правило честности: нет данных = «нет данных», а не «не подключено» и не ноль.
import { useMemo, useSyncExternalStore } from "react";
import type { BlogView, Me, WordPressAccess } from "./api/types";
import { google, googleAvailable, googleGrants, googleOffers, googleVisible, googleNotOfferedText, googlePartialText, gscLabel } from "./google";
import { yandex } from "./setup";
import { webmasterHostName } from "./domain/url";

/** Сервисы экрана. Google (Search Console и GA4, Issue #333) есть, только если сервер его настроил или у клиента уже есть подключение. */
export type ServiceId = "site" | "metrika" | "webmaster" | "google" | "access" | "blog";

/**
 * connected: подключено. in_progress: начато, не закончено (Яндекс подключен, счетчик не выбран; домен блога ждет проверки).
 * not_connected: не подключено. skipped: клиент отложил. action_required: нужно действие клиента (доступ отозван или перестал работать).
 * error: ошибка подключения, которую сервер назвал ошибкой. no_data: сервер этого не сообщает. loading: ответ еще идет.
 */
export type ConnState = "connected" | "in_progress" | "not_connected" | "skipped" | "action_required" | "error" | "no_data" | "loading";

export const STATE_LABEL: Record<ConnState, { label: string; tone?: "ok" | "warn" | "crit" | "accent" }> = {
  connected: { label: "Подключено", tone: "ok" },
  in_progress: { label: "В процессе", tone: "accent" },
  not_connected: { label: "Не подключено" },
  skipped: { label: "Пропущено" },
  action_required: { label: "Нужно действие", tone: "warn" },
  error: { label: "Ошибка", tone: "crit" },
  no_data: { label: "Нет данных" },
  loading: { label: "Загружаем" },
};

/** Сайт нужен всем остальным, поэтому сам он не пропускается. */
export const SKIPPABLE: readonly ServiceId[] = ["metrika", "webmaster", "google", "access", "blog"];

// ---- пометка «пропущено»: в браузере, на клиента ----

const EVENT = "echo:skipped-changed";
const keyOf = (clientId: string) => `echo.connections.skipped.v1:${clientId}`;
const isService = (x: unknown): x is ServiceId => typeof x === "string" && SKIPPABLE.includes(x as ServiceId);

function readRaw(clientId: string): string {
  try {
    return window.localStorage.getItem(keyOf(clientId)) ?? "";
  } catch {
    return ""; // хранилище закрыто (приватный режим): пометок нет, ничего не ломается
  }
}

export function parseSkipped(raw: string): Set<ServiceId> {
  try {
    const v: unknown = JSON.parse(raw || "[]");
    return new Set(Array.isArray(v) ? v.filter(isService) : []);
  } catch {
    return new Set();
  }
}

export function readSkipped(clientId: string): Set<ServiceId> {
  return parseSkipped(readRaw(clientId));
}

/** Поставить или снять пометку. Возвращает false, если браузер не дал сохранить: тогда экран честно говорит об этом. */
export function setSkipped(clientId: string, id: ServiceId, skipped: boolean): boolean {
  if (!isService(id)) return false;
  const now = readSkipped(clientId);
  if (skipped) now.add(id);
  else now.delete(id);
  try {
    window.localStorage.setItem(keyOf(clientId), JSON.stringify([...now]));
  } catch {
    return false;
  }
  window.dispatchEvent(new Event(EVENT));
  return true;
}

function subscribe(cb: () => void) {
  window.addEventListener(EVENT, cb);
  window.addEventListener("storage", cb); // другая вкладка того же браузера
  return () => {
    window.removeEventListener(EVENT, cb);
    window.removeEventListener("storage", cb);
  };
}

/** Пометки «пропущено» для клиента; экраны обновляются сразу, как только пометку поставили или сняли. */
export function useSkipped(clientId: string): ReadonlySet<ServiceId> {
  const raw = useSyncExternalStore(
    subscribe,
    () => readRaw(clientId),
    () => "",
  );
  return useMemo(() => parseSkipped(raw), [raw]);
}

// ---- состояние сервисов ----

export type Loadable<T> = { status: "loading" } | { status: "failed" } | { status: "ready"; data: T };

/** Ответы сервера, которых нет в /api/me: доступ WordPress и блог на поддомене. Без них эти сервисы «загружаем» или «нет данных». */
export interface Extras {
  wordpress?: Loadable<WordPressAccess>;
  blog?: Loadable<BlogView>;
}

export interface ServiceView {
  id: ServiceId;
  title: string;
  /** Что это дает клиенту, одной строкой. */
  about: string;
  state: ConnState;
  /** Что известно сейчас: «Счетчик 123», «Яндекс подключен, выберите счетчик». */
  note: string;
  /** Без адреса сайта подключить нельзя: карточка предлагает ввести его на месте, а не блокирует экран. */
  needsSite: boolean;
  skippable: boolean;
  /** Есть что отключить на нашей стороне (выбранный счетчик или сайт Вебмастера). */
  canDisconnect: boolean;
}

/** Сервис через Яндекс (Метрика, Вебмастер): выбран ли счетчик или сайт и работает ли доступ к Яндексу. */
function viaYandex(me: Me, picked: boolean): { state: ConnState; note: string } {
  const ya = yandex(me);
  const st = ya?.status;
  if (st === "action_required") return { state: "action_required", note: "Доступ к Яндексу перестал работать: подключите Яндекс заново" };
  if (st === "revoked") return { state: "action_required", note: "Доступ к Яндексу отозван: подключите Яндекс заново" };
  if (st === "error") return { state: "error", note: "Ошибка подключения Яндекса: попробуйте подключить заново" };
  if (st === "connected") {
    if (picked) return { state: "connected", note: "" };
    return { state: "in_progress", note: me.site ? "Яндекс подключен, осталось выбрать" : "Яндекс подключен, осталось указать сайт и выбрать" };
  }
  return { state: "not_connected", note: me.site ? "Нужен доступ к Яндексу: подключите Яндекс ID" : "Нужны доступ к Яндексу и адрес сайта" };
}

/** Клиент отложил сервис: так показываем только то, что еще не подключено (подключенное и проблемное не прячем). */
function withSkip(id: ServiceId, v: { state: ConnState; note: string }, skipped: ReadonlySet<ServiceId>) {
  if (skipped.has(id) && (v.state === "not_connected" || v.state === "no_data" || v.state === "in_progress")) {
    return { state: "skipped" as const, note: "Пропущено, можно подключить позже" };
  }
  return v;
}

export function serviceViews(me: Me, skipped: ReadonlySet<ServiceId>, extras: Extras = {}): ServiceView[] {
  const site = me.site;
  const out: ServiceView[] = [];

  out.push({
    id: "site",
    title: "Сайт и движок",
    about: "Адрес сайта и на чем он сделан. От него зависят остальные подключения.",
    state: site ? "connected" : "not_connected",
    note: site ? site.url : "Адрес сайта не указан",
    needsSite: false,
    skippable: false,
    canDisconnect: false,
  });

  const metrika = viaYandex(me, Boolean(site?.metrika_counter_id));
  const mk = withSkip("metrika", { state: metrika.state, note: metrika.note || `Счетчик ${site?.metrika_counter_id}` }, skipped);
  out.push({
    id: "metrika",
    title: "Яндекс Метрика",
    about: "Посещаемость и заявки. Доступ только на чтение.",
    ...mk,
    needsSite: !site,
    skippable: true,
    canDisconnect: Boolean(site?.metrika_counter_id),
  });

  const webmaster = viaYandex(me, Boolean(site?.webmaster_host_id));
  const wk = withSkip("webmaster", { state: webmaster.state, note: webmaster.note || webmasterHostName(site?.webmaster_host_id) || "Сайт выбран" }, skipped);
  out.push({
    id: "webmaster",
    title: "Яндекс Вебмастер",
    about: "Индексация и ошибки сайта. Доступ только на чтение.",
    ...wk,
    needsSite: !site,
    skippable: true,
    canDisconnect: Boolean(site?.webmaster_host_id),
  });

  if (googleVisible(me)) {
    out.push({
      id: "google",
      title: "Google: Search Console и GA4",
      about: "Показатели поиска и посещаемости из Google: числа Search Console и GA4 собираются раз в сутки и выводятся в «Здоровье сайта» после подключения Google и выбора сайта и ресурса; позиции и трафик мы не обещаем. Доступ только на чтение, по желанию. Это не вход в кабинет через Google.",
      ...withSkip("google", googleState(me), skipped),
      needsSite: !site,
      skippable: true,
      canDisconnect: false, // отключение Google в «Настройках», карточка Google
    });
  }

  out.push({
    id: "access",
    title: "Доступ к сайту для публикации",
    about: "Чтобы публиковать утвержденные вами статьи, нам нужен ограниченный доступ к блогу сайта.",
    ...withSkip("access", accessState(me, extras.wordpress), skipped),
    needsSite: !site,
    skippable: true,
    canDisconnect: false,
  });

  // Блог на поддомене: для сайтов, куда мы не публикуем по API. У WordPress этого сервиса нет, как и в «Настройках».
  if (!site || site.engine !== "wordpress") {
    out.push({
      id: "blog",
      title: "Блог на поддомене",
      about: "Для сайтов на Тильде, Битриксе и других: блог на отдельном имени вашего домена.",
      ...withSkip("blog", blogState(me, extras.blog), skipped),
      needsSite: !site,
      skippable: true,
      canDisconnect: false,
    });
  }
  return out;
}

/** Google по ответу сервера: подключение (`me.connections`) и выбранные сайт Search Console и ресурс GA4 (`me.site`). */
function googleState(me: Me): { state: ConnState; note: string } {
  const g = google(me);
  const st = g?.status;
  // Приложение Google на сервере выключено: кнопки «подключить» нет, говорим прямо (отключить можно в настройках).
  if (st === "action_required") return { state: "action_required", note: me.google_available ? "Доступ к Google перестал работать: подключите Google заново" : "Доступ к Google перестал работать, а подключение сейчас недоступно: отключить Google можно в настройках" };
  if (st === "error") return { state: "error", note: "Ошибка подключения Google: попробуйте подключить заново" };
  if (st !== "connected") return { state: "not_connected", note: me.google_available ? "Google не подключен" : "Подключение Google сейчас недоступно" };
  const site = me.site;
  // Что предлагается плюс уже выданное: клиент с GA4 при настройке `gsc` продолжает работать (решение 103, п. 2).
  const offers = googleAvailable(me);
  const partial = googlePartialText(g, googleOffers(me));
  const { gsc, ga4 } = googleGrants(g);
  // Выбор считается, только если право не снято: после переподключения с меньшим набором прав прежний выбор остается в базе, но данные по нему не собираются.
  const chosen: string[] = [];
  const stale: string[] = [];
  // Сервис без права, но с сохраненным выбором: переподключиться просим только если сервер его предлагает, иначе как «Обзор» (setup.ts).
  const asked = googleOffers(me);
  let reconnect = 0;
  const addStale = (text: string, service: "gsc" | "ga4") => {
    if (asked[service]) {
      reconnect += 1;
      stale.push(`${text} выбран, но доступ не выдан`);
    } else {
      stale.push(`${text} выбран, но доступ не выдан. ${googleNotOfferedText(service).replace(/\.$/, "")}`);
    }
  };
  if (site?.gsc_site_url) {
    const text = `Search Console: сайт ${gscLabel(site.gsc_site_url).title}`;
    if (gsc === false) addStale(text, "gsc");
    else chosen.push(text);
  }
  if (site?.ga4_property_id) {
    const text = `GA4: ресурс №${site.ga4_property_id}`;
    if (ga4 === false) addStale(text, "ga4");
    else chosen.push(text);
  }
  // Выбрана только половина, а право на вторую выдано (offers уже включает выданное, решение 103, п. 2): второй сервис по желанию, но действие видно.
  // Призыв только владельцу и без имени кнопки: заметка видна и на главной, где кнопок карточки нет.
  const owner = me.membership_role === "owner";
  const hint = (what: string) => (owner ? `${what}, выбрать можно в «Подключениях», шаг Google` : what);
  const missing: string[] = [];
  if (site?.gsc_site_url && !site.ga4_property_id && offers.ga4 && ga4 === true) missing.push(hint("GA4: ресурс не выбран"));
  if (site?.ga4_property_id && !site.gsc_site_url && offers.gsc && gsc === true) missing.push(hint("Search Console: сайт не выбран"));
  if (chosen.length > 0) return { state: "connected", note: [chosen.join("; "), ...missing, ...stale, partial].filter(Boolean).join(". ") };
  // Выбирать осталось только то, что сервер предлагает: «ресурс GA4» при Search Console без GA4 не зовем.
  const what = offers.gsc && offers.ga4 ? "сайт и ресурс" : offers.gsc ? "сайт Search Console" : "ресурс GA4";
  if (gsc === null && ga4 === null) return { state: "in_progress", note: `Google подключен, осталось выбрать ${what} (список выданных прав не получен)` };
  // Есть выбор без права: просить «выбрать» нечего, нужен повторный вход с нужным правом (если сервер его предлагает).
  if (stale.length > 0) {
    const again = reconnect > 0 ? `Подключите Google заново и отметьте ${asked.gsc && asked.ga4 ? "оба права" : "это право"}` : "";
    return { state: "in_progress", note: ["Google подключен", ...stale, ...missing, again].filter(Boolean).join(". ") };
  }
  return { state: "in_progress", note: [`Google подключен, осталось выбрать ${what}`, partial].filter(Boolean).join(". ") };
}

function accessState(me: Me, wp: Loadable<WordPressAccess> | undefined): { state: ConnState; note: string } {
  const site = me.site;
  if (!site) return { state: "not_connected", note: "Сначала нужен адрес сайта" };
  if (site.engine !== "wordpress") {
    return { state: "no_data", note: "Кабинет не видит, выдан ли доступ: инструкция под ваш движок на шаге «Доступ»" };
  }
  if (!wp || wp.status === "loading") return { state: "loading", note: "Проверяем состояние доступа" };
  if (wp.status === "failed") return { state: "no_data", note: "Состояние доступа получить не удалось" };
  switch (wp.data.status) {
    case "connected":
      return { state: "connected", note: "Пароль приложения WordPress сохранен" };
    case "action_required":
      return { state: "action_required", note: "Доступ к WordPress перестал работать: проверьте или выдайте заново" };
    default:
      return { state: "not_connected", note: "Пароль приложения WordPress не выдан" };
  }
}

function blogState(me: Me, blog: Loadable<BlogView> | undefined): { state: ConnState; note: string } {
  if (!me.site) return { state: "not_connected", note: "Сначала нужен адрес сайта" };
  if (!blog || blog.status === "loading") return { state: "loading", note: "Проверяем состояние блога" };
  if (blog.status === "failed") return { state: "no_data", note: "Состояние блога получить не удалось" };
  const v = blog.data;
  switch (v.state) {
    case "ready":
      return { state: "connected", note: v.host ? `Домен ${v.host} подтвержден` : "Домен подтвержден" };
    case "unverified":
      return { state: "in_progress", note: "Ждем подтверждения домена: добавьте две записи у компании, где управляется ваш домен, и нажмите «Проверить запись»" };
    case "blocked":
      return { state: "error", note: "Блог не запускается: нужно исправить записи домена или адрес сайта" };
    case "disabled":
      return { state: "not_connected", note: "Блог выключен" };
    default:
      return { state: "not_connected", note: "Блог не подключен" };
  }
}

/** Сводка для заголовка: сколько подключено и сколько пропущено. Загружающиеся и «нет данных» не считаются ни тем, ни другим. */
export function summary(views: ServiceView[]): { connected: number; skipped: number; total: number } {
  return { connected: views.filter((v) => v.state === "connected").length, skipped: views.filter((v) => v.state === "skipped").length, total: views.length };
}

/**
 * С какого шага начать «Пройти по шагам»: первый из сайта, Метрики, Вебмастера и Google (если он есть), который не подключен и не пропущен.
 * null = эти пройдены или отложены (дальше шаг «Доступ»). Доступ и блог зависят от ответов, которых в /api/me нет.
 */
export function firstOpenService(views: ServiceView[]): ServiceId | null {
  const order: ServiceId[] = ["site", "metrika", "webmaster", "google"];
  for (const id of order) {
    const v = views.find((x) => x.id === id);
    if (v && v.state !== "connected" && v.state !== "skipped" && v.state !== "no_data" && v.state !== "loading") return id;
  }
  return null;
}
