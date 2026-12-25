// Модель экрана «Подключения» (Issue #437, решение 101): состояние каждого сервиса и пометка «пропущено».
// Чистые функции без экрана, чтобы каждый случай проверялся тестом. Состояние берется только из ответов сервера;
// пометка «пропущено» это выбор клиента, она хранится в браузере и никогда не выдается за факт подключения.
// Правило честности: нет данных = «нет данных», а не «не подключено» и не ноль.
import { decodeHost } from "./domain";
import { useMemo, useSyncExternalStore } from "react";
import type { BlogView, GoogleSiteAdd, Me, RepoAccess, SiteSetup, WordPressAccess } from "./api/types";
import { addText } from "./googleSite";
import { repoStateNote } from "./repoAccess";
import { GA4_NOT_CONNECTED, google, googleAvailable, googleGrants, googleOffers, googleVisible, googleNotOfferedText, googlePartialText, googleReconnectLoses, googleTitle, gscLabel, showsGa4 } from "./google";
import { WEBMASTER_RIGHTS, webmasterRights, yandex } from "./setup";
import { webmasterHostName } from "./domain/url";
import { platformOf } from "./found";
import { BLOG_BLOCKED_NOTE, blogBlockedByDns } from "./dnsGuide";
import { LEAD_LOADING, type SetupLead, setupLeads } from "./setupLead";

/** Сервисы экрана. Google (Search Console и GA4, Issue #333) есть, только если сервер его настроил или у клиента уже есть подключение. */
export type ServiceId = "site" | "metrika" | "webmaster" | "google" | "access" | "blog";

/**
 * connected: подключено. configured: настроено, но подключать нечего (раздел сайта: статьи ставит клиент, мы не публикуем сами;
 * не «подключено» и не считается подключенным доступом, решение 804). in_progress: начато, не закончено (Яндекс подключен, счетчик не выбран; домен блога ждет проверки).
 * not_connected: не подключено. skipped: клиент отложил. action_required: нужно действие клиента (доступ отозван или перестал работать).
 * error: ошибка подключения, которую сервер назвал ошибкой. no_data: сервер этого не сообщает. loading: ответ еще идет.
 */
export type ConnState = "connected" | "configured" | "in_progress" | "not_connected" | "skipped" | "action_required" | "error" | "no_data" | "loading";

export const STATE_LABEL: Record<ConnState, { label: string; tone?: "ok" | "warn" | "crit" | "accent" }> = {
  connected: { label: "Подключено", tone: "ok" },
  configured: { label: "Настроено" },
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

/** Ответы сервера, которых нет в /api/me: доступ WordPress и блог на поддомене. Без них эти сервисы «загружаем» или «нет данных».
 * setup: ход «Настройки сайта» для строк Метрики и Вебмастера, без него действуют слова по /api/me. */
export interface Extras {
  wordpress?: Loadable<WordPressAccess>;
  blog?: Loadable<BlogView>;
  repo?: Loadable<RepoAccess>;
  setup?: Loadable<SiteSetup | null>;
  /** Ход карточки «Сайт в Google»: пока она ведет сайт, строка Google повторяет ее шаг. */
  googleSite?: GoogleSiteAdd | null;
}

// publishKind живет в blogPlace.ts (его читает и setup.ts, который connections.ts импортирует): здесь тот же экспорт.
export { publishKind, type PublishKind } from "./blogPlace";
import { publishKind } from "./blogPlace";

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
  /**
   * Подключено, но не работает то, что клиент выбрал или что нужно для продвижения (у Google: выбран сервис без права, или выбран только GA4,
   * а Search Console нет). Метка «Подключено частично», а не общее «Подключено». GA4, который не выбран, частичным не делает: он необязателен
   * (счетчик GA4 есть не у всех сайтов).
   */
  partial?: boolean;
  /** Своя метка вместо общей «Подключено»: у адреса сайта «Адрес указан» (решение 809). */
  badge?: { label: string; tone?: "ok" | "warn" | "crit" | "accent" };
  /** Заметка из нескольких частей (у Google: Search Console и строка «GA4: не подключен, по желанию»): на широком списке идет второй строкой с переносом, а не в многоточие. */
  longNote?: boolean;
  /** Строку ведет «Настройка сайта»: кнопка открывает ее карточку, а не ручной выбор (Issue #1206). */
  lead?: SetupLead;
}

/** Метка строки: у частично подключенного сервиса не общее «Подключено» (правило честности: неполное не выдаем за полное). */
export const PARTIAL_LABEL: { label: string; tone?: "ok" | "warn" | "crit" | "accent" } = { label: "Подключено частично", tone: "accent" };
/**
 * Правило честности публикации (17.12.2026): «Подключено» только там, где Echo AI сам что-то делает. Указанный адрес сайта
 * не дает нам публиковать, а раздел сайта, где статьи ставит клиент (решение 94), не публикация Echo AI.
 */
export const SITE_LABEL: { label: string; tone?: "ok" | "warn" | "crit" | "accent" } = { label: "Адрес указан", tone: "ok" };
export function badgeOf(v: Pick<ServiceView, "state" | "partial" | "badge">): { label: string; tone?: "ok" | "warn" | "crit" | "accent" } {
  if (v.state === "connected" && v.badge) return v.badge;
  return v.state === "connected" && v.partial ? PARTIAL_LABEL : STATE_LABEL[v.state];
}

/** Сервис через Яндекс (Метрика, Вебмастер): выбран ли счетчик или сайт и работает ли доступ к Яндексу. */
function viaYandex(me: Me, picked: boolean, what: string): { state: ConnState; note: string } {
  const ya = yandex(me);
  const st = ya?.status;
  if (st === "action_required") return { state: "action_required", note: "Доступ к Яндексу перестал работать: подключите Яндекс заново" };
  if (st === "revoked") return { state: "action_required", note: "Доступ к Яндексу отозван: подключите Яндекс заново" };
  if (st === "error") return { state: "error", note: "Ошибка подключения Яндекса: попробуйте подключить заново" };
  if (st === "connected") {
    if (picked) return { state: "connected", note: "" };
    // без адреса сайта шаг не начат, а ждет сайт: «В процессе» читалось как «Echo AI уже что-то делает» (аудит экранов 18.12)
    if (!me.site) return { state: "not_connected", note: "Сначала нужен адрес сайта" };
    return { state: "in_progress", note: `Осталось выбрать ${what}` }; // короткая фраза: заметка закрытой строки на компьютере в одну строку шириной 250 px; «Яндекс подключен» уже сказано строкой «Доступ к Яндексу»
  }
  return { state: "not_connected", note: me.site ? "Нужен доступ к Яндексу: подключите Яндекс ID" : "Нужны доступ к Яндексу и адрес сайта" };
}

/**
 * Вебмастер: сайт выбран и Яндекс подключен, но «подключено» только если права на сайт не опровергнуты последней проверкой
 * и последним сбором (site.webmaster_rights, Issue #454). Отказ читать сайт клиент должен увидеть здесь, а не узнать по пустым числам.
 * Нет данных о правах (null) ничего не меняет: утверждать «не подтверждено» без ответа сервера нельзя.
 */
export function webmasterState(me: Me, base: { state: ConnState; note: string }): { state: ConnState; note: string } {
  const rights = webmasterRights(me.site);
  if (base.state !== "connected" || !rights || rights === "ok") return base;
  const note = WEBMASTER_RIGHTS[rights].note;
  if (rights === "checking" || rights === "setup") return { state: "in_progress", note };
  if (rights === "unavailable") return { state: "no_data", note };
  return { state: "action_required", note };
}

/** Строки «Метрика» и «Вебмастер» в перечнях подключенного: выбранное, а если доступа или прав нет, то и это. null: не выбрано. */
export function metrikaLine(me: Me): string | null {
  const id = me.site?.metrika_counter_id;
  return id ? [`счетчик ${id}`, viaYandex(me, true, "").note].filter(Boolean).join(". ") : null;
}
export function webmasterLine(me: Me): string | null {
  const id = me.site?.webmaster_host_id;
  if (!id) return null;
  const rights = webmasterRights(me.site);
  const problem = viaYandex(me, true, "").note || (rights && rights !== "ok" ? WEBMASTER_RIGHTS[rights].what : "");
  return [webmasterHostName(id) ?? "сайт выбран", problem].filter(Boolean).join(". ");
}

/** Google в списках мастера: null, если доступ работает или его не было; иначе та же просьба, что в карточке «Подключений». */
export function googleTrouble(me: Me): string | null {
  const v = googleState(me);
  return v.state === "action_required" || v.state === "error" ? v.note : null;
}

/** Клиент отложил сервис: так показываем только то, что еще не подключено (подключенное и проблемное не прячем). */
function withSkip<T extends { state: ConnState; note: string }>(id: ServiceId, v: T, skipped: ReadonlySet<ServiceId>): T | { state: "skipped"; note: string } {
  if (skipped.has(id) && (v.state === "not_connected" || v.state === "no_data" || v.state === "in_progress")) {
    return { state: "skipped" as const, note: "Пропущено, можно подключить позже" };
  }
  return v;
}

/** Метрику и Вебмастер ведет «Настройка сайта»: ее слова вместо «осталось выбрать». Пропущенное клиентом не трогаем. */
function withLead(v: { state: ConnState; note: string }, lead: SetupLead | "loading" | null): { state: ConnState; note: string; lead?: SetupLead; longNote?: boolean } {
  if (lead === null || v.state === "skipped") return v;
  return lead === "loading" ? { state: "loading", note: LEAD_LOADING } : { state: "in_progress", note: lead.note, lead, longNote: true };
}

export function serviceViews(me: Me, skipped: ReadonlySet<ServiceId>, extras: Extras = {}): ServiceView[] {
  const site = me.site;
  const out: ServiceView[] = [];
  const leads = setupLeads(me, extras.setup);

  out.push({
    id: "site",
    title: "Сайт и движок",
    about: "Адрес сайта и на чем он сделан. От этого зависят остальные подключения. Одного адреса для публикации мало: способ публикации подключается ниже.",
    state: site ? "connected" : "not_connected",
    note: site ? site.url : "Адрес сайта не указан",
    badge: SITE_LABEL,
    needsSite: false,
    skippable: false,
    canDisconnect: false,
  });

  const metrika = viaYandex(me, Boolean(site?.metrika_counter_id), "счетчик Метрики");
  const mk = withSkip("metrika", { state: metrika.state, note: metrika.note || `Счетчик ${site?.metrika_counter_id}` }, skipped);
  out.push({
    id: "metrika",
    title: "Яндекс Метрика",
    about: "Посещаемость и заявки. Только чтение.",
    ...withSkip("metrika", withLead(mk, leads.metrika), skipped),
    needsSite: !site,
    skippable: true,
    canDisconnect: Boolean(site?.metrika_counter_id),
  });

  const webmaster = webmasterState(me, viaYandex(me, Boolean(site?.webmaster_host_id), "сайт в Вебмастере"));
  const wk = withSkip("webmaster", { state: webmaster.state, note: webmaster.note || webmasterHostName(site?.webmaster_host_id) || "Сайт выбран" }, skipped);
  out.push({
    id: "webmaster",
    title: "Яндекс Вебмастер",
    about: "Индексация и ошибки сайта. Только чтение.",
    // пропуск еще раз: «нужно действие» настройка превращает в обычный шаг, а его можно отложить
    ...withSkip("webmaster", withLead(wk, leads.webmaster), skipped),
    needsSite: !site,
    skippable: true,
    canDisconnect: Boolean(site?.webmaster_host_id),
  });

  if (googleVisible(me)) {
    out.push({
      id: "google",
      title: googleTitle(me),
      about: `${showsGa4(me) ? "Поиск и посещаемость" : "Поиск"} из Google, числа раз в сутки. ${me.google_site_add ? "По желанию. Если сайта в Search Console нет, добавим его сами." : "По желанию, только чтение."}`,
      ...withSkip("google", googleState(me, extras.googleSite), skipped),
      needsSite: !site,
      skippable: true,
      canDisconnect: false, // отключение Google в «Настройках», карточка Google
    });
  }

  // У WordPress шаг «Доступ» это пароль приложения, у сайта из репозитория токен GitHub (запросы на слияние). У остальных доступа в сайт нет вовсе: статьи выходят в блоге на поддомене (одна строка ниже).
  if (!site || publishKind(site.engine, site.blog_place, site.repo_kept) !== "blog") {
    const repo = site && publishKind(site.engine, site.blog_place, site.repo_kept) === "repo";
    out.push({
      id: "access",
      title: repo ? "Подключение блога" : "Доступ к сайту для публикации",
      about: repo
        ? "Статьи попадают в файлы вашего сайта на GitHub. Выходят ли они сами или после вашего согласования, видно в разделе «Статьи», там же это можно изменить. Пароли не нужны."
        : "Ограниченный доступ к блогу сайта, чтобы публиковать статьи. Выходят ли они сами или после вашего согласования, видно в разделе «Статьи», там же это можно изменить.",
      ...withSkip("access", accessState(me, extras.wordpress, extras.repo), skipped),
      needsSite: !site,
      skippable: true,
      canDisconnect: false,
    });
  }

  // Сайты, куда мы не публикуем по API (Тильда, Битрикс, другое, «не знаю»): сначала ответ «где выходят статьи» (решение 768),
  // затем блог на поддомене или раздел сайта, где публикует клиент. У WordPress этого сервиса нет, как и в «Настройках».
  if (!site || publishKind(site.engine, site.blog_place, site.repo_kept) === "blog") {
    const place = site?.blog_place ?? null;
    const platform = site ? platformOf(site.url) : null; // своего домена нет: поддомен не обещаем (№1206)
    out.push({
      id: "blog",
      title: place === "path" ? "Статьи в разделе сайта" : place === null || platform ? "Подключение блога" : "Блог на поддомене",
      about:
        place === "path"
          ? site?.tilda_connected
            ? "Статьи выходят в блоге вашего сайта на Тильде: их ставим мы со своей учетки, ставить статьи самим не нужно."
            : "Статьи выходят в разделе вашего сайта: ставите их вы, мы готовим текст; адрес страницы указываете вы, мы сверяем, что он на вашем сайте."
          : place === null
            ? "Подключите блог: кабинет сам найдет его на сайте и предложит лучший способ."
            : platform
              ? `Сайт на адресе ${platform}: для блога на поддомене нужен свой домен.`
              : "Статьи выходят в блоге на поддомене вашего домена, его ведем мы: доступ в сайт и пароли не нужны.",
      ...withSkip("blog", blogState(me, extras.blog), skipped),
      needsSite: !site,
      skippable: true,
      canDisconnect: false,
    });
  }
  return out;
}

/** Google по ответу сервера: подключение (`me.connections`) и выбранные сайт Search Console и ресурс GA4 (`me.site`). */
function googleState(me: Me, add?: GoogleSiteAdd | null): { state: ConnState; note: string; partial?: boolean; longNote?: boolean } {
  const g = google(me);
  const st = g?.status;
  // Приложение Google на сервере выключено: кнопки «подключить» нет, говорим прямо (отключить можно в настройках).
  if (st === "action_required") return { state: "action_required", note: me.google_available ? "Доступ к Google перестал работать: подключите Google заново" : "Доступ к Google перестал работать, а подключение сейчас недоступно: отключить Google можно в настройках" };
  if (st === "error") return { state: "error", note: "Ошибка подключения Google: попробуйте подключить заново" };
  if (st !== "connected") return { state: "not_connected", note: me.google_available ? "Google не подключен" : "Подключение Google сейчас недоступно" };
  const site = me.site;
  // Что предлагается плюс уже выданное: клиент с GA4 при настройке `gsc` продолжает работать (решение 103, п. 2).
  const offers = googleAvailable(me);
  // Новое согласие просит все предложенные права (решение владельца 19.12.2026): совет «отметьте оба права» при двух предложенных.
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
    const what = `сайт ${gscLabel(site.gsc_site_url).title}`;
    if (gsc === false) addStale(`Search Console: ${what}`, "gsc");
    else chosen.push(gsc === null ? `Search Console: ${what}` : `Search Console: подключен, ${what}`); // права неизвестны: «подключен» без источника не пишем
  }
  if (site?.ga4_property_id) {
    const what = `ресурс №${site.ga4_property_id}`;
    if (ga4 === false) addStale(`GA4: ${what}`, "ga4");
    else chosen.push(ga4 === null ? `GA4: ${what}` : `GA4: подключен, ${what}`);
  }
  // Невыбранный сервис назван прямо. GA4 необязателен (счетчик есть не у всех): «не подключен», карточку не делает частичной.
  const missing: string[] = [];
  const step = add?.status === "active" ? addText(add).title : null; // сайт ведет карточка «Сайт в Google»: выбирать его не зовем
  const scOk = Boolean(site?.gsc_site_url) && gsc !== false;
  if (site?.gsc_site_url && !site.ga4_property_id && offers.ga4) missing.push(GA4_NOT_CONNECTED);
  if (site?.ga4_property_id && !site.gsc_site_url && offers.gsc && gsc === true) missing.push(step ?? "Search Console: не подключен, выберите сайт в шаге Google");
  // Неполным считаем, только если не работает то, что клиент выбрал (сервис без права, stale), или нужное для продвижения: Search Console
  // (предлагается или уже выдан), а у клиента его нет (не выбран, право не выдано или снято). Права неизвестны (null): это «нет данных», не недостача.
  const incomplete = (offers.gsc && !scOk && gsc !== null) || stale.length > 0;
  // Если есть общий текст про недостающее право (partial), «выбран, но доступ не выдан» не повторяем: тот же сервис дважды.
  if (chosen.length > 0) return { state: "connected", partial: incomplete, longNote: chosen.length + missing.length + stale.length > 1 || Boolean(partial), note: [chosen.join(". "), ...missing, ...(partial ? [] : stale), partial].filter(Boolean).join(". ") };
  // Выбирать зовем Search Console; ресурс GA4 упоминаем, если право на GA4 выдано (счетчик есть не у всех сайтов).
  const what = offers.gsc && offers.ga4 && ga4 === true ? "сайт Search Console (GA4 по желанию)" : offers.gsc ? "сайт Search Console" : "ресурс GA4";
  if (gsc === null && ga4 === null) return { state: "in_progress", note: `Google подключен, осталось выбрать ${what} (список выданных прав не получен)` };
  // Есть выбор без права: просить «выбрать» нечего, нужен повторный вход с нужным правом (если сервер его предлагает).
  if (stale.length > 0) {
    // Повторное подключение отнимает выданное, чего сервер сейчас не предлагает (Issue #561): так не советуем, говорим честно.
    const lost = googleReconnectLoses(g, asked).map((x) => (x === "gsc" ? "Search Console" : "GA4")).join(" и ");
    const again = reconnect > 0 ? (lost ? `Недостающий доступ сейчас можно подключить только вместо ${lost}: после повторного подключения ${lost} перестанет собираться` : `Подключите Google заново и отметьте ${asked.gsc && asked.ga4 ? "оба права" : "это право"}`) : "";
    return { state: "in_progress", note: ["Google подключен", ...stale, ...missing, again].filter(Boolean).join(". ") };
  }
  return { state: "in_progress", note: [step ? `Google подключен. ${step}` : me.google_site_add && what.startsWith("сайт") ? "Google подключен, сайт в Search Console не выбран" : `Google подключен, осталось выбрать ${what}`, partial].filter(Boolean).join(". ") };
}

/** Раздел для статей искали и не выбрали: что сделать сотруднику. Выбран или не искали (прежние подключения): молчим. */
function sectionNote({ section, sections }: WordPressAccess): string {
  if (section?.source !== "auto" || section.id !== null) return "";
  return sections ? ". Раздел для статей не нашли: выберите его" : ". Разделы сайта прочитать не удалось: статьи выйдут в рубрику по умолчанию";
}

function accessState(me: Me, wp: Loadable<WordPressAccess> | undefined, repo?: Loadable<RepoAccess>): { state: ConnState; note: string } {
  const site = me.site;
  if (!site) return { state: "not_connected", note: "Сначала нужен адрес сайта" };
  if (publishKind(site.engine, site.blog_place, site.repo_kept) === "repo") {
    if (!repo || repo.status === "loading") return { state: "loading", note: "Проверяем состояние доступа" };
    if (repo.status === "failed") return { state: "no_data", note: "Состояние доступа получить не удалось" };
    return repoStateNote(repo.data);
  }
  // Не WordPress: доступа в сайт нет, способ публикации по ответу клиента (строка «blog»).
  if (site.engine !== "wordpress") return { state: "not_connected", note: "Доступ в сайт не нужен" };
  if (!wp || wp.status === "loading") return { state: "loading", note: "Проверяем состояние доступа" };
  if (wp.status === "failed") return { state: "no_data", note: "Состояние доступа получить не удалось" };
  switch (wp.data.status) {
    case "connected":
      return { state: "connected", note: `Пароль приложения WordPress сохранен${sectionNote(wp.data)}` };
    case "action_required":
      return { state: "action_required", note: "Доступ к WordPress перестал работать: проверьте или выдайте заново" };
    default:
      return { state: "not_connected", note: "Пароль приложения WordPress не выдан" };
  }
}

export function blogState(me: Me, blog: Loadable<BlogView> | undefined): { state: ConnState; note: string } {
  if (!me.site) return { state: "not_connected", note: "Сначала нужен адрес сайта" };
  // Ответа «где выходят статьи» нет: поддомен не предлагаем, просим ответить (решение 768).
  if (!me.site.blog_place) {
    const own = !me.site.repo_kept ? platformOf(me.site.url) : null; // tilda.ws: блог завести негде
    return { state: "not_connected", note: own && (own === "tilda.ws" || me.site.engine === "tilda") ? `Для статей нужен свой домен: у сайта на ${own} его нет. Подключите домен в Тильде и смените адрес сайта здесь` : "Блог не подключен: кабинет сам найдет его на сайте" };
  }
  // Раздел сайта, куда сами мы класть статьи не умеем: настраивать нечего, публикует клиент (решение 94).
  if (me.site.blog_place === "path") {
    // блог на поддомене остался включенным: публикатор ждет, чтобы статья не вышла на двух адресах (place_conflict)
    // только работающий блог (подтвержден, ошибок нет: условие blog_channel_for, state ready) спорит с ответом
    if (blog?.status === "ready" && blog.data.state === "ready") {
      return { state: "error", note: "Вы ответили «в разделе сайта», а блог на поддомене еще работает: статьи ждут. Выключите блог или поменяйте ответ" };
    }
    if (me.site.tilda_connected) return { state: "connected", note: `Раздел ${me.site.blog_url ?? "сайта"}: статьи на Тильде ставим мы` };
    // не «подключено»: к сайту мы не подключены и сами не публикуем (решение 804)
    return { state: "configured", note: `Раздел ${me.site.blog_url ?? "сайта"}. Мы не публикуем сами: вы или помощник ставите страницу и вносите адрес` };
  }
  if (!blog || blog.status === "loading") return { state: "loading", note: "Проверяем состояние блога" };
  if (blog.status === "failed") return { state: "no_data", note: "Состояние блога получить не удалось" };
  const v = blog.data;
  const platform = platformOf(me.site.url);
  if (platform && v.state !== "ready") return { state: "not_connected", note: `Блог не подключен: у сайта на ${platform} нет своего домена` };
  switch (v.state) {
    case "ready": {
      const blocked = blogBlockedByDns(v);
      if (blocked) return { state: blocked === "client" ? "error" : "in_progress", note: BLOG_BLOCKED_NOTE[blocked] };
      return { state: "connected", note: v.host ? `Домен ${v.host} подтвержден` : "Домен подтвержден" };
    }
    case "unverified":
      return { state: "in_progress", note: "Ждем подтверждения домена: добавьте запись из кабинета у компании, где управляется ваш домен, и нажмите «Проверить запись»" };
    case "blocked":
      return { state: "error", note: "Блог не запускается: нужно исправить записи домена или адрес сайта" };
    case "disabled":
      return { state: "not_connected", note: "Блог выключен" };
    default:
      return { state: "not_connected", note: "Блог не подключен" };
  }
}

/** Состояние строки «Доступ к Яндексу» по ответу сервера: те же слова, что у Метрики и Вебмастера. */
export function yandexState(status: string | undefined): { state: ConnState; note: string } {
  if (status === "connected") return { state: "connected", note: "Яндекс ID подключен" };
  if (status === "action_required") return { state: "action_required", note: "Доступ к Яндексу перестал работать: подключите Яндекс заново" };
  if (status === "revoked") return { state: "action_required", note: "Доступ к Яндексу отозван: подключите Яндекс заново" };
  if (status === "error") return { state: "error", note: "Ошибка подключения Яндекса: попробуйте подключить заново" };
  return { state: "not_connected", note: "Яндекс ID не подключен" };
}

/**
 * Строка «Доступ к Яндексу» экрана «Подключения». Яндекс нужен только Метрике и Вебмастеру: если клиент отложил обе,
 * отложен и доступ (skippedWithServices), иначе он навсегда остался бы текущим шагом.
 */
export function yandexRow(me: Me, views: ServiceView[]): { state: ConnState; note: string; skippedWithServices: boolean } {
  const base = yandexState(yandex(me)?.status);
  const skippedWithServices = base.state === "not_connected" && ["metrika", "webmaster"].every((id) => views.find((v) => v.id === id)?.state === "skipped");
  return skippedWithServices ? { state: "skipped", note: "Пропущено вместе с Метрикой и Вебмастером", skippedWithServices } : { ...base, skippedWithServices };
}

/**
 * Сводка экрана «Подключения» (строки сервисов и строка «Доступ к Яндексу»). Ее же показывает «Обзор» (Issue #568):
 * один источник, одни числа на обоих экранах. Метрика и Вебмастер с проблемой из-за доступа к Яндексу чинятся одним
 * переподключением, в «Нужно действие» это одно действие. «Нет данных» не подключено и не долг клиента: называется отдельно.
 */
export function connectionsSummary(me: Me, views: ServiceView[]): { title: string; connected: number; total: number; skipped: number; noData: number; bad: number; partial: number } {
  const ya = yandexRow(me, views);
  // Указанный адрес сайта в счет «подключено» не входит (решение 809, правило 1): это условие остальных строк, а не подключение.
  // Не указанный адрес остается непройденным шагом: без него «Все подключено» невозможно.
  const rows: { id: ServiceId | "yandex"; state: ConnState; partial?: boolean }[] = views
    .filter((v) => v.id !== "site" || !me.site)
    .map((v) => ({ id: v.id, state: v.state, partial: v.partial }));
  rows.splice(me.site ? 0 : 1, 0, { id: "yandex", state: ya.state });
  const isBad = (st: ConnState) => st === "action_required" || st === "error";
  const viaYa = (r: { id: string }) => isBad(ya.state) && (r.id === "metrika" || r.id === "webmaster");
  const bad = rows.filter((r) => isBad(r.state) && !viaYa(r)).length;
  // Частично подключенное (выбранное не работает, например ресурс GA4 без права; невыбранный GA4 не в счет) в «подключено» не входит: называется отдельно, чтобы «Все подключено» не было неправдой.
  const partialN = rows.filter((r) => r.state === "connected" && r.partial).length;
  const connected = rows.filter((r) => r.state === "connected" && !r.partial).length;
  // Настроено без подключения (раздел сайта: статьи ставит клиент): шаг пройден, но подключенным доступом не считается
  const configuredN = rows.filter((r) => r.state === "configured").length;
  const skipped = rows.filter((r) => r.state === "skipped").length;
  const noData = rows.filter((r) => r.state === "no_data").length;
  const tail = `${partialN ? `, частично: ${partialN}` : ""}${configuredN ? `, настроено: ${configuredN}` : ""}${skipped ? `, пропущено: ${skipped}` : ""}${noData ? `, нет данных: ${noData}` : ""}`;
  const allDone = connected + partialN + configuredN + skipped + noData === rows.length;
  const title = bad ? `Нужно действие: ${bad}` : allDone ? `${noData || configuredN ? "Шаги пройдены" : partialN ? "Подключено" : "Все подключено"}${tail}` : `Подключено ${connected} из ${rows.length}${tail}`;
  return { title, connected, total: rows.length, skipped, noData, bad, partial: partialN };
}

/** Сводка для заголовка: сколько подключено и сколько пропущено. Загружающиеся и «нет данных» не считаются ни тем, ни другим. */
export function summary(views: ServiceView[]): { connected: number; skipped: number; total: number } {
  return { connected: views.filter((v) => v.state === "connected").length, skipped: views.filter((v) => v.state === "skipped").length, total: views.length };
}

/**
 * С какого шага начать «Пройти по шагам»: первый из сайта, Метрики, Вебмастера и Google (если он есть), который не подключен и не пропущен.
 * Строку, которую настройка сайта ведет без человека, пропускаем. null = эти пройдены или отложены (дальше шаг «Доступ»). Доступ и блог зависят от ответов, которых в /api/me нет.
 */
export function firstOpenService(views: ServiceView[]): ServiceId | null {
  const order: ServiceId[] = ["site", "metrika", "webmaster", "google"];
  for (const id of order) {
    const v = views.find((x) => x.id === id);
    if (v && !v.lead?.self && v.state !== "connected" && v.state !== "configured" && v.state !== "skipped" && v.state !== "no_data" && v.state !== "loading") return id;
  }
  return null;
}

/**
 * Строка итога мастера «Как будут выходить статьи»: способ публикации и его состояние по ответам сервера (Issue #567).
 * Нет ответа (грузится, сбой) = «нет данных»; не WordPress: только блог на поддомене, доступ в сайт не нужен.
 */
export function publishingLine(me: Me, extras: Extras, skipped: ReadonlySet<ServiceId>): string {
  const site = me.site;
  if (!site) return "Статьи: сначала нужен адрес сайта";
  if (publishKind(site.engine, site.blog_place, site.repo_kept) === "repo") {
    const r = accessState(me, undefined, extras.repo);
    const tail: Record<ConnState, string> = {
      connected: extras.repo?.status === "ready" && extras.repo.data.auto_merge ? "доступ выдан, запросы сливаем мы" : "доступ выдан, сливаете запросы вы",
      configured: "доступ настроен",
      action_required: "доступ перестал работать, проверьте или выдайте заново",
      not_connected: skipped.has("access") ? "доступ пропущен, статьи на сайт пока не выйдут" : "блог пока не подключен, без этого статьи на сайт не выйдут",
      loading: "состояние доступа: нет данных",
      no_data: "состояние доступа: нет данных",
      in_progress: "доступ сохранен, ждем настройки формата статьи командой Echo AI",
      skipped: "доступ пропущен",
      error: "ошибка доступа",
    };
    // доступ работает, а действие нужно по формату: «перестал работать» было бы неправдой
    const format = r.state === "action_required" && extras.repo?.status === "ready" && extras.repo.data.status === "no_format";
    return `Статьи: приходят в файлы вашего сайта на GitHub, ${format ? "доступ сохранен, осталось действие по формату статьи: откройте «Подключение блога»" : tail[r.state]}`;
  }
  if (site.engine === "wordpress") {
    const wp = accessState(me, extras.wordpress);
    // доступ еще не выдан, а блог на поддомене работает: публикатор ставит статьи в него (№1206, замечание 54)
    const blog = extras.blog?.status === "ready" ? extras.blog.data : null;
    if (wp.state === "not_connected" && blog?.state === "ready" && site.blog_place !== "path")
      return `Статьи: идут в блог ${decodeHost(blog.host ?? "")}, доступ к сайту WordPress пока не выдан`;
    const tail: Record<ConnState, string> = {
      connected: "доступ выдан",
      configured: "доступ настроен",
      action_required: "доступ перестал работать, выдайте заново",
      not_connected: skipped.has("access") ? "доступ пропущен, статьи на сайт пока не выйдут" : "доступ пока не выдан, без него статьи на сайт не выйдут",
      loading: "состояние доступа: нет данных",
      no_data: "состояние доступа: нет данных",
      in_progress: "доступ не закончен",
      skipped: "доступ пропущен",
      error: "ошибка доступа",
    };
    return `Статьи: выходят на ваш сайт WordPress, ${tail[wp.state]}`;
  }
  if (!site.blog_place) return "Статьи: блог не подключен, откройте «Подключение блога»";
  if (site.blog_place === "path" && site.tilda_connected) return `Статьи: выходят в блоге ${site.blog_url ?? "вашего сайта"} на Тильде, их ставим мы`;
  if (site.blog_place === "path") return `Статьи: выходят в разделе ${site.blog_url ?? "вашего сайта"}, ставите их вы и указываете адрес страницы`;
  const b = blogState(me, extras.blog);
  const host = extras.blog?.status === "ready" && extras.blog.data.host ? ` ${extras.blog.data.host}` : "";
  switch (b.state) {
    case "connected":
      return `Статьи: выходят в блоге${host}, домен подтвержден`;
    case "in_progress":
      return "Статьи: выйдут в блоге на вашем домене, ждем подтверждения домена";
    case "error":
      return "Статьи: блог не запускается, нужно исправить записи домена или адрес сайта";
    case "not_connected":
      return skipped.has("blog") || skipped.has("access") ? "Статьи: блог не подключен (пропущено), пока статьи не выйдут; подключить можно позже" : "Статьи: блог на вашем домене не подключен, пока статьи не выйдут";
    default:
      return "Статьи: состояние блога: нет данных";
  }
}
