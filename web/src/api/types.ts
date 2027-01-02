import type { ReceiptAssign, ReceiptAssigned, ReceiptLinked, ReceiptOverlap, ReceiptQueue, ReceiptsWaiting } from "../admin/receiptTypes";
import type { ProfitabilityReport, CostInput, FinanceViewAccount, FinanceViewProfit } from "../admin/profitabilityTypes";
import type { ClientAdded, ClientForm, NewClient, StaffName } from "../admin/clientAddTypes";
import type { NewLead, SaleDetail, SaleInput, SalesIndex, SalesQuery } from "../admin/salesTypes";
import type { AiPlaces } from "./aiInsights";
import type { WebmasterDetails } from "./webmasterDetails";

// Контракт API кабинета. Источник: docs/CABINET.md, раздел 4 (PR 74) и docs/ADMIN.md.
// Строки, помеченные «ПРЕДЛОЖЕНИЕ», в CABINET.md не описаны: форма ответа выбрана здесь,
// ее нужно подтвердить в PR с серверной частью (см. web/docs/CONTRACT.md).

export type PlatformRole = "client" | "admin" | "super_admin";
export type MembershipRole = "owner" | "member";

/** Статус подключения: не подключено, подключено, нужно действие, ошибка, отозвано. */
export type ConnectionStatus = "not_connected" | "connected" | "action_required" | "error" | "revoked";

export interface Connection {
  /** google: Search Console и GA4 клиента (Issue #332), scopes: адреса прав webmasters.readonly и analytics.readonly. */
  provider: "yandex" | "google";
  status: ConnectionStatus;
  /** Выданные права, например metrika:read, webmaster:hostinfo, login:info. */
  scopes: string[];
  /** Когда статус последний раз менялся (ISO). Нет данных = null. */
  updated_at: string | null;
  /**
   * Почему нужно действие (только при action_required, Issue #111): scopes_missing, refresh_rejected,
   * no_refresh_token, api_rejected. null или нет поля = нет данных.
   */
  reason?: ConnectionReason | null;
  /** Последняя ежедневная проверка живости токена (ISO). null = еще не проверяли. */
  checked_at?: string | null;
  /** Доступ дал клиент по ссылке (docs/CABINET.md, «Запросить доступы»): заново его дает он же, а не сотрудник своим аккаунтом. */
  delegated?: boolean;
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. Нет: старый сервер или не подключено. */
  version?: string | null;
}

export type ConnectionReason = "scopes_missing" | "refresh_rejected" | "no_refresh_token" | "api_rejected";

/** static: сайт собран генератором из git-репозитория (Astro, Hugo, Next.js и др.), статьи выходят запросом на слияние (решение 131). */
export type Engine = "wordpress" | "tilda" | "bitrix" | "other" | "unknown" | "static";

export interface Site {
  url: string;
  engine: Engine;
  metrika_counter_id: string | null;
  webmaster_host_id: string | null;
  /** Выбранный сайт Search Console (sc-domain:имя или адрес-префикс) и ресурс GA4 (Issue #332). null = не выбран. */
  gsc_site_url?: string | null;
  ga4_property_id?: string | null;
  /** Человек сам отказался от GA4 (#1046): ресурс заранее не подставляем. */
  ga4_declined?: boolean;
  /** Цели Метрики, которые клиент считает заявками (Issue #603), только для выбранного счетчика. Пусто или нет поля = не выбраны. */
  lead_goal_ids?: string[];
  /**
   * Кто выбрал цели или почему их нет (Issue #2005). human: человек. auto: сервер взял однозначные. declined: человек намеренно оставил пусто.
   * no_goals: в счетчике целей нет. unclear: цели есть, однозначных нет или их больше предела. null или нет поля: сервер их еще не смотрел.
   */
  lead_goals_state?: "human" | "auto" | "declined" | "no_goals" | "unclear" | null;
  /**
   * Права на выбранный сайт Вебмастера по последней проверке и последнему сбору чисел (Issue #454).
   * ok: подтверждены. needs_confirm: не подтверждены или Яндекс не дал читать сайт. host_missing: сайта нет в Вебмастере.
   * checking: Яндекс проверяет. unavailable: Яндекс не ответил. null или нет поля: нет данных, ничего не утверждаем.
   */
  webmaster_rights?: WebmasterRights | null;
  /** Права подтвердит идущая настройка сайта, когда на нем появится код: отдельного действия не просим. */
  webmaster_by_setup?: boolean;
  /**
   * Где выходят статьи, по ответу клиента в шаге «Как будут выходить статьи» (решение 768). path: раздел основного сайта
   * (blog_url, например https://lida-ai.ru/blog/); subdomain: блог на поддомене, который ведем мы; none: блога нет.
   * null или нет поля: клиент еще не ответил, поддомен по умолчанию не предлагаем.
   */
  blog_place?: BlogPlace | null;
  blog_url?: string | null;
  /** доступ к репозиторию сайта сохранен (не отключен): кабинет ведет по нему, как публикатор (решение 768) */
  repo_kept?: boolean;
  /** админ Echo AI подключил блог на Тильде: у ответа path статьи ставим мы, клиент их не ставит (Issue #807); проекта и адреса потока нет */
  tilda_connected?: boolean;
}

export type BlogPlace = "path" | "subdomain" | "none";

/** Цель счетчика Метрики (POST /api/site/lead-goals/list); chosen: отмечена заявкой. */
export interface LeadGoal {
  id: string;
  name: string;
  type: string;
  chosen: boolean;
}
/** Цели выбранного счетчика. missing: отмеченные ранее цели, которых в счетчике больше нет. auto: их выбрал сервер. max: предел выбора. */
export interface LeadGoalsList {
  counter_id: string;
  goals: LeadGoal[];
  missing: string[];
  auto: boolean;
  max: number;
}

export type WebmasterRights = "ok" | "needs_confirm" | "host_missing" | "checking" | "unavailable";

/**
 * GET /api/me. Форма как в серверном PR 82 (app/echo_api/api_routes.py): роли на верхнем уровне, сайт отдельным полем.
 * Клиент (src/api/client.ts) принимает и форму из PR 77 (роли внутри user и client) и приводит ее к этой.
 */
/** Аккаунт этого браузера в меню «Сменить аккаунт» (docs/ACCOUNT-SWITCH.md). Адрес и логин только с маской. */
export interface BrowserAccount {
  /** Ключ записи для switchAccount: не токен, работает только с cookie этого браузера. */
  key: string;
  /** Имя; null, если имя совпадает с частью адреса до @ или с логином. */
  name: string | null;
  /** «c•••@mail.ru» или «iv•••». */
  hint: string | null;
  role: PlatformRole;
  /** Как открыт сеанс: yandex, email, password, merge; null у сеансов до 18.12.2026. */
  method: string | null;
  current: boolean;
}

export interface Me {
  /**
   * yandex_login: null у пользователя, который вошел по почте и не привязал Яндекс ID.
   * email: null у пользователя, который вошел через Яндекс и не привязал почту.
   * yandex_linked: к аккаунту привязан Яндекс ID для входа.
   */
  user: {
    id: string;
    display_name: string;
    yandex_login: string | null;
    email: string | null;
    yandex_linked: boolean;
    /** Адрес из Яндекс ID (решение 949): только подсказка для «Привязать почту», не способ входа. null или нет поля: нет. */
    yandex_email?: string | null;
  };
  /**
   * site_off: сайт отключен владельцем проекта (решение 917): вся работа по сайту на паузе, данные и подключения
   * сохраняются. null или нет поля: сайт работает.
   */
  client: { id: string; name: string; slug: string; site_off?: SiteOff };
  /**
   * Проекты человека для переключателя (решение 107): у каждого своя роль, current отмечает проект этого запроса.
   * Нет поля (старый ответ) или режим «поддержка»: один проект, переключателя нет.
   */
  projects?: Project[];
  platform_role: PlatformRole;
  /** Роль в клиенте: подключение, отключение и сайт меняет только owner. */
  membership_role: MembershipRole;
  /** Согласует статьи и разрешает менять сайт (Issue #1671). Нет поля (старый ответ): решает владелец, см. decides в roles. */
  decides?: boolean;
  connections: Connection[];
  /** null = сайт еще не указан. */
  site: Site | null;
  /** Ключи разделов админки, открытые пользователю (GET /api/me). super_admin: все, admin: открытые ему, client: пусто. */
  admin_sections: string[];
  /** Что открывать сотруднику при входе: ключ из startPage.ts. null или нет поля: по открытым разделам. */
  start_page?: string | null;
  /** Режим «поддержка»: админ смотрит кабинет этого клиента только на чтение (Issue #90). null = обычный вход. */
  support?: { expires_at: string } | null;
  /** Кабинет клиента открыт сотруднику на чтение (решение 1666). */
  view_only?: boolean;
  /**
   * Второй фактор админа (Issue #64, решение 93): null у клиента; off: приложение не подключено, вход без кода
   * (второй фактор добровольный); verify: приложение подключено, в этой сессии код еще не введен; ok: код введен.
   * Решение всегда у сервера.
   */
  admin_mfa?: AdminMfa | null;
  /** Подключение Google настроено на сервере (Issue #332). false или нет поля: кнопку Google не показывать. */
  google_available?: boolean;
  /** Сервер сам добавляет сайт клиента в Search Console, если его там нет (Issue #357). Нет поля: не добавляет. */
  google_site_add?: boolean;
  /**
   * Какие сервисы Google сервер предлагает сейчас (настройка ECHO_GOOGLE_SCOPES, Issue #354): ["gsc"] или ["gsc", "ga4"]
   * (также ["ga4"]); [] при недопустимой настройке или без ключей приложения (google_available false). Нет поля: считать оба. Не звать переподключаться ради сервиса,
   * которого здесь нет.
   */
  google_offered?: GoogleService[];
  /**
   * Возможности по фактически выданным правам подключения Google (не по настройке сервера). Это «право выдано», а не
   * «работает»: работоспособность подключения показывает его status в connections. Нет подключения: все false.
   */
  google_capabilities?: GoogleCapabilities;
}
export type GoogleService = "gsc" | "ga4";
/** gsc_write, site_verify, ga4_edit зарезервированы для ступени 2 (Issue #354, часть B): пока всегда false. */
export interface GoogleCapabilities {
  gsc_read: boolean;
  ga4_read: boolean;
  gsc_write: boolean;
  site_verify: boolean;
  ga4_edit: boolean;
}
/** Проект человека (клиент в базе): название, роль в нем и адрес сайта (null: сайт еще не указан). */
export interface Project {
  promotion?: "enabled" | "finishing" | "completed" | "scheduled" | "setup" | "awaiting_payment" | "paused";
  id: string;
  name: string;
  slug: string;
  role: MembershipRole | "team_viewer";
  team_shared?: boolean;
  /** Сайт ведет другой администратор: его имя. Только у team_viewer. */
  lead?: string;
  /** Владелец внутреннего проекта компании: его имя. Приходит сотруднику, который в нем не состоит. */
  owner_name?: string;
  /** Метки команды, клиенту не приходят: тестовый проект и внутренний проект компании. */
  test?: boolean;
  test_tag?: TestTag;
  internal?: boolean;
  /** Убран командой из списка «Клиенты» в архив. */
  archived?: boolean;
  /** Скрыт от остальных администраторов: приходит только суперадмину. */
  hidden?: boolean;
  /** Свой проект без адреса, у которого есть или был тариф. */
  has_package?: boolean;
  site_url: string | null;
  current: boolean;
}
/** GET /api/projects: проекты человека и предел проектов, где он владелец. */
export interface ProjectList {
  projects: Project[];
  current: string;
  limit: number;
}
/** Состояние сервиса сайта в сводке: работает, ждем, нужно действие, не подключено, прочитать не удалось. */
export type SiteServiceState = "on" | "wait" | "act" | "off" | "unknown";
export type SiteService = "yandex" | "google" | "site" | "telegram" | "vk" | "threads";
export type SiteGroup = "act" | "wait" | "run" | "stopped";
/** GET /api/projects/overview: что подключено на сайте, что мешает и что делать дальше (Issue #1316). Чисел Google нет (решение 110). */
export interface SiteSummary {
  id: string;
  group: SiteGroup;
  /** index: только при reason index_share_hold, почему выпуск на паузе и когда следующая проверка (как в «Статьях»). */
  next: { code: string; who: string; reason: string | null; count: number | null; date: string | null; index?: IndexStop };
  /** Тариф без цены. renew: пора договариваться о продлении, считает сервер. null: тариф не назначен. */
  package: { title: string; kind: PackageKind; started_on: string; ends_on: string; days_left: number; renew: boolean; awaits_first_article?: boolean } | null;
  /** Визиты без роботов за последнюю собранную неделю. null: нет данных, а не ноль. */
  visits: { week_start: string; count: number; before: number | null; pct: number | null } | null;
  services: Record<SiteService, SiteServiceState>;
  /** Недельный отчет в Telegram. auto: приходит сам; sent_at: когда бот отправил последний; problem: что с последней неделей, unknown: отправка не подтверждена. null: участнику не показываем. */
  report: { auto: boolean; sent_at: string | null; problem: "failed" | "unknown" | null } | null;
  articles: { published: number; in_review: number };
  /** Что еще ждет сотрудника, кроме `next`: сведения о компании, статьи на согласовании. Клиенту не приходит. */
  gaps?: { code: string; who: string; count: number | null }[];
}
/** GET /api/projects/{id}/connections: что именно подключено. name null: не подключено или имени нет. */
export interface SiteConnection {
  /** notify: чаты уведомлений, приходит только владельцу. */
  key: "metrika" | "webmaster" | "gsc" | "ga4" | "site" | "telegram" | "vk" | "threads" | "dzen" | "notify";
  state: SiteServiceState;
  name: string | null;
  kind: string | null;
  checked_at: string | null;
  /** data: дата сбора чисел, access: дата проверки доступа. */
  checked: "data" | "access" | null;
  /** no_visits: счетчик отвечает, но посещений нет; stale: числа давно не обновлялись. Только у источников Яндекса. */
  note: "no_visits" | "stale" | "silent" | "dzen_tag" | "dzen_ready" | "dzen_down" | null;
  /** Не подключено, но и не обязательно: второй источник Google уже работает, чаты уведомлений по желанию. */
  optional: boolean;
  /** Публичный адрес, где читают статьи или анонсы. */
  url: string | null;
  /** Разрешены ли анонсы в канале; null: строка не про канал. */
  autopost: boolean | null;
}
export interface SiteReportChat {
  id: string;
  type: NotifyChat["chat_type"];
  title: string | null;
  /** Недельный отчет уже приходит в этот чат сам. */
  weekly: boolean;
  /** То же о месячном. */
  monthly: boolean;
  /** Номер темы группы, куда бот пишет; null: общий чат. Названий тем Telegram ботам не дает. */
  thread_id?: number | null;
  /** Ссылка на группу для ее участников; null или нет поля: у группы нет адреса. */
  url?: string | null;
  state: "active" | "paused" | "blocked" | "stopped";
  /** Отправка отчета этой недели: pending, sending, sent, unknown; cancelled, failed, skipped можно повторить. null: не отправляли. */
  sent: string | null;
}
/** GET /api/projects/{id}/weekly-report: последняя неделя с числами. Нет недели: week_start null и причина в waiting. */
export interface SiteReport {
  week_start: string | null;
  week_end: string | null;
  lines: string[];
  waiting: string | null;
  /** Какой отчет ждать, пока waiting = "waiting": неделя и день готовности. */
  expected?: { week_start: string; week_end: string; ready_on: string; first: boolean } | null;
  bot: boolean;
  chats: SiteReportChat[];
}
export interface ReportGroupLink {
  id: string;
  link: string;
  expires_at: string;
}
/** Что стало со ссылкой. refused: группу уже занимает другой сайт, ссылка погашена. */
export interface ReportGroupState {
  state: "waiting" | "connected" | "refused" | "expired";
  chat: Pick<SiteReportChat, "type" | "title"> | null;
}
export interface ProjectInput {
  name: string;
  site_url?: string;
}
export type AdminMfa = "off" | "verify" | "ok";
/** GET /api/account/totp: состояние второго фактора без секрета и без кодов восстановления. */
export interface TotpState {
  enrolled: boolean;
  session_verified: boolean;
  /** Конец окна опасных действий (10 минут после ввода кода). null = окна нет. */
  fresh_until: string | null;
  /** Можно ли сейчас подключить (или заменить) приложение. */
  setup_allowed: boolean;
  confirmed_at: string | null;
  recovery_left: number;
  /** Ввод временно закрыт после неверных кодов (срок растет: 15 минут, час, 4 часа). null = не закрыт. */
  locked_until: string | null;
  /** 20 неверных кодов подряд: ввод закрыт до сброса приложения. */
  blocked: boolean;
}
/** POST /api/account/totp/setup: секрет показывается один раз. */
export interface TotpSetup {
  secret: string;
  otpauth_uri: string;
  qr_svg: string;
  expires_in: number;
}
export interface TotpVerifyResult {
  method: "totp" | "recovery";
  fresh_until: string | null;
  recovery_left: number;
}

/** Проект этого же аккаунта, в котором ресурс уже подключен (Issue #494). */
export interface OtherProject {
  name: string;
}
export interface MetrikaCounter {
  id: string;
  name: string;
  /** Адрес сайта, на который поставлен счетчик. */
  site: string;
  /** Сервер отметил: совпадает с сайтом клиента. Необязательное поле. */
  suggested?: boolean;
  /** Подходит к сайту клиента (домен, зеркало или номер в коде главной; Issue #494). false: относится к другому сайту. */
  fits?: boolean;
  /** Адрес у счетчика другой, но не меньше половины визитов за 28 дней начались на сайте клиента. null: Метрика о визитах не ответила. */
  by_data?: boolean | null;
  /** Счетчик уже подключен в другом проекте этого же аккаунта. */
  in_other_project?: OtherProject | null;
  /** Это счетчик, уже выбранный в проекте. */
  selected?: boolean;
}
export interface WebmasterHost {
  id: string;
  url: string;
  verified: boolean;
  /** Сервер отметил: совпадает с сайтом клиента. Необязательное поле. */
  suggested?: boolean;
  /** Подходит к сайту клиента (Issue #494). false: другой сайт. */
  fits?: boolean;
  /** Это сайт, уже выбранный в проекте. */
  selected?: boolean;
}
/** Каждый источник отвечает отдельно: сбой одного не прячет другой. error: код (token_rejected, unavailable), не текст. */
export type SourceResult<T> =
  | { status: "ok"; items: T[] }
  | { status: "none"; items: [] }
  | { status: "error"; error: string; items: [] };
export interface DiscoverResponse {
  metrika: SourceResult<MetrikaCounter>;
  webmaster: SourceResult<WebmasterHost>;
}

/**
 * Сайт Search Console (POST /api/connections/google/discover). site_url: `sc-domain:имя` (свойство домена) или адрес-префикс.
 * verified false: права на сайт в Search Console не подтверждены, читать его мы не сможем.
 */
export interface GscSite {
  site_url: string;
  permission: string | null;
  verified: boolean;
  /** Сервер отметил: подходит к сайту клиента (тот же домен, свойство домена покрывает поддомены). */
  suggested?: boolean;
  /** Подходит к сайту клиента (Issue #494). false: другой сайт. */
  fits?: boolean;
  /** Только часть сайта (раздел): сами не предлагаем, показываем с пометкой. */
  part?: boolean;
  /** Это сайт, уже выбранный клиентом. */
  selected?: boolean;
}
export interface Ga4Stream {
  measurement_id: string | null;
  uri: string;
}
/** Ресурс GA4. streams null: веб-потоки не читали (это не «потоков нет»). */
export interface Ga4Property {
  property_id: string;
  name: string;
  account: string;
  streams: Ga4Stream[] | null;
  suggested?: boolean;
  /** Подходит к сайту клиента (Issue #494). false: другой сайт; null: проверить не удалось (потоки не прочитались). */
  fits?: boolean | null;
  /** На сайте работает код этого ресурса. false: работает код другого; null: кода не видно или потоки не прочитались. */
  on_site?: boolean | null;
  /** Ресурс уже подключен в другом проекте этого же аккаунта. */
  in_other_project?: OtherProject | null;
  selected?: boolean;
}
/**
 * Как SourceResult, плюс два статуса. not_granted: право предлагали, клиент его не дал (можно подключить заново).
 * not_offered: сервер этот сервис сейчас не предлагает (ECHO_GOOGLE_SCOPES), переподключаться незачем. Оба не «нет данных» и не сбой.
 */
export type GoogleSource<T> = SourceResult<T> | { status: "not_granted"; items: [] } | { status: "not_offered"; items: [] };
export interface GoogleDiscoverResponse {
  search_console: GoogleSource<GscSite>;
  analytics: GoogleSource<Ga4Property>;
}
/** PUT /api/site/google: непереданное поле не меняется, null снимает выбор. */
export interface GoogleSiteInput {
  gsc_site_url?: string | null;
  ga4_property_id?: string | null;
  /** Остался для совместимости: с решения владельца 19.12.2026 сервер сохраняет ресурс GA4 без отдельного согласия и поле не проверяет. */
  ga4_consent?: boolean;
  /** Что показывал экран: изменили в другом окне, сервер ответит 409 site_changed и ничего не запишет. */
  expected?: { url?: string | null; gsc_site_url?: string | null; ga4_property_id?: string | null };
}
/** DELETE /api/connections/google. google_revoked false: Google не подтвердил отзыв (проверьте доступы в аккаунте Google). */
export interface GoogleRevokeResult {
  google_revoked: boolean;
  /** Отзыв не просили: разрешение аккаунта Google может быть нужно другому сайту. */
  google_shared?: boolean;
}

export interface SiteInput {
  url: string;
  engine: Engine;
  /** Не передано: сохраненный выбор остается, даже если его только что записала наша настройка. */
  metrika_counter_id?: string | null;
  /** Не передано: сохраненный выбор остается. */
  webmaster_host_id?: string | null;
  /** Что показывал экран. Сайт с тех пор изменили (другое окно, наша настройка): 409 site_changed, ничего не записано. */
  expected?: SiteExpected;
}
export interface SiteExpected {
  url: string | null;
  engine: Engine | null;
  /** Не передано: не сверяется. */
  metrika_counter_id?: string | null;
  webmaster_host_id?: string | null;
}

/** Движок по пробе сайта. unknown: признаков нет или они спорят. null: проверить не удалось (нет данных). */
export type ProbeEngine = "wordpress" | "tilda" | "bitrix" | "static" | "unknown" | null;
/**
 * Что проба нашла в коде главной страницы (POST и GET /api/site/probe, docs/CABINET.md, раздел 4).
 * found: номера найдены. not_in_html: в коде главной нет, но скрипты и теги-менеджеры проба не читает: это не «счетчика нет».
 * not_determined: тег-менеджер или страница прочитана не полностью. no_data: сайт проверить не удалось.
 */
export interface ProbeCounters {
  status: "found" | "not_in_html" | "not_determined" | "no_data";
  ids: string[];
  /** Номера из ids, которые браузер при открытии страницы не выполняет: установка не подтверждена. */
  inactive?: string[];
  /**
   * На сайте может стоять еще один счетчик, которого проба не видит. number: Метрика включается, а номер не прочитан.
   * manager: есть тег-менеджер. truncated: страница прочитана не вся.
   */
  unsure?: "number" | "manager" | "truncated";
}
export interface SiteProbe {
  url: string;
  checked_at: string | null;
  /** no_data: сайт недоступен, закрыт проверкой от ботов или ответил ошибкой; reason: причина простыми словами. */
  status: "ok" | "no_data";
  reason: string | null;
  engine: ProbeEngine;
  /** Генератор сайта из файлов (astro, hugo, next и др.), только при engine static. Нет поля: проба старой версии. */
  generator?: string | null;
  counters: ProbeCounters;
  /** Потоки GA4 (G-...) в коде главной (Issue #338), статусы как у counters. Нет поля: проба старой версии. */
  ga4?: { status: ProbeCounters["status"]; ids: string[]; inactive?: string[] };
  /** Метатеги подтверждения прав на главной. null: нет данных. Метатег не доказывает подтверждение у аккаунта. */
  verification?: { google: boolean | null; yandex: boolean | null } | null;
  /** Домен клиента по DNS (Issue #496). Нет поля: проба до #496. */
  domain?: ProbeDomain;
  /** Есть ли у сайта блог (Issue #496). Нет поля: проба до #496. */
  blog?: ProbeBlog;
}

/**
 * provider: держатель серверов имен зоны домена; unknown: не определили (не ошибка), no_data: DNS не ответил или зона
 * не найдена (reason). ns: имена серверов; legacy: старые серверы Selectel (по документации Selectel отключены с 01.12.2026, на их работу не рассчитывать).
 * domain_connect: запись _domainconnect у зоны; value: узел API провайдера, по нему мы не ходим.
 */
export interface ProbeDomain {
  provider:
    | "beget" | "timeweb" | "regru" | "regru_hosting" | "selectel" | "nic_ru" | "yandex360" | "cloudflare"
    | "unknown" | "no_data";
  ns: string[];
  zone: string | null;
  legacy: boolean;
  reason: "dns_unavailable" | "zone_not_found" | "zone_step_limit" | "compound_zone" | "too_many_ns" | null;
  domain_connect: { status: "found" | "not_found" | "no_data"; value: string | null };
}

/**
 * found: блог найден (via: link, sitemap, wp_json; url может быть null у WordPress без ссылки). subdomain_found:
 * blog.<домен> разрешается в адрес (сайт по нему не открывался). none: проверено, признаков нет. no_data: не удалось проверить.
 */
export interface ProbeBlog {
  status: "found" | "subdomain_found" | "none" | "no_data";
  url: string | null;
  via: "link" | "sitemap" | "wp_json" | "subdomain" | null;
}

/** Поля брифа по docs/ARCHITECTURE.md, «Бриф клиента». Сохранение частями. */
export const BRIEF_FIELDS = [
  "company",
  "services",
  "price_note",
  "experience",
  "sources",
  "topic",
  "audience",
  "regions",
  "competitors",
  "tone",
  "banned_words",
  "facts",
  "goal",
  "channels",
  "contact_name",
  "contact_phone",
  "contact_email",
] as const;
export type BriefField = (typeof BRIEF_FIELDS)[number];
/** Каналы публикации помимо сайта (Issue #327, решение 106): те же коды, что в app/echo_api/brief.py (CHANNELS) и scripts/check_articles.py. Сайт есть всегда. */
export const BRIEF_CHANNELS = ["tg", "max", "vk", "ok", "dzen"] as const;
export type BriefChannel = (typeof BRIEF_CHANNELS)[number];
export type BriefData = Partial<Record<BriefField, string>>;
export interface Brief {
  data: BriefData;
  updated_at: string | null;
}

/** Облачный бриф (Issue #96): что прочтет ИИ-автор. sha это brief_sha карточки статьи (первые 12 знаков sha256 текста).
 * findings: находки автопроверки ПДн по полям, без самих фрагментов; ready: обязательные поля есть и находок нет. */
export interface BriefPublicFinding {
  field: BriefField;
  kind: string;
}
export interface BriefPublic {
  text: string;
  /** brief_sha карточки статьи: первые 12 знаков sha256 текста, для показа. */
  sha: string;
  /** Полный sha256: им подтверждаются просмотр и выгрузка (короткий хеш подбирается). */
  full_sha: string;
  findings: BriefPublicFinding[];
  missing: BriefField[];
  ready: boolean;
  approved: boolean;
  approved_at: string | null;
  exported_sha: string | null;
  exported_at: string | null;
  /** Есть действующая или исполненная заявка клиента на удаление данных (new, approved, done): просмотр и выгрузка закрыты (решение 80). */
  deletion_pending: boolean;
  /** Версия схемы выгрузки (состав и порядок разделов, решение 87); null: сервер не прислал. */
  schema_version: number | null;
  /** Куда сохранить выгруженный файл: content/<slug клиента>/brief-public.md (Issue #320); null: сервер не прислал. */
  path: string | null;
}

/** Получатель выгрузки облачного брифа (решение 87): только из списка сервера, значения по умолчанию нет. */
export type BriefRecipient = "ech-content" | "ech";
export const BRIEF_RECIPIENTS: readonly BriefRecipient[] = ["ech-content", "ech"];
/** Строка журнала выгрузки: что ушло (хеш, версия схемы, поля без значений), кому, кто разрешил, удалена ли копия. Люди только по id. */
export interface BriefExportItem {
  id: string;
  sha: string;
  schema_version: number;
  fields: BriefField[];
  recipient: BriefRecipient;
  recipient_label: string;
  path: string;
  approved_at: string | null;
  exported_at: string;
  copy_deleted_at: string | null;
}
export interface BriefExports {
  /** Отметку «Копия удалена» ставит только super_admin: остальным кнопка не показывается (сервер проверит сам). */
  can_mark: boolean;
  schema_version: number;
  recipients: { id: BriefRecipient; label: string }[];
  /** Сколько выгруженных копий не отмечены удаленными у получателя. */
  outstanding: number;
  items: BriefExportItem[];
}

/** Статусы статьи: docs/ARCHITECTURE.md. */
export type ArticleStatus =
  | "draft"
  | "in_review"
  | "approved"
  | "scheduled"
  | "awaiting_merge" // запрос на слияние (PR) в репозитории сайта открыт или слит, страницы еще нет (решение 131)
  | "awaiting_page" // статья записана в блог на Тильде (Issue #807) или передана в блог на поддомене (Issue #620), страница еще не подтверждена
  | "published"
  | "revision_requested"
  | "rejected"
  | "failed"
  | "withdrawn"; // снята: в main status: draft или файла нет (решение 84): решить нельзя до нового импорта

/** Отчет бесплатного аудита в кабинете (Issue #203): GET /api/audit/reports. totals: null, пока проверка не закончилась (нет данных, не ноль). */
export type AuditStatus = "queued" | "running" | "done" | "failed";
export type AuditCheckStatus = "ok" | "problem" | "no_data";
export interface AuditTotals {
  checks: number;
  ok: number;
  problems: number;
  no_data: number;
}
export interface AuditReportSummary {
  id: string;
  domain: string;
  domain_display: string;
  status: AuditStatus;
  /** Как ответил сайт: ok, bad_response, bot_check, unavailable; у идущей проверки null. */
  site_status: string | null;
  created_at: string;
  checked_at: string | null;
  claimed_at: string | null;
  totals: AuditTotals | null;
  /** Оценки SEO и GEO (v2), null, пока отчет не готов. */
  scores?: AuditSummary["scores"] | null;
}
export interface AuditCheck {
  id: string;
  group: string;
  title: string;
  status: AuditCheckStatus;
  summary: string;
  detail?: string;
  fix?: string;
  /** Контракт v2: важность проблемы (у остальных статусов null или нет). */
  severity?: AuditSeverity | null;
}
export type AuditSeverity = "error" | "warning" | "info";
/** Оценка Echo AI по перечню проверок (не оценка Google или Яндекса). value null: данных мало, причина в explain. */
export interface AuditScore {
  value: number | null;
  basis: string | null;
  explain: string[];
}
export interface AuditSummary {
  scores: { seo: AuditScore; geo: AuditScore };
  counts: { errors: number; warnings: number; info: number };
  top_problems: { id: string; title: string; severity: AuditSeverity }[];
  note: string;
  /** false: страницы еще проверяются, оценка предварительная. */
  final: boolean;
}
export interface AuditPageIssue {
  id: string;
  title: string;
  severity: AuditSeverity;
  count: number;
  of?: number;
  /** Пути страниц и совет: только после заявки. */
  pages?: string[];
  fix?: string;
}
/** Проверка страниц сайта. scope first_10: открыта часть (первые 10 страниц), all: все проверенные (после заявки). */
export interface AuditPages {
  status: string;
  reason: string | null;
  stop: string | null;
  scope: "all" | "first_10";
  checked: number;
  total: number;
  partial: boolean;
  issues: AuditPageIssue[];
}
export interface AuditPending {
  id: string;
  title: string;
}
/** GET /api/audit/reports/{id}: отчет клиента (полный только после заявки, иначе открытая треть). Ключа отчета и данных заявки в ответе нет. */
export interface AuditReportDetail extends Omit<AuditReportSummary, "totals"> {
  error: { code: string; message: string } | null;
  /** true, пока клиент не оставил контакт (решение 59 действует всегда): полного отчета нет, есть открытая треть. */
  locked: boolean;
  /** Открытая треть: самые заметные проверки без пояснений и советов; totals по всем проверкам. Только при status done. */
  preview: { checks: AuditCheck[]; totals: AuditTotals & { shown?: number; hidden?: number } } | null;
  full: { checks: AuditCheck[]; pending: AuditPending[]; totals: AuditTotals } | null;
  /** open: принимаются ли сейчас контакты (сбор может быть выключен до утверждения юридических текстов). */
  lead: { open: boolean };
  /** Контракт v2 (решение 71): оценки и сводка, проверка страниц, ход обхода. Старые отчеты: null или нет полей. */
  summary?: AuditSummary | null;
  pages?: AuditPages | null;
  progress?: { stage: string; pages_checked: number | null; pages_total: number | null } | null;
  poll_after_ms?: number;
}
/** POST /api/audit/claim/check: что будет привязано (ничего не записывается). already: отчет уже в этом кабинете. */
export interface AuditClaimCheck {
  already: boolean;
  report: { domain: string; domain_display: string; status: AuditStatus; created_at: string; checked_at: string | null };
}
/** POST /api/audit/claim: claimed=false, если отчет уже был привязан к этому клиенту. */
export interface AuditClaim {
  claimed: boolean;
  report: AuditReportSummary;
}

/** ПРЕДЛОЖЕНИЕ: в CABINET.md раздела про статьи нет. GET /api/articles. */
export interface ArticleSummary {
  id: string;
  slug: string;
  title: string;
  status: ArticleStatus;
  /** Планируемая или фактическая дата публикации (ISO), если есть. */
  publish_at: string | null;
  updated_at: string;
  /**
   * Есть ли куда выйти (Issue #574): только у утвержденной и запланированной статьи, у остальных null. Нет поля (старый ответ)
   * = нет данных, «выйдет» тогда не отменяем. kind: чем должен быть доступ у этого сайта; reason: no_access (доступа и блога нет),
   * needs_attention (проверка доступа WordPress не прошла или он относится к другому адресу), engine_unknown (доступ WordPress есть, а движок сайта не определен), engine_changed (доступ WordPress есть, а движок сайта другой известный). У статьи на ручной публикации null.
   */
  publish_target?: PublishTarget | null;
  /**
   * Состояние строки сайта канала «репозиторий сайта» (решение 131). awaiting: PR открыт (merged false), слит (merged true) или состояние неизвестно (merged null: причина строки о PR не говорит), ждем выкладку
   * сайта (merged true); pr_url null, если доступ отключен (нет данных). published_note: статья вышла не согласованной версией
   * (owner_edited: владелец сайта поправил текст в PR, version_unchecked: версию нечем сравнить). Нет поля или null: ничего
   * особенного.
   */
  site_state?: ArticleSiteState | null;
  /** Статья на рассмотрении выйдет без решения клиента: включено автоматическое принятие. Нет поля: решение нужно. */
  auto_accept?: boolean;
  /** Дата наступила, но перед первой статьей ждем числа сайта для исходного среза (решение 1313). Нет поля: не ждем. */
  waits_numbers?: boolean;
  /** Почему готовая статья не выйдет сама в назначенный день. Нет поля: ничего не мешает. */
  stopped?: ReleaseStop | null;
  /** Только в карточке статьи и только при stopped: index. */
  stopped_index?: IndexStop | null;
  /** Только в списке: где у статьи есть текст и что с ним. Пусто: статья вышла или снята. Нет поля: прежний сервер. */
  channels?: PlanChannel[];
}
/** Что держит выход статей на сайт (app/echo_api/release_stop.py). */
export type ReleaseStop = "held" | "paused" | "place" | "setup" | "index" | "publisher" | "merge";
/** Подробность причины index (release_stop.index_detail): почему, идет ли проверка (needs_google: стоит из-за доступа к Google, starts_itself: включится сама ближайшим проходом), день следующей (ГГГГ-ММ-ДД), принимает ли потом запрос человек. */
export interface IndexStop {
  why: "share" | "recent" | "both" | "low" | "unchecked" | "stale" | "no_data";
  checking: boolean;
  needs_google: boolean;
  starts_itself: boolean;
  next_check: string | null;
  then_merge: boolean;
}
/** enabled: статьи выходят без решения клиента. turned_off: режим выключен явно, сам он не включится. can_enable: включить может владелец проекта. */
export interface AutoAccept {
  enabled: boolean;
  turned_off: boolean;
  can_enable?: boolean;
  stopped?: ReleaseStop | null;
  stopped_index?: IndexStop | null;
}
export type ArticleSiteState =
  // held: PR держит запрет новых статей (docs/PAGE-WATCH.md, раздел 3), сольем сами
  | { kind: "awaiting"; merged: boolean | null; pr_url: string | null; held?: boolean }
  // страница не открылась; place: блог на Тильде (по умолчанию) или на поддомене; mismatch: открылась, но текст не тот; stuck: решает команда (Тильда 6 часов, поддомен 48 часов)
  | { kind: "awaiting_page"; place?: "tilda" | "blog"; mismatch: boolean; stuck: boolean }
  | { kind: "published_note"; note: "owner_edited" | "version_unchecked" };
export interface PublishTarget {
  ready: boolean;
  kind: "wordpress" | "blog" | "repo" | "tilda"; // tilda: наша учетка пишет в поток блога на Тильде (Issue #807)
  /**
   * format_pending: доступ к репозиторию сайта сохранен, формат статьи еще не подтвержден (чей ход: format_wait).
   * place_unknown: клиент не ответил, где выходят статьи (решение 768). manual_section: статьи выходят в разделе сайта, куда их
   * ставит сам клиент (блок «Публикация статьи», решение 94): это не «нет доступа». place_conflict: подключенный канал kind
   * (блог на поддомене или репозиторий) спорит с ответом клиента, публикатор ждет, пока лишний канал не отключат. server_pending: Тильда подключена, а учетка на сервере еще не объявлена (ECHO_TILDA_SERVER), выход не обещаем.
   */
  reason: "no_access" | "needs_attention" | "engine_unknown" | "engine_changed" | "format_pending" | "place_unknown" | "manual_section" | "place_conflict" | "server_pending" | null;
}
/** ПРЕДЛОЖЕНИЕ. GET /api/articles/{id}. Текст в простом виде: абзацы и заголовки, без HTML. */
export interface ArticleDetail extends ArticleSummary {
  meta_description: string;
  /** Блоки: h2, h3, p, ul, table, image. Текст без разметки, экранируется при показе. */
  blocks: ArticleBlock[];
  /** Обложка записи (Issue #806): файл берется методом getArticleMedia. null: обложки нет. */
  cover: ArticleCover | null;
  /** Комментарий клиента к последней просьбе о правках. */
  client_comment: string | null;
  /** Медицина, право, финансы или безопасность: сама статья не выйдет, решает клиент. */
  sensitive?: boolean;
  /** Тема статьи не записана (импорт до решения 1277, пока файл не прочитан повторно): нельзя сказать, что она не о медицине, праве, финансах или безопасности. */
  topic_unmarked?: boolean;
  /** Версия текста, которую видит клиент. Решение уходит с ней (сервер: 400 version_required без нее). */
  content_sha256: string;
  /** Анонсы статьи в каналах клиента (Issue #1131): что уйдет само, вышло или снято. Нет поля: прежний сервер. */
  announcements?: Announcement[];
  /** Черновик статьи на сайте, который клиент может переделать. null: статья уже ушла. Нет поля: прежний сервер. */
  site_draft?: PostDraft | null;
  /** Картинка статьи по описанию клиента: ее видно на странице и в карточке ссылки у ВКонтакте и Threads. null: статья уже ушла. Нет поля: прежний сервер. */
  site_picture?: PostPictures | null;
  /** Дзен принял ленту: статью он берет с сайта, отдельного текста нет. */
  to_dzen?: boolean;
  /** Подписи статьи: сайт и, если Дзен берет статьи лентой, Дзен. Нет поля: прежний сервер. */
  site_calls?: PageCallInfo[];
  /** Описания картинок, которые клиент сохранил: одни на весь проект. */
  picture_templates?: PictureTemplate[];
}
export interface PictureTemplate { id: string; name: string; text: string }
/** Картинка поста Telegram или статьи (publishing/pictures.py). current: какая стоит, null: та, что была до просьб. original: ее слова или подпись, null: ее не было. */
export interface PostPictures {
  can_draw: boolean;
  left: number;
  current: string | null;
  original: string | null;
  busy: boolean;
  versions: { id: string; ask: string }[];
  /** Промпт публикации. null: не сохраняли, действует стиль площадки default. Нет поля: прежний сервер. */
  prompt?: { style: string; scene: string } | null;
  default?: string | null;
}
/** text: призыв этого поста; fits false: в пост не поместился, выйдет без него; common: призыв для всех постов сети; last: прошлый призыв, подставить в новый. */
/** Подпись поста. common и every: правило сети (0: сама не ставится). own: у этого поста свое решение, правило на него не действует.
 * number: который это пост в сети, по нему считается «каждый третий»; до выхода по плану. Нет every: прежний сервер. */
export interface AnnouncementCall { text: string; fits: boolean; common: string; last: string; every?: number; own?: boolean; number?: number | null }
/** Подпись статьи на сайте или в Дзене. open: статья еще не ушла. plugin: ее показывает плагин WordPress, нужна версия 1.8.0. to_dzen: ленту собирает сам сайт, подпись попадет и в Дзен. */
export interface PageCallInfo extends AnnouncementCall { channel: string; open: boolean; plugin?: boolean; to_dzen?: boolean }
/** Подпись под именем. */
export interface Signature { id: string; name: string; text: string }
/** Подписи одной сети. rule null: сами не ставятся. template null: текст правила под именем не сохранен. on: посты сюда уходят сами. */
export interface ChannelSignatures {
  channel: string;
  on: boolean;
  to_dzen: boolean;
  templates: Signature[];
  rule: { text: string; every: number; template: string | null } | null;
}
/** state planned: уйдет после выхода статьи, до этого владелец может его снять. body: текст с меткой {{article_url}}. */
export interface Announcement {
  channel: string;
  state: "planned" | "declined" | "no_text" | "publishing" | "published" | "failed" | "unknown";
  body: string | null;
  /** Слова на картинке поста. null: своей картинки у поста нет. Нет поля: прежний сервер. */
  cover?: string | null;
  url: string | null;
  /** Анонс ждет, пока владелец починит подключение канала. */
  waits_channel: boolean;
  /** Вышедший пост можно удалить и опубликовать заново. */
  can_repost?: boolean;
  /** Призыв клиента, уже стоит в body. null: поста нет. Нет поля: прежний сервер. */
  call?: AnnouncementCall | null;
  /** Длина вместе с подписью и предел сети. null: текста нет. Нет поля: прежний сервер. */
  size?: { now: number; max: number } | null;
  /** Дзен повторит этот пост Telegram. */
  to_dzen?: boolean;
  /** Черновик, который клиент может переделать. null: пост уже ушел или не выйдет. Нет поля: прежний сервер. */
  draft?: PostDraft | null;
  /** Картинка по описанию клиента, только у Telegram. null: у этой сети или уже поздно. Нет поля: прежний сервер. */
  picture?: PostPictures | null;
}
/** Платная переделка черновиков: выключатель и расход месяца (суперадмин). */
export interface DraftRewriteState {
  enabled: boolean;
  has_key: boolean;
  month_kop: number;
  asks: number;
  clients: number;
  client_cap_kop: number;
  client_asks: number;
  /** Картинки по описанию. kop: наибольшая цена одной в день включения. Нет поля: прежний сервер. */
  pictures?: { enabled: boolean; kop: number | null };
}
/** Черновик поста (publishing/rewrite.py). edited: клиент менял текст, без approved пост не выйдет. */
export interface PostDraft {
  sha: string | null;
  edited: boolean;
  approved: boolean;
  /** Переделка доступна: есть ключ и обслуживание. */
  can_rewrite: boolean;
  /** Осталось просьб в этом месяце. */
  left: number;
  busy: boolean;
  /** По порядку. ask пуст у исходного текста. note: почему приглашение из просьбы не добавлено (коды призыва). */
  versions: { id: string; ask: string; current: boolean; note: string | null }[];
  /** Новый вариант, о котором клиент еще не решил, и прежний текст для сравнения: у поста before, у статьи title и blocks. null: решать нечего. Нет поля: прежний сервер. */
  offer?: { before?: string; title?: string; blocks?: ArticleBlock[] } | null;
}
/** content_sha256: версия из карточки. Сервер отвечает 409 stale_version, если текст успел измениться. */
/** Блок карточки. table: rows по строкам, header = первая строка заголовок. Адреса ссылок идут в скобках в тексте. */
export type ArticleBlock =
  | { type: "h2" | "h3" | "p" | "ul"; text: string | string[] }
  | { type: "table"; header: boolean; rows: string[][] }
  /** Картинка статьи (Issue #806): name это имя файла для getArticleMedia, alt подпись для поиска и людей. */
  | { type: "image"; name: string; alt: string; width: number; height: number };
export interface ArticleCover { name: string; alt: string; width: number; height: number }
export type ArticleDecisionBody =
  | { decision: "approve" }
  | { decision: "request_revision"; comment: string }
  | { decision: "reject"; comment: string };
export type ArticleDecision = ArticleDecisionBody & { content_sha256: string };

/** Ручная публикация (Issue #317). GET /api/articles/{id}/manual: строки сайта и ручных каналов (MAX, ВКонтакте, Одноклассники, Дзен). */
export interface ManualRow {
  channel: string;
  /** auto: публикует сервер по расписанию; manual: публикует человек. */
  mode: "auto" | "manual";
  status: string;
  url: string | null;
  published_at: string | null;
  /** Текст можно выдать прямо сейчас (проверено на сервере). */
  ready: boolean;
  /** Строку сайта можно взять на ручную публикацию. */
  can_take: boolean;
  /** Строку сайта можно вернуть автоматике: текст еще не выдавался. */
  can_release: boolean;
  /** Код причины, по которой действие сейчас недоступно (paused, not_approved, withdrawn, site_not_published…). */
  reason: string | null;
}
export interface ManualState {
  paused: boolean;
  rows: ManualRow[];
}
/** POST /api/articles/{id}/manual/{channel}/text: что вставить на сайт или в канал. Выдача пишется в журнал. */
export interface ManualText {
  channel: string;
  title: string;
  meta_description: string;
  body: string;
  format: "html" | "text";
}
/** GET /api/published. Позиций, трафика и показателей здесь нет. */
export interface PublishedItem {
  article_id: string;
  title: string;
  channel: string;
  manual: boolean;
  published_at: string | null;
  url: string | null;
  host: string | null;
  withdrawn: boolean;
  /** Строка записана в блог на поддомене (решение 120); в списке она только после живой проверки страницы (Issue #620). */
  blog?: boolean;
}
export interface PublishedList {
  site_host: string | null;
  items: PublishedItem[];
}

/** Визиты людей из поиска на страницы статей за полное окно Метрики. */
export interface ArticleVisits {
  period: "28" | "90";
  from: string;
  to: string;
  status: "ok" | "no_data";
  reason: string | null;
  /** Визиты, страницу которых Метрика не назвала: больше нуля, и числа статей это «не меньше». */
  unnamed?: number | null;
  items: { article_id?: string; url: string; published_on: string; visits: number | null }[];
}

/** GET /api/published/works (Issue #2070): какие статьи клиента люди чаще находят в поиске, виды словами: «статьи с ценами». early:
    статей, которые были в поиске три месяца, меньше need; quiet: статей хватает, а людей на них мало или статьи одного вида. */
export interface ArticleWorks {
  status: "ok" | "early" | "quiet" | "no_data";
  articles: number;
  need: number;
  more: string[];
  less: string[];
}

/** GET /api/published/results (Issue #453): результаты по вышедшим на сайт статьям. Эффект статье не приписывается. */
export type ResultSpan = "before7" | "after7" | "before28" | "after28";
export interface ResultWindow {
  /** ok: числа есть; no_rows: источник ответил без строк (нет данных, не ноль); pending: отрезок еще не закончился или
   * не прочитан; error: последняя попытка не удалась; unavailable: нет подключения или сайта (см. reason);
   * too_early: прошло меньше min_age_days со дня выхода; support_hidden: режим поддержки, числа Google скрыты. */
  status: "ok" | "no_rows" | "pending" | "error" | "unavailable" | "too_early" | "support_hidden";
  from: string;
  to: string;
  impressions: number | null;
  clicks: number | null;
  /** Доля кликов от показов, проценты. */
  ctr: number | null;
  position: number | null;
  fetched_at: string | null;
  source: string;
  ready_on?: string | null;
  reason?: string;
}
export interface PublishedResultItem {
  publication_id: string;
  article_id: string;
  url: string;
  /** День выхода (UTC), отсюда считаются отрезки. */
  published_on: string;
  age_days: number;
  too_early: boolean;
  indexing: { source: string; state: "in_search" | "not_in_search" | null; checked_at: string | null };
  windows: Record<ResultSpan, ResultWindow>;
  /** Показы и клики Яндекса по адресу статьи: только первые 7 и 28 дней после выхода (до выхода у Яндекса данных нет). Нет поля: старый ответ. */
  yandex_windows?: Record<"after7" | "after28", YandexWindow>;
}
/** Отрезок Яндекса. gap: день отрезка не прочитан окончательным и дочитать нельзя (нет данных, не ноль); unavailable: причина в reason. */
export interface YandexWindow extends Omit<ResultWindow, "status"> {
  status: "ok" | "no_rows" | "gap" | "pending" | "too_early" | "unavailable";
}
export interface PublishedResults {
  google: "ok" | "not_connected" | "action_required" | "no_permission" | "no_site";
  /** Можно ли показывать отрезки Яндекса: ok или причина (not_collected, threshold_unset, not_connected, action_required, no_site). Нет поля: старый ответ. */
  yandex?: string;
  min_age_days: number;
  items: PublishedResultItem[];
}

/** GET /api/articles/{id}/card (Issue #865, пакет «Статьи»): все, что известно о статье, по запросу. Нет данных = null или статус, не ноль. */
export interface ArticleCardBlock {
  source: string;
  /** ok: числа есть; no_data: причина в reason (не собрано, не подключено, статья вышла позже периода, режим поддержки). */
  status: "ok" | "no_data" | "error";
  reason: string | null;
  from: string | null;
  to: string | null;
  fetched_at: string | null;
  stale: boolean | null;
  values: Record<string, number | null>;
  /** Те же числа по всему сайту на той же основе (для доли). */
  site: Record<string, number | null>;
  share: Record<string, number | null>;
  last_error: string | null;
  /** Метрика: цели-заявки не выбраны (not_chosen) или сменились после снимка (no_data). */
  leads_reason?: "not_chosen" | "no_data";
  /** Метрика: визиты и заявки, страницу которых она не назвала (см. ContributionBlock). */
  unnamed?: Record<string, number>;
}
export interface ArticleCardPeriod {
  period: "28" | "90" | "start";
  from: string | null;
  to: string | null;
  reason: string | null;
  google: ArticleCardBlock | { status: "no_data"; reason: string };
  metrika: ArticleCardBlock | { status: "no_data"; reason: string };
}
export interface ArticleHistoryItem {
  at: string | null;
  kind: string;
  by: "client" | "echo";
  text: string;
}
export interface ArticleRecommendation {
  /** numbers: правила видели сохраненные числа статьи; age_only: только возраст и охват (чисел нет или статья не вышла). */
  inputs: "numbers" | "age_only";
  rules_version: number;
  status: "recommendation" | "technical" | "keep" | "observe" | "no_data" | "out_of_scope";
  status_text: string;
  /** Что видно по числам: экран пишет это, когда причины (reason) нет. Нет поля: старый ответ. */
  situation_text?: string | null;
  reason: { code: string; text: string } | null;
  action: { code: string; text: string } | null;
  competing: { code: string; text: string } | null;
  limitations: { code: string; text: string }[];
}
export interface ArticleCard {
  article_id: string;
  title: string;
  status: ArticleStatus;
  withdrawn: boolean;
  published: { channel: string; title: string; url: string | null; published_at: string | null; status: string }[];
  published_on: string | null;
  age_days: number | null;
  url: string | null;
  results: {
    google: PublishedResults["google"];
    yandex: string;
    min_age_days: number;
    /** not_published, withdrawn, not_in_collection (дальше потолка сбора Google) или null. */
    reason: "not_published" | "withdrawn" | "not_in_collection" | null;
    item: PublishedResultItem | null;
  };
  periods: Partial<Record<"28" | "90" | "start", ArticleCardPeriod>>;
  history: ArticleHistoryItem[];
  recommendation: ArticleRecommendation;
  /** none_recorded: журнал правок после выхода не ведется, это не «правок не было». */
  optimizations: { status: "none_recorded"; items: never[] };
  /** Поведение читателей (время, прокрутка, дочтения) собирает отдельный блок (Issue 858). */
  reading: { status: "not_collected" };
}

/** Доля чтения с основанием (Issue 858): percent null = числа нет, reason говорит почему (no_data, zero, small_base). */
export interface ReadingShare {
  key: string;
  percent: number | null;
  label: string | null;
  basis: string;
  base: number | null;
  reason: "no_data" | "zero" | "small_base" | null;
}
export interface ReadingShares {
  scrolled_of_views: ReadingShare;
  read_of_scrolled: ReadingShare;
  read_of_views: ReadingShare;
  seconds_per_view: { key: string; value: number | null; base: number | null; reason: ReadingShare["reason"]; label: string | null; basis: string };
}
export type ReadingWeekState = "ok" | "not_in_report" | "no_rows" | "not_collected" | "error" | "inconsistent" | "markup_changed" | "shared_address";
export type ReadingMarkup = "echo_v1" | "echo_v2" | "mixed" | "external";
export interface ReadingWeek {
  week_start: string;
  week_end: string;
  state: ReadingWeekState;
  first_week: boolean;
  markup: ReadingMarkup;
  tz: string | null;
  error: string | null;
  views: number | null;
  full_scroll: number | null;
  full_read: number | null;
  seconds: number | null;
  users: number | null;
  recirculated: number | null;
  /** Состояние отдельных групп показателей: не ok = «нет данных» по времени или по переходам, не ноль. */
  time_state: string | null;
  recirc_state: string | null;
  shares: ReadingShares | null;
  recirculation: ReadingShare | null;
}
export interface ReadingWindow {
  series: { markup: ReadingMarkup; tz: string | null; from: string; to: string } | null;
  weeks_total: number;
  weeks_with_data: number;
  weeks_without_rows: number;
  complete: boolean;
  views: number | null;
  full_scroll: number | null;
  full_read: number | null;
  seconds: number | null;
  shares: ReadingShares | null;
  other_series: { markup: ReadingMarkup; tz: string | null; weeks: number }[];
}
export interface ReadingGoalsPeriod {
  status: "ok" | "no_data";
  reason: string | null;
  from: string | null;
  to: string | null;
  fetched_at: string | null;
  visits: number | null;
  leads: number | null;
  leads_reason: "not_chosen" | "no_data" | null;
  unnamed?: Record<string, number> | null;
}
/** GET /api/articles/{id}/reading: как читают статью по закрытым неделям. Цели отдельно: это входы из поиска, не чтение. */
export interface ArticleReading {
  /** null: у статьи нет вышедшей записи на сайте (reason not_published). */
  publication_id: string | null;
  title: string | null;
  url: string | null;
  published_on: string | null;
  source: string;
  boundary_confirmed: boolean;
  status: "ok" | "no_data";
  reason: string | null;
  weeks: ReadingWeek[];
  window: ReadingWindow;
  goals: { source: string; kind: string; definition: string; periods: Partial<Record<"28" | "90" | "start", ReadingGoalsPeriod>> } | null;
  min_base: number;
}

/** Админка: ключи ИИ (docs/ADMIN.md, серверная часть пишется параллельно). Сам ключ сервер не возвращает никогда: только маску key_hint. */
/** unverified: адрес отвечает и список моделей есть, но он открыт и без ключа, поэтому сам ключ так не проверить. */
export type AiKeyStatus = "unchecked" | "ok" | "unverified" | "failed";
export interface AiKey {
  id: string;
  name: string;
  base_url: string;
  model: string;
  /** Маска вида «…a1b2». Пустая строка: ключ короткий, маски нет. */
  key_hint: string;
  is_primary: boolean;
  status: AiKeyStatus;
  /** Код сбоя проверки (unauthorized, not_found, unreachable, tls, timeout, blocked_address, bad_response, key_unreadable, models_public). */
  check_error: string | null;
  checked_at: string | null;
  /** Сколько моделей отдал шлюз. null = нет данных. */
  models_count: number | null;
  /** Есть ли выбранная модель в списке шлюза. null = нет данных. */
  model_found: boolean | null;
  updated_at: string;
  updated_by: string | null;
}
/** GET /api/admin/ai-keys. fresh_until: до какого времени (ISO) можно менять ключи без повторного входа; null = нужен повторный вход. */
export interface AiKeyList {
  items: AiKey[];
  fresh_until: string | null;
}
export interface AiKeyInput {
  name: string;
  base_url: string;
  model: string;
  key: string;
  is_primary: boolean;
}
/** PATCH: только измененные поля. Смена base_url без нового key сервер отклоняет (400 key_required). */
export type AiKeyPatch = Partial<AiKeyInput>;
/** POST /api/admin/ai-keys/{id}/check. models: id моделей шлюза (до 300), может быть пустым. */
export interface AiKeyCheck {
  item: AiKey;
  models: string[];
}

/** Админка: бот уведомлений Telegram (docs/TELEGRAM-NOTIFY.md, раздел «Админка»). Токена в ответах нет никогда: имя бота и последние 4 знака. */
export type NotifyBotStatus = "unchecked" | "ok" | "failed";
/** state: ok (ответ getWebhookInfo получен), unavailable (Telegram не ответил), key_unreadable (токен не расшифровался), set/failed (после сохранения токена). */
export interface NotifyBotWebhook {
  state: "ok" | "unavailable" | "key_unreadable" | "set" | "failed";
  /** Адрес webhook в Telegram наш. null: нет данных. */
  url_ours: boolean | null;
  pending_update_count: number | null;
  last_error_at: string | null;
  last_error_message: string | null;
}
/** Сервисный ключ ВКонтакте для отчета продаж: сам ключ сервер не отдает. */
export interface VkKeyState {
  configured: boolean;
  key_hint: string;
  updated_at: string | null;
}
/** Нейросеть в выборе замера. client_kop: цена одного замера одного клиента сверху, копейки. */
export interface AiProbeSystem {
  system: string;
  title: string;
  /** search: ответ с поиском и ссылками; model: только знания модели. */
  kind: "search" | "model";
  key: "ok" | "failed" | "missing";
  /** Что вписать в «Ключи ИИ»: адрес API и поле «Модель». */
  key_url: string;
  key_model: string;
  chosen: boolean;
  client_kop: number;
}
export interface AiProbeClient {
  id: string;
  name: string;
  site: string;
  approved: boolean;
  draft: boolean;
  last_done: string | null;
}
/** GET /api/admin/ai-probe: платный замер нейросетей (Issue #662). Деньги в копейках. */
export interface AiProbeState {
  /** Режим сервера: платный замер возможен только при live. */
  server_on: boolean;
  /** Суперадмин включил замер. */
  launched: boolean;
  per_month: 1 | 2;
  budget_short: boolean;
  /** Клиентов с утвержденными вопросами: на них считается сумма месяца. */
  clients: number;
  client_cap_kop: number;
  limit_kop: number;
  spent_kop: number;
  systems: AiProbeSystem[];
  client_list: AiProbeClient[];
}
export interface AiProbeLaunch {
  systems: string[];
  per_month: 1 | 2;
  /** Сумма с экрана: сервер включит замер, только если она равна его расчету. */
  month_kop: number;
}
export interface AiPanelIssue {
  code: string;
  key: string | null;
  keys: string[];
  value: string | null;
}
/** Калитка индексации клиента: итог последнего расчета и пороги. closed_since держится и тогда, когда данных стало мало. */
export interface IndexGate {
  enabled: boolean;
  min_share: number;
  min_pages: number;
  custom: { min_share: number | null; min_pages: number | null };
  defaults: { min_share: number; min_pages: number };
  limits: { min_share: [number, number]; min_pages: [number, number] };
  min_age_days: number;
  fresh_days: number;
  reopen_margin: number;
  state: "open" | "closed" | "insufficient" | null;
  reason: string | null;
  sample: number | null;
  in_search: number | null;
  no_data: number | null;
  share: number | null;
  evaluated_at: string | null;
  closed_since: string | null;
  publishing_paused: boolean;
  pause_reason: string;
  /** Тестовый, архивный, скрытый, не выданный или остановленный проект: ночного расчета и сообщений команде нет. */
  silent: boolean;
}
/** Список вопросов клиента к нейросетям в админке. */
export interface AiPanelDraft {
  version: number;
  questions: { key: string; kind: "general" | "branded"; text: string }[];
  brands: string[];
  domains: string[];
  competitors: { label: string; names: string[]; domains: string[] }[];
  /** Мешает утвердить. */
  problems: AiPanelIssue[];
  /** Замечания, утвердить можно. */
  warnings: AiPanelIssue[];
}
export interface AiPanelAdmin {
  approved: AiPanelDraft | null;
  draft: AiPanelDraft | null;
}
/** Приложение Echo AI в Meta для Threads: секрет сервер не отдает. */
export interface ThreadsAppState {
  configured: boolean;
  app_id: string | null;
  updated_at: string | null;
  /** Адрес возврата, который вписывают в приложение Meta. */
  redirect_uri: string;
}
export interface NotifyBot {
  configured: boolean;
  /** Имя бота с @ (например @echo_ai_publisher_bot). null: бот не настроен. */
  bot: string | null;
  /** Маска вида «…a1b2». */
  key_hint: string;
  status: NotifyBotStatus;
  check_error: string | null;
  updated_at: string | null;
  /** null: состояние webhook не запрашивали или нет данных. */
  webhook: NotifyBotWebhook | null;
}

/** Админка: чат оповещений команды (решение 1228). Id чата и кода в ответах нет: тип чата и время. */
export interface TeamAlertChat {
  linked: boolean;
  chat_type: "private" | "group" | "supergroup" | null;
  /** Номер темы группы; null: общий чат. */
  topic: number | null;
  /** Названия в Telegram; null: бот их еще не узнал (узнает из «Отправить проверку» и при выборе темы). */
  chat_title: string | null;
  topic_name: string | null;
  /** Открывает тему в Telegram; только суперадмину. */
  topic_url: string | null;
  linked_at: string | null;
  /** Выдан код, который еще не погашен и не истек. */
  code_pending: boolean;
  code_expires_at: string | null;
  /** Задан старый ручной TELEGRAM_ALERT_CHAT_ID на сервере (запасной путь). */
  env_fallback: boolean;
}
/** Ссылки со вшитым одноразовым кодом: показывать только как кнопки, текстом код не выводить. */
export interface TeamAlertCode {
  link: string;
  group_link: string;
  expires_at: string;
}

/** Ссылки привязки чата приходов: в личный чат и в группу. */
export type BankCode = { link: string; group_link: string; expires_at: string };

/** Админка: сообщения о приходах на счет компании (Issue #1595). Сумм, токена и полных номеров счетов в ответах нет. */
export interface BankIncome {
  /** Адрес нашего сервера: банк просит его при выпуске токена. */
  server_ip: string;
  configured: boolean;
  key_hint: string;
  linked: boolean;
  /** Чат приходов: группа, а не личный. */
  group: boolean;
  /** Номер темы группы; null: общий чат. */
  topic: number | null;
  code_pending: boolean;
  show_payer: boolean;
  error: string | null;
  ok_at: string | null;
  /** Чат отключен: с какого времени приходы никуда не ушли. null: чат подключен или его еще не было. */
  missed_since: string | null;
  /** Три независимых выбора. picked: получаем операции, shown: счет виден в «Финансах», notify: бот пишет о приходах. */
  accounts: { key: string; name: string; last4: string; error: string | null; picked: boolean; shown: boolean; notify: boolean }[];
  /** Только в ответе на сохранение токена: что бот прочитал за неделю. shape: вид непонятого, без значений. */
  checked?: { incomes: number; unclear: number; shape: string };
  /** Только в ответе на сохранение токена: счета другой компании, чат сброшен. */
  chat_dropped?: boolean;
}

/** Ключи счетов банка: операции каких получать, какие показывать в «Финансах», о каких писать в Telegram. */
export type BankPick = { keys: string[]; show: string[]; notify: string[] };

/** Кабинет: уведомления клиенту в Telegram (docs/TELEGRAM-NOTIFY.md, раздел «API кабинета»). Только владелец клиента. */
export type NotifyFrequency = "daily1" | "daily2" | "daily3" | "weekly";
export type NotifyKind = "published" | "awaiting" | "connections" | "weekly_report" | "monthly_report" | "positions";
export type NotifyPurpose = "private" | "group" | "channel";
export type NotifyChatStatus = "active" | "stopped" | "blocked" | "unlinked";
export interface NotifyChat {
  id: string;
  chat_type: "private" | "group" | "supergroup" | "channel";
  /** Название группы или канала. У личного чата пусто: имя человека не храним. */
  title: string | null;
  status: NotifyChatStatus;
  status_reason: string | null;
  /** Остановлен или заблокирован: вернуть можно только новым кодом. */
  needs_relink: boolean;
  frequency: NotifyFrequency;
  kinds: NotifyKind[];
  consent_at: string | null;
  paused: boolean;
  linked_at: string;
  last_sent_at: string | null;
}
export interface NotifyKindInfo {
  kind: NotifyKind;
  available: boolean;
}
export interface NotifyOverview {
  configured: boolean;
  bot: string | null;
  frequencies: NotifyFrequency[];
  kinds: NotifyKindInfo[];
  max_chats: number;
  chats: NotifyChat[];
}
/** POST /api/notify/telegram/codes. Код виден один раз: потом его не восстановить. link: для канала пусто (код публикуют в канале). */
export interface NotifyCode {
  code: string;
  link: string | null;
  purpose: NotifyPurpose;
  expires_at: string;
  /** Текст инструкции с сервера (для канала содержит код). */
  instruction: string;
}
export interface NotifyChatPatch {
  frequency?: NotifyFrequency;
  kinds?: NotifyKind[];
  paused?: boolean;
}

/** GET /auth/methods: какие способы входа включены на сервере. */
export interface AuthMethods {
  yandex: boolean;
  email: boolean;
  /** Вход по почте и паролю (Issue #889): работает поверх входа по почте. Нет в ответе = false. */
  password?: boolean;
}
/** POST /auth/email/verify: created = аккаунт создан этим входом; password_offer = можно сразу предложить пароль. */
export interface EmailLoginResult {
  created: boolean;
  password_offer: boolean;
}
/** GET /api/account/login-methods (Issue #889): способы входа человека для настроек. */
export interface LoginMethods {
  yandex: { linked: boolean; login: string | null };
  email: { address: string | null };
  password: { set: boolean; set_at: string | null };
  available: { email: boolean; password: boolean };
  /** Админ без приложения для кодов: пароль ему не задается и не дает входа (решение 900). */
  password_needs_totp: boolean;
  /** До какого времени можно менять способы входа без текущего пароля; null = нужен новый вход. */
  fresh_until: string | null;
  can_unlink: { yandex: boolean; email: boolean };
}
/** Сеанс человека из GET /api/account/sessions. method: yandex, email, password, merge; null у сеансов до Issue #889. */
export interface AccountSession {
  id: string;
  current: boolean;
  method: string | null;
  device: string | null;
  created_at: string | null;
  last_seen_at: string | null;
}
/** Ответ на запрос кода из письма: через сколько секунд можно запросить новый код и сколько секунд код действует. */
export interface EmailCodeSent {
  resend_after: number;
  expires_in: number;
}
/** Админка: админы и регистрация (только super_admin). Логин сервер нормализует сам: интерфейс только обрезает пробелы. */
export interface AdminUser {
  id: string;
  login: string;
  display_name: string;
  platform_role: "admin" | "super_admin";
  /** Последний вход (ISO). null = не входил. */
  last_login_at: string | null;
  /** Это текущий пользователь: себе права менять нельзя. */
  is_me: boolean;
  /** Вход отключен суперадмином: сессий нет, войти нельзя, роль и доступы сохранены. */
  disabled: boolean;
  /** Приложение-аутентификатор подключено (Issue #64). Без него админка этому человеку закрыта. */
  totp: boolean;
  /** Ключи разделов, открытых пользователю. У суперадмина: все разделы каталога. */
  sections: string[];
  /** Сайты клиентов, которые за ним числятся (url пустой, если адреса еще нет): без прав админа он остался бы их владельцем (docs/ADMIN.md, раздел 2б). */
  projects: { id: string; name: string; url: string }[];
}
/** Раздел админки из каталога сервера: тексты label и hint приходят с сервера. */
export interface AdminSection {
  key: string;
  label: string;
  hint: string;
  /** Открыт новому админу по умолчанию. */
  default_for_admin: boolean;
  /** false: раздел только у суперадмина, выдать его нельзя. */
  grantable: boolean;
}
/** Приглашение клиента из раздела «Клиенты» (миграция 0083). status: invited (действует), expired (срок вышел),
 * registered (клиент зарегистрировался; client_id null, если аккаунт с тех пор удален или объединен). */
export type ClientInviteStatus = "invited" | "expired" | "registered";
export type ClientInviteMailStatus = "accepted" | "unknown" | "rejected" | "disabled" | "rate_limited" | "inactive";
export interface ClientInvite {
  needs_payment_link?: boolean;
  id: string;
  email: string;
  company: string | null;
  site_url: string | null;
  plan_title: string | null;
  /** Решение 945, п. 7: контакт клиента (при регистрации переносится в контакт клиента) и внутренний комментарий. */
  contact_name: string | null;
  contact_phone: string | null;
  note: string | null;
  /** Условия пакета из приглашения (null без тарифа); цена только тому, кто назначает тарифы, иначе поля нет (undefined). */
  kind: PackageKind | null;
  price_minor?: number | null;
  term_months: number | null;
  trial_days: number | null;
  start_mode: InviteStartMode | null;
  start_on: string | null;
  package_applied_at: string | null;
  status: ClientInviteStatus;
  created_at: string;
  created_by: string | null;
  expires_at: string;
  registered_at: string | null;
  client_id: string | null;
  client_name: string | null;
  /** Где клиент сейчас: этап подключения или ready. null: клиента нет или ответ незнакомый. */
  stage: ClientStage | "ready" | null;
  mail_status: ClientInviteMailStatus | null;
  mail_sent_at: string | null;
  mail_count: number;
  can_resend: boolean;
  resend_after: string | null;
}
/** Начало обслуживания по тарифу из приглашения: с регистрации, после активации админом, с даты (не раньше регистрации). */
export type InviteStartMode = "signup" | "admin" | "date";
export interface ClientInvitePlan {
  id: string;
  title: string;
  articles_per_month: number;
  term_months: number;
  price_minor: number | null;
}
export interface PreparedClient {
  id: string;
  name: string;
  slug: string;
}
export interface ClientInviteList {
  paid_only?: boolean;
  prepared?: PreparedClient[];
  items: ClientInvite[];
  can_set_plan: boolean;
  plans: ClientInvitePlan[];
  ttl_days: number;
  fresh_until: string | null;
  /** Регистрация «закрыта», а смотрящий не суперадмин: его приглашение не откроет регистрацию до смены режима. */
  signup_closed: boolean;
}
export interface ClientInviteInput {
  prepared_client_id?: string;
  seen?: SeenTerms;
  email: string;
  company?: string;
  site_url?: string;
  plan_id?: string;
  contact_name?: string;
  contact_phone?: string;
  note?: string;
  kind?: PackageKind;
  price_minor?: number;
  months?: number;
  trial_days?: number;
  start_mode?: InviteStartMode;
  start_on?: string;
}

export type AdminInviteMailStatus = "accepted" | "unknown" | "rejected" | "disabled" | "rate_limited" | "no_email" | "inactive" | "not_recorded";
/** Приглашение админа: права появятся при первом входе. Действует до expires_at (7 дней). */
export interface AdminInvite {
  id: string;
  login: string;
  created_at: string;
  expires_at: string;
  /** Прием почтовым сервисом, не подтверждение доставки; старый API может не вернуть поле. */
  mail_status?: AdminInviteMailStatus;
}
/** GET /api/admin/admins. fresh_until: до какого времени (ISO) можно менять без повторного входа (конец сессии);
 * null = нужен повторный вход. */
export interface AdminTeam {
  items: AdminUser[];
  invites: AdminInvite[];
  /** Каталог разделов в порядке показа. */
  catalog: AdminSection[];
  fresh_until: string | null;
}
/** POST /api/admin/admins: 200 granted (пользователь уже есть) или 201 invited (пользователя еще нет). */
export type AdminGrantResult = { result: "granted"; item: AdminUser } | { result: "invited"; invite: AdminInvite };

/** closed: закрыта, allowlist: по списку, open: открыта всем. */
export type SignupMode = "closed" | "allowlist" | "open";
export interface SignupAllowItem {
  id: string;
  login: string;
  created_at: string;
  /** Когда человек зарегистрировался по этому разрешению. null = еще нет. */
  used_at: string | null;
}
/** GET и PUT /api/admin/signup. mode_source: откуда режим (interface: выбран здесь, server: задан ECHO_SIGNUP). */
export interface SignupSettings {
  paid_only?: boolean;
  mode: SignupMode;
  mode_source: "interface" | "server";
  /** Сколько логинов разрешено в настройках сервера (их здесь не видно). */
  server_allowlist_count: number;
  allowlist: SignupAllowItem[];
  fresh_until: string | null;
}

/** Журнал действий админки (GET /api/admin/audit, раздел audit). detail: только короткие значения, секретов и логинов нет. */
export type AuditValue = string | number | boolean | null;
export interface AuditEntry {
  id: string;
  at: string;
  actor_role: string;
  /** Имя того, кто выполнил действие. null: система или пользователь удален. */
  actor_name: string | null;
  action: string;
  object_id: string;
  detail: Record<string, AuditValue | AuditValue[]>;
}
export interface AuditPage {
  items: AuditEntry[];
  /** id, с которого просить следующую страницу (более старые записи). null: больше нет. */
  next_before: string | null;
}
export interface AuditQuery {
  before?: string;
  action?: string;
}

/** Аудит для продаж (раздел «clients»): проверка сайта потенциального клиента, которую запустил сотрудник. */
export interface SiteAuditStart {
  id: string;
  domain: string;
  /** Когда проверяли сайт, если отчет уже готов. null: проверка запущена. */
  saved_at: string | null;
}

export interface SiteAudit {
  id: string;
  domain: string;
  status: "queued" | "running" | "done" | "failed";
  /** Только у законченной проверки: открылся ли сайт. */
  site_status: string | null;
  /** Кто запустил. null: сотрудник удален. */
  by: string | null;
  created_at: string | null;
  checked_at: string | null;
  pages_checked: number | null;
  pages_total: number | null;
  error: string | null;
  /** Есть что скачать: проверка закончена и сайт открылся. */
  pdf: boolean;
}

/** Личный чат сотрудника с ботом: диагностика сайтов без входа в админку. Id чата и кода в ответах нет. */
export interface SiteBotState {
  linked: boolean;
  /** Выдана ссылка, которую еще не открыли. */
  code_pending: boolean;
  /** Имя бота без @; null: не настроен или пришло негодным. */
  bot: string | null;
}

/** Заявки бесплатного аудита (Issue #202, раздел «leads»). Контакт в списке только замаскирован (@iv***); целиком он
 * приходит отдельным действием «Показать» и в журнал не попадает. */
export type LeadStatus = "new" | "in_work" | "done";
export interface AuditLead {
  id: string;
  domain: string;
  lead_at: string | null;
  /** Когда заявка будет удалена по сроку хранения (365 дней). */
  expires_at: string | null;
  status: LeadStatus | null;
  contact_kind: "telegram" | "phone" | null;
  contact_masked: string | null;
  /** false: ключ шифрования не подошел, контакт показать нельзя, заявку удалить можно. */
  contact_readable: boolean | null;
  consent_version: string | null;
  report_status: string;
  /** "ok": сайт открылся; "unavailable": проверка прошла, но сайт не ответил; null: проверки еще нет. */
  site_status: string | null;
  /** Внесена вручную, а полного отчета нет: проверку сайта можно повторить. */
  can_recheck: boolean;
  checked_at: string | null;
  /** Отчет привязан к клиенту: при удалении убирается только заявка, отчет остается. */
  claimed: boolean;
  /** С какой страницы echo-ai.tech пришли к форме, словами; null: неизвестна. */
  page: string | null;
  /** Номер из нулей (проба команды или ненастоящий контакт): в воронку не входит. */
  test: boolean;
  /** Почта, если человек ее оставил (решение 2088). Адрес целиком приходит вместе с контактом. */
  mail: LeadMail | null;
}
export interface LeadMail {
  masked: string | null;
  /** Письмо с отчетом: failed не ушло, limited предел писем, unknown исход неизвестен. */
  report: "sent" | "failed" | "limited" | "unknown";
  /** Советы и предложения: писать можно только при on (отметил согласие и подтвердил почту кнопкой в письме). */
  news: "none" | "waiting" | "on" | "off";
}
export type LeadContactKind = "telegram" | "phone" | "email";
export interface AuditLeadCounts {
  new: number;
  in_work: number;
  done: number;
  total: number;
}
export interface AuditLeadPage {
  counts_incomplete?: true;
  items: AuditLead[];
  next_before: string | null;
  counts: AuditLeadCounts;
  retention_days: number;
  revoke_working_days: number;
}
export interface AuditLeadQuery {
  status?: LeadStatus;
  before?: string;
}
export interface LeadContact {
  id: string;
  kind: string;
  value: string;
  email: string | null;
}
export interface LeadErase {
  erased: number;
  /** Сколько заявок не удалось прочитать ключом (только удаление по контакту). */
  unreadable: number;
  /** Поиск по контакту остановлен предохранителем: просмотрены не все заявки, повторите поиск. */
  incomplete: boolean;
  working_days: number;
  /** Прошло больше 10 рабочих дней с получения отзыва. */
  overdue: boolean;
}
/** Отписка по письму человека: сколько согласий на письма выключено, заявки остаются. */
export interface LeadMailStop {
  stopped: number;
  unreadable: number;
}
export interface LeadEraseInput {
  reason?: "revocation" | "other";
  /** ГГГГ-ММ-ДД: когда пришел отзыв. Пусто = сегодня. */
  received_on?: string;
}
export interface ConsentCheck {
  key: string;
  text: string;
}
export interface AuditConsent {
  enabled: boolean;
  version: string | null;
  source: "setting" | "none";
  /** Переменная окружения ECHO_AUDIT_CONSENT_VERSION задана, но сбор не включает. */
  env_ignored: boolean;
  key_ready: boolean;
  retention_days: number;
  retention_last_run: string | null;
  retention_fresh: boolean;
  checklist: ConsentCheck[];
  counts: AuditLeadCounts;
  fresh_until: string | null;
  can_edit: boolean;
}

/** Интерфейс, который реализуют и боевой клиент (fetch), и демо (mock). Экраны знают только его. */
/** Подтверждение прав в Вебмастере (GET|POST /api/site/webmaster, docs/CABINET.md). state null: проверок еще не было, нет данных. */
export type WebmasterState = "not_started" | "checking" | "verified" | "failed" | "yandex_error";
export type WebmasterMethod = "META_TAG" | "HTML_FILE" | "DNS";
export interface WebmasterInstructions {
  META_TAG?: { where: string; code: string };
  HTML_FILE?: { where: string; file_name: string; url: string; content: string };
  DNS?: { where: string; record_type: string; value: string };
}
export interface WebmasterStatus {
  site: string | null;
  host_id: string | null;
  host_url: string | null;
  host_mismatch: boolean;
  /** Доступ дан по ссылке, а связь аккаунта с сайтом не доказана: до добавления сайта сотрудник проверяет, чей это аккаунт. */
  unproven?: boolean;
  state: WebmasterState | null;
  method: string | null;
  fail_reason: string | null;
  fail_text: string | null;
  checked_at: string | null;
  instructions: WebmasterInstructions | null;
  /**
   * Только у ответа «Проверить права» (Issue #758): два первых чтения ежедневного сбора: права по списку сайтов и сводка сайта (поиск и диагностику читает только сбор). ok: список подтверждает сайт и сводка получена;
   * refused: отказ (403, сайта нет в Вебмастере, «не подтвержден»), он запомнен; pending: права есть, но данных по сайту у Яндекса еще нет; unknown: Яндекс не ответил, нет данных. null или нет
   * поля: чтения не было (сайт не подтвержден или другой ответ).
   */
  read?: "ok" | "refused" | "pending" | "unknown" | null;
}

/** Блог на поддомене клиента (GET|PUT|DELETE /api/blog, POST /api/blog/check; docs/CLIENT-BLOG.md). dns.status null: проверок не было или DNS не ответил, нет данных. */
export type BlogState = "not_configured" | "disabled" | "unverified" | "blocked" | "ready";
/** Коды неполадок адреса блога. Полноту подсказок сервера (access_site.DNS_FIX) сверяет с этим списком app/tests/test_access_site.py. cname_target_missing, cname_target_wrong и target_caa_blocks: неполадка нашей стороны (решение 129), клиенту ничего менять не нужно. */
export type BlogDnsProblem = "a_missing" | "a_wrong" | "aaaa_present" | "cname_present" | "caa_blocks" | "caa_critical" | "cname_target_missing" | "cname_target_wrong" | "target_caa_blocks";
export interface BlogRecord {
  type: string;
  name: string;
  value: string;
}
export interface BlogView {
  configured: boolean;
  state: BlogState;
  /** Версия настроек, которые показывает ответ: ее же передают запись и выключение (409 blog_changed, если уже другая). */
  version: string | null;
  site_url: string | null;
  suggested_host: string | null;
  enabled: boolean;
  host: string | null;
  description: string;
  metrika_id: string | null;
  indexable: boolean;
  /** cname есть только при включенном основном пути «одна запись» (primary_records = "cname"); a и txt это запасной путь. */
  records: { cname?: BlogRecord; a: BlogRecord; txt: BlogRecord } | null;
  primary_records: "cname" | "a_txt";
  /** method: чем подтверждено владение; null у подтвержденных до решения 129 (там записи A и TXT). */
  ownership: { verified: boolean; verified_at: string | null; method: "txt" | "cname" | null };
  dns: { status: "ok" | "problem" | null; problems: string[]; checked_at: string | null };
  issues: string[];
  /** Запись домена не появилась за 48 часов с выдачи. false и тогда, когда проверки еще не было. */
  record_overdue?: boolean;
  /** Страница статьи блога уже открывалась по https (живая проверка). false: проверки не было. */
  opens_https?: boolean;
}
export interface BlogInput {
  /** BlogView.version с экрана. Нет: сервер не сверяет. */
  version?: string;
  /** Кнопка «Подключить блог»: ответ «на поддомене» сохраняется вместе с блогом. */
  place?: "subdomain";
  /** У кнопки сказано, что на блог поставим счетчик Метрики сайта: это согласие настройки сайта. */
  allow_counter?: true;
  host: string;
  description: string;
  metrika_id: string | null;
  indexable: boolean;
}

export type ClientCommerce = "registered" | "trial" | "active" | "suspended" | "ended" | "internal";
export interface AdminClientPlan {
  title: string;
  kind?: PackageKind;
  started_on?: string;
  /** Последний день обслуживания. */
  ends_on?: string;
  /** Дней до конца включительно; 0 и меньше: срок прошел. */
  days_left?: number;
  /** Срок начнет первая статья на сайте. */
  awaits_first_article?: boolean;
}

/** Список клиентов для админов (GET /api/admin/clients, раздел clients). Нет данных = null, не ноль и не «давно». */
export interface AdminClient {
  domain_move?: "pending" | "cancelled";
  domain_move_source_id?: string;
  domain_move_source_deleted?: boolean;
  id: string;
  name: string;
  /** Имя папки статей content/<slug>/ (Issue #457). */
  slug: string;
  /** null: slug можно переименовать; иначе код причины с сервера (статьи, блог, выгрузка брифа, публичный репозиторий). */
  slug_locked: string | null;
  site_url: string | null;
  created_at: string;
  last_login_at: string | null;
  /** Подключение Яндекса: null, если подключения нет. */
  yandex: "connected" | "action_required" | "revoked" | null;
  /** Пауза публикаций клиента (Issue #242): null, если публикации не на паузе. */
  publishing_paused: { at: string; reason: string; by: "client" | "admin" | null } | null;
  /** Сайт отключен владельцем проекта (решение 917): вся работа стоит. null или нет поля: сайт работает. */
  site_off?: SiteOff;
  /** Исходный срез показателей сайта (решение 85, Issue #625): состояние и сколько согласованных статей ждут его. */
  baseline: AdminClientBaseline;
  /** Владелец клиента для связи (18.12): почта подтвержденная кодом или null, способы входа. null: у клиента нет участников. */
  owner: AdminClientOwner | null;
  /** Последняя активность в кабинете этого клиента (решение 945): только запросы его людей к кабинету; null: нет данных. */
  last_activity_at: string | null;
  /** Действующий пакет услуги без цены (решение 945). null: тариф не назначен (это не «бесплатно»). Цена и оплата в разделе «ДДС и финансы». */
  plan: AdminClientPlan | null;
  /** Внутренний проект компании (решение 945): не входит в выручку. */
  internal?: boolean;
  /** Тестовый проект команды: метка в списках, вне очереди «Что стоит». */
  test?: boolean;
  /** Вид метки: тренировка, не клиент; null: просто «Тест». */
  test_tag?: TestTag | null;
  /** Убран из списка в архив: виден только в отборе «Архив». */
  archived?: boolean;
  /** Скрыт от остальных администраторов: приходит только суперадмину. */
  hidden?: boolean;
  /** Коммерческий статус (решение 945, п. 4). */
  commerce?: ClientCommerce;
  /** Этап подключения (docs/ADMIN.md, раздел 4а): от регистрации до готовности к работе. */
  stage: ClientStage;
  /** Состояние четырех источников чисел: подключение и свежесть, без чисел (числа Google админу не отдаются, решение 110). */
  sources: Record<ClientSourceKey, ClientSourceState>;
  /** Строка сводки, как в «Моих сайтах». null или нет поля: сводка не прочиталась. visits null у сайта, который сотруднику не открыт. */
  summary?: SiteSummary | null;
  /** Открытые остановки, самая давняя первой. */
  stalls?: AdminClientStall[];
  /** Что пора отправить клиенту: без него этого не сделать. null: не прочиталось. */
  asks?: { code: string; title: string }[] | null;
  /** Причина, дата проверки и что делать по каждому значку (решение 946); старый ответ без них: пустые подробности. */
  source_details: Record<ClientSourceKey, ClientSourceDetail>;
  /** Публикация статей, отдельно от этапа (решение 926): connected и manual это «работает»; null: у клиента нет сайта или проверка не прочиталась. */
  publish: string | null;
  /** «Подключения готовы» (поручение владельца 18.12, п. 4): аналитика подключена, канал подключен или статьи ставит клиент; выход статей не подтверждает, этап не держит (решение 926). */
  ready: boolean;
  /** Нужно внимание (решение 946): Метрика или Вебмастер требуют действия (повторное разрешение, действие клиента, неразовая техническая ошибка) или публикация сломана; GSC и GA4 флаг не ставят. */
  problem: boolean;
  /** Состояние владельца и его почты (решение 949): absent, no_email, pending, yandex_only, verified. Нет поля: по `owner`. */
  owner_state?: OwnerState;
  /** id других клиентов с тем же сайтом: возможный дубль, только подсказка (решение 949). Нет поля: дублей нет. */
  duplicates?: string[];
}
/** Одна просьба к клиенту готовыми словами (GET /api/admin/clients/{id}/asks). */
export interface ClientAsk {
  code: string;
  title: string;
  why: string;
  steps: string[];
  /** Готовый текст, который клиент только пересылает тому, кто это сделает. */
  forward: string | null;
  sent_at: string | null;
  /** false: Telegram отправку не подтвердил. */
  confirmed: boolean;
  /** Отправляли недавно: заранее не отмечаем. */
  recent: boolean;
}
export interface ClientAsksGroup { id: string; title: string | null; state: "active" | "paused" | "blocked" | "stopped" }
export interface ClientAsks {
  head: string;
  intro: string;
  outro: string;
  /** Отпечаток показанного: сервер отправит и отдаст файлом только это. */
  version: string;
  items: ClientAsk[];
  /** Почему просьб нет. held: сайт остановлен, no_data: Яндекс его еще не проверял. */
  nothing: "ok" | "held" | "no_data" | null;
  can_send: boolean;
  bot: boolean;
  groups: ClientAsksGroup[];
}
/** Проверка санкций Google человеком (GET /api/admin/clients/{id}/google-check). links null: сайт в Search Console не выбран. */
export interface GoogleCheck {
  links: { actions: string; security: string } | null;
  last: { at: string; result: "clean" | "found"; note: string } | null;
}
/**
 * absent: в кабинете нет людей; no_email: владелец есть, почту не указал; pending: адрес введен, код из письма не введен;
 * yandex_only: подтвержденной кодом почты нет, есть адрес из Яндекс ID; verified: почта подтверждена кодом.
 */
export type OwnerState = "absent" | "no_email" | "pending" | "yandex_only" | "verified";
/** Этап это готовность аналитики (решение 926); готовность публикации статей отдельно: `publish`. */
export type ClientStage = "registered" | "site_added" | "connecting" | "analytics_connected";
export type ClientSourceKey = "metrika" | "webmaster" | "gsc" | "ga4";
/**
 * Состояние источника (решение 946). ok: данные поступают; stale: давние; waiting: подключено, данные ожидаются; no_visits: подключено,
 * проверка была, визитов за период анализа нет (не сбой); todo: клиент не выбрал счетчик, сайт или ресурс; reauth: нужно заново
 * разрешить доступ; problem: нужно другое действие клиента; error: техническая ошибка (за нами); off: не подключено;
 * paused: сайт отключил сам клиент, сбор стоит нарочно.
 */
export type ClientSourceState = "ok" | "stale" | "waiting" | "no_visits" | "todo" | "reauth" | "problem" | "error" | "off" | "paused";
/** Подробности значка источника в списке: причина, дата последней проверки (data: сбор чисел, access: доступ; у Google только доступ, решение 110), у Метрики визиты последних дней. */
export interface ClientSourceDetail {
  reason: string | null;
  checked_at: string | null;
  checked: "data" | "access" | null;
  /** Есть ли визиты в оперативных числах последних дней (решение 937); null: их нет. Только у Метрики. */
  fresh_visits?: boolean | null;
  /** Техническая ошибка разовая: прежние данные получены недавно, «Нужно внимание» не ставится. */
  grace?: boolean;
}
export type ClientLoginMethod = "yandex" | "email" | "password";
export interface AdminClientOwner {
  /** Имя владельца от Яндекс ID; null: не известно (при входе по почте имени нет). */
  name?: string | null;
  email: string | null;
  /** Состояние почты владельца (решение 949), без «absent»: владелец есть. Нет поля: по `email`. */
  email_state?: Exclude<OwnerState, "absent">;
  /** Адрес из Яндекс ID: для связи, не способ входа и не подтвержден кодом. */
  yandex_email?: string | null;
  login_methods: ClientLoginMethod[];
  /** Владелец клиента это сотрудник Echo AI (свой клиент админа). */
  is_staff: boolean;
  /** Сколько людей работает в кабинете клиента. */
  members: number;
  /** Регистрация и последний успешный вход владельца (решение 945); null: нет данных. */
  registered_at?: string | null;
  last_login_at?: string | null;
}
/** Остановка в работе клиента: что нужно сделать (`title`), почему, кто действует и сколько часов. */
export interface AdminClientStall {
  step: string;
  title: string;
  text: string;
  who: "client" | "team" | "system";
  hours: number;
}
/** Вид метки «тестовый проект». */
export type TestTag = "training" | "not_client";
/** Отборы списка «Клиенты»: все, с остановками, ждем клиента, проекты самого сотрудника, с меткой команды, архив. */
export type ClientsView = "all" | "stalls" | "wait" | "mine" | "tests" | "archive";
/** Причины «Требует человека», по которым сервер отбирает клиентов (admin_engine_routes.REASONS). */
export type EngineReason = "yandex" | "google" | "channels" | "site_error" | "site_pending" | "goals" | "indexing" | "google_search" | "google_traffic" | "speed";
export interface AdminClientsQuery {
  offset?: number;
  view?: ClientsView;
  q?: string;
  stage?: ClientStage | null;
  problem?: boolean;
  noEmail?: boolean;
  /** Только возможные дубли: тот же сайт у другого клиента. */
  dup?: boolean;
  /** Причина из «Состояния движка» (только суперадмин). */
  reason?: EngineReason;
  /** waiting: по самой давней остановке; plan: по числу статей в месяц; lead: по сотруднику, который ведет. */
  sort?: "created" | "activity" | "name" | "domain" | "stage" | "email" | "waiting" | "visits" | "plan" | "lead";
  dir?: "asc" | "desc";
}
/** Карточка клиента (GET /api/admin/clients/{id}/overview). */
export interface AdminClientCard {
  id: string;
  name: string;
  slug: string;
  created_at: string;
  site: { url: string; engine: string; blog_place: string | null } | null;
  owner: (AdminClientOwner & { yandex_login: string | null; disabled: boolean; last_login_at: string | null; last_activity_at: string | null }) | null;
  plan: { title: string; articles_per_month: number; term_months: number; started_on: string } | null;
  stage: ClientStage;
  /** «Подключения готовы»: аналитика подключена, канал подключен или статьи ставит клиент (решение 926). */
  ready: boolean;
  sources: AdminClientSource[];
  publish: { state: string | null; kind: string | null; reason: string | null; fix: string | null; handoff: string | null; blog_place: string | null } | null;
  problems: { where: string; reason: string | null; state?: ClientSourceState }[];
  /** Следующее действие по аналитике. */
  next_action: { code: string; who: "client" | "team" | "none"; reason?: string | null };
  /** Следующее действие по публикации статей, отдельно от аналитики (решение 926). */
  next_publish: { code: string; who: "client" | "team" | "none"; reason?: string | null };
  /** Строка списка с полями для действий: пауза, срез, slug. */
  row: AdminClient;
  can_rename_slug: boolean;
  /** Вход клиента в кабинет, который ведет сотрудник (Issue #1671). null: сервер его не назвал. */
  login: ClientLogin | null;
  owner_state?: OwnerState;
  /** Сотрудник, который привел клиента (Issue #1671). null: не указан. */
  referred_by: StaffName | null;
  /** Контакт для связи по клиенту (решение 949): задает админ. null или нет поля: не задан. */
  contacts?: ClientContacts | null;
  /** Возможные дубли по сайту: этот клиент первым, затем остальные. Пусто или нет поля: дублей нет. */
  duplicates?: AdminClientDup[];
  /** Ход работы от сайта до вышедших статей и что мешает дальше (client_progress, поручение 18.12). null: не прочитался. */
  progress: ClientProgress | null;
  /** Фактов о компании не хватит на оплаченные статьи (Issue #2080). null: хватает, считать рано или не прочиталось. */
  facts?: ClientFactsNeed | null;
  /** Только команде: дней с первой статьи, если людей из поиска не видно дольше срока (Issue #2203). */
  outlook_behind?: number | null;
}
/** wait: клиента пока не спрашиваем: finds находки с сайта ждут сотрудника, site сайт еще не прочитан. asked_at: спросили, ждем ответа. */
export interface ClientFactsNeed { enough: number; need: number; wait: "finds" | "site" | null; questions: string[]; asked_at: string | null }
/** own: клиент сам владеет кабинетом; joined: вошел в кабинет сотрудника; invited и expired: приглашение; none: входа нет. */
export type ClientLogin =
  | { status: "own" }
  /** signup_closed: регистрация закрыта. У none новый адрес пригласит только суперадмин, у готового приглашения вход по нему закрыт и письмо не повторить. */
  | { status: "none"; can_invite: boolean; signup_closed?: boolean }
  | { status: "joined"; user_id: string; login: string | null; disabled: boolean; last_activity_at: string | null }
  | { status: "invited" | "expired"; invite_id: string; login: string | null; expires_at: string; mail_status: ClientInviteMailStatus | null; can_resend: boolean; resend_after: string | null; signup_closed?: boolean };
/** done: сделан; blocked: не сделан, а все нужные ему шаги сделаны (он и мешает); wait: ждет другого шага. */
export type ClientProgressState = "done" | "blocked" | "wait";
/** client: ждем клиента; team: действие команды Echo AI; system: сделает сервер сам. */
export type ClientProgressWho = "client" | "team" | "system";
export interface ClientProgressStep {
  key: string;
  title: string;
  done: boolean;
  state: ClientProgressState;
  who: ClientProgressWho | null;
  /** Что сделано или что мешает и что сделать, словами сервера. */
  text: string;
  code: string;
  at: string | null;
  /** У шага wait: каких шагов он ждет (их названия). */
  after: string[];
  /** У шага blocked: с какого времени он мешает (отсчет оповещения о застое); null: нет данных. */
  since: string | null;
}
export interface ClientProgress {
  steps: ClientProgressStep[];
  /** Ключи шагов, которые мешают дальше (их state = blocked); их может быть несколько: пути идут параллельно. */
  blockers: string[];
  done: number;
  total: number;
  /** Статьи (без снятых) по статусам и публикации на сайте по статусам; пусто: статей нет. */
  articles: Record<string, number>;
  pubs: Record<string, number>;
}
export interface ClientContacts {
  name: string | null;
  email: string | null;
  phone: string | null;
  updated_at: string | null;
}
/** Строка сравнения возможных дублей: факты для выбора основного клиента, без адресов и чисел. */
export interface AdminClientDup {
  id: string;
  name: string;
  slug: string;
  created_at: string;
  owner: { login_methods: ClientLoginMethod[]; is_staff: boolean; email_state: Exclude<OwnerState, "absent">; members: number; last_activity_at: string | null } | null;
  stage: ClientStage;
  sources: Record<ClientSourceKey, ClientSourceState>;
  publish: string | null;
  plan: { title: string } | null;
  history_days: number;
  articles: number;
  published: number;
  brief: boolean;
  site_off: boolean;
}
export interface AdminClientSource extends ClientSourceDetail {
  key: ClientSourceKey;
  state: ClientSourceState;
  /** Из каких частей состоит источник: подпись, статус, дата данных (у Google даты нет, решение 110), сколько показателей получено. */
  parts: { key: string; title: string; status: string; reason: string | null; observed_at: string | null; have: number; total: number }[];
}
/** no_site: адреса нет; sealed: срез текущего адреса запечатан (и после первой статьи); late: не запечатан, а сайт уже менялся нашей стороной, срез «до» снять поздно, стоп не ставится; none, draft: срез не снят или не запечатан; unknown: ответ без состояния. */
export type BaselineListState = "no_site" | "late" | "none" | "draft" | "sealed" | "unknown";
export interface AdminClientBaseline {
  state: BaselineListState;
  /** Строки сайта с согласованной статьей, которые можно выпускать сейчас (публикатором или вручную), но держит срез (0, если срез не мешает). */
  waiting: number;
}
export type BaselineSource = "indexing" | "search" | "goals" | "speed";
export interface BaselineItem {
  id: string;
  source: BaselineSource;
  origin: string;
  status: "ok" | "unavailable";
  reason: string | null;
  subject: string;
  region: string | null;
  query: string | null;
  device: string | null;
  method: string;
  target_version: string | null;
  data: Record<string, number | null> | null;
  period_from: string | null;
  period_to: string | null;
  captured_at: string;
  recorded_at: string;
}
export interface BaselineHint {
  title: string;
  origin: string;
  origin_title: string;
  /** Объект, выбранный в кабинете (сайт Вебмастера, счетчик, адрес); null: не выбран. */
  subject: string | null;
  /** С каким объектом записывать «нет данных». */
  record_subject: string;
  /** Предложенная причина «нет данных»; выбирает человек (решение 85). */
  suggest: string | null;
  /** Подписи чисел источника из каталога «Здоровья сайта». */
  metrics: Record<string, string>;
}
/** Исходный срез клиента в админке (GET /api/admin/clients/{id}/baseline, решение 85, Issue #625). */
export interface AdminBaseline {
  state: "none" | "draft" | "sealed";
  site_url_now: string | null;
  changed: boolean;
  /** null: публикация на сайт может идти; baseline_missing или baseline_unsealed: первая статья стоит. */
  gate: string | null;
  missing: BaselineSource[];
  all_unavailable: boolean;
  late: boolean;
  sealed_at: string | null;
  created_at: string | null;
  control: { url: string | null; reason: string | null };
  other_site_baselines: number;
  waiting: number;
  items: BaselineItem[];
  hints: Partial<Record<BaselineSource, BaselineHint>>;
  reasons: Record<string, string>;
  control_reasons: Record<string, string>;
  /** Итог последнего действия: у capture {источник: added или код пропуска}. */
  result?: unknown;
}
export interface PublishingState {
  site: { url: string; engine: string } | null;
  paused: { at: string; reason: string; by: "client" | "admin" | null } | null;
  limits: { site_per_day: number; channel_per_day: number };
  channels: { channel: string; counts: Record<string, number> }[];
}

/** Заявка на удаление аккаунта и данных (Issue #195, решение 79). Заявка ничего не удаляет: исполнение отдельным шагом по разрешению владельца платформы. */
export type DeletionStatus = "new" | "approved" | "done" | "declined" | "withdrawn";
export interface DeletionRequestView {
  status: DeletionStatus;
  created_at: string;
  /** Срок ответа: 10 рабочих дней от подачи, праздники не учтены. */
  due_on: string;
  decided_at: string | null;
  /** Пометка администрации: причина отказа или комментарий к одобрению. */
  note: string | null;
  can_withdraw: boolean;
}
export interface DeletionState {
  /** Последняя заявка клиента; null: заявок не было. */
  request: DeletionRequestView | null;
  response_working_days: number;
  /** Срок хранения резервных копий, дней (docs/BACKUP.md). */
  backup_retention_days: number;
}
/** Процессы, которые останавливает service_hold (Issue #627, docs/DATA-DELETION.md, раздел 4.1). Закрытый список кодов. */
export type HoldProcess = "publisher" | "site_edit" | "indexnow" | "generation" | "import" | "metrika" | "webmaster" | "google" | "article_results" | "token_health" | "notify" | "reports";
/** Что у клиента стоит и что еще работает по заявке. reason null и level null: клиент обслуживается. */
export interface DeletionHold {
  reason: string | null;
  /** light: стоят публикатор, правки сайта, IndexNow, генерация, импорт; full: стоят и сборщики, токены, сводки. */
  level: "light" | "full" | null;
  stopped: HoldProcess[];
  running: HoldProcess[];
}
/** Строка списка заявок для админов (раздел clients). Логинов и почт нет; название клиента может совпадать с именем человека. */
export interface AdminDeletion {
  id: string;
  client_id: string | null;
  client_name: string | null;
  status: DeletionStatus;
  created_at: string;
  due_on: string;
  overdue: boolean;
  decided_at: string | null;
  note: string | null;
  /** Короткий номер заявки: тот же, что в оповещении команде в Telegram. */
  number: string;
  /** id клиента текстом: остается после удаления клиента, по нему открывается журнал копий брифа. */
  client_ref: string | null;
  /** Копии облачного брифа вне России, не отмеченные удаленными у получателя (журнал выгрузки, решение 87). */
  brief_copies: number;
  /** С какой даты заявка без решения считается просроченной и остановка становится полной; только у заявки в статусе new. */
  overdue_from: string | null;
  /** Не позже какой даты суперадмин должен принять решение (18-й день от подачи); только у действующей заявки. */
  decision_due_on: string | null;
  /** Срок удаления данных: 30 дней от подачи (не срок ответа); только у одобренной и еще не исполненной заявки. */
  delete_by: string | null;
  /** До срока удаления 5 рабочих дней или меньше, либо он прошел. */
  delete_near: boolean;
  /** Остановка процессов клиента; только у действующей заявки (new, approved). */
  hold: DeletionHold | null;
}
export interface AdminDeletionList {
  counts: Record<DeletionStatus, number>;
  response_working_days: number;
  /** Решение по заявке принимает только суперадмин (сервер повторно проверяет роль). */
  can_decide: boolean;
  items: AdminDeletion[];
}

/** Канал публикации в списке «Ждет решения» (закрытый список сервера). */
export type AttentionChannel = "site" | "tg" | "max" | "vk" | "ok" | "dzen" | "threads";
export type AttentionPublicationStatus = "unknown" | "failed" | "awaiting";
export type AttentionAction = "published" | "not_published" | "failed" | "retry" | "retry_confirmed";
export type AttentionOutcome = "published" | "not_published" | "failed";

/** Публикация, которая ждет решения человека (Issue #621, решение 150). */
export interface AdminAttentionPublication {
  id: string;
  client_id: string;
  client_name: string;
  client_slug: string;
  site_url: string | null;
  article_id: string;
  article_slug: string;
  title: string;
  channel: AttentionChannel;
  status: AttentionPublicationStatus;
  /** Код причины от публикатора, может содержать подробности: показывается как есть. */
  reason: string;
  needs_human: boolean;
  maybe_posted: boolean;
  attempts: number;
  attempt_started_at: string | null;
  updated_at: string;
  /** Известный публикатору адрес (PR репозитория сайта или пост). */
  url: string | null;
  actions: AttentionAction[];
}

/** Статья, которую клиент вернул на правки или отклонил. */
export interface AdminAttentionArticle {
  id: string;
  client_id: string;
  client_name: string;
  client_slug: string;
  slug: string;
  title: string;
  status: "revision_requested" | "rejected";
  comment: string;
  /** Личные данные в комментарии, которые сервер не смог заменить метками (пусто: все заменены). */
  comment_pii: string[];
  content_sha256: string;
  updated_at: string;
}

/** Вид изменения файла блога: новый файл, правка или удаление. */
export type BlogFileKind = "new" | "edit" | "delete";

/**
 * Файл блога echo-ai.tech, который держит выкладка (решение 895, часть 5в): его положил не наш публикатор.
 * Текста у нас нет: человек читает его в репозитории по history_url и решает approve или reject.
 */
export interface AdminBlogFile {
  id: string;
  client_id: string;
  client_name: string;
  client_slug: string;
  /** Полное имя репозитория статей (владелец/имя), пусто, если подключение снято. */
  repo: string;
  path: string;
  kind: BlogFileKind;
  /** blob SHA выложенной версии (пусто: файла не было). */
  base_sha: string;
  /** blob SHA новой версии (пусто: удаление). */
  blob_sha: string;
  first_seen_at: string;
  last_seen_at: string;
  /** История файла на GitHub (https), пусто без репозитория. */
  history_url: string;
}

/** approve: файл или удаление выходит со следующей сборкой блога; reject: держится и больше не спрашивается. */
export type BlogFileOutcome = "approve" | "reject";

/** Письма о том, что по проекту нужно действие (Issue #626). address: почта входа или null. */
export interface MailNotify {
  available: boolean;
  address: string | null;
  on: boolean;
  /** Шлет ли сервер письма о готовом отчете (выключатель ECHO_REPORT_MAIL). */
  reports?: boolean;
  /** Отдельное согласие на письма о готовом отчете (Issue #1461): отметка `on` его не дает. */
  reports_on?: boolean;
  /** Человек уже выбирал, получать ли письма (или сервер старый): вопрос на «Обзоре» не задаем. */
  asked?: boolean;
}

export interface AdminAttentionFormat {
  client_id: string;
  client_name: string;
  site_url: string | null;
  /** Коды причин предложения (repoAccess.formatReasonTexts) или format_unfit: подтвержденный формат не к этому сайту. */
  reasons: string[];
  /** Сервер составил формат: его можно взять в форму. */
  has_format: boolean;
  since: string;
}

/** Вышедшая статья с прежней ценой: id публикации, места с ценой в тексте, цены брифа сейчас и их отпечаток (prices). */
export interface AdminOldPrices {
  id: string;
  client_id: string;
  client_name: string;
  site_url: string | null;
  title: string;
  url: string | null;
  since: string | null;
  places: string[];
  brief_prices: string[];
  prices: string;
}

export interface AdminAttention {
  counts_incomplete?: true;
  exhausted?: { client_id: string; client_name: string; title: string; slug: string }[];
  /** Вышли на сайт с ценой, которую клиент потом сменил в брифе (Issue #388). */
  old_prices?: AdminOldPrices[];
  publications: AdminAttentionPublication[];
  articles: AdminAttentionArticle[];
  /** Файлы блога echo-ai.tech, которые ждут решения (часть 5в). */
  files: AdminBlogFile[];
  /** Формат статей ждет команду (Issue #1020): клиенту сказано «Формат проверяет команда Echo AI». */
  formats: AdminAttentionFormat[];
  counts: { unknown: number; unknown_needs_human: number; failed: number; awaiting_needs_human: number; revision_requested: number; rejected: number; blog_files: number; formats: number };
  limit: number;
}

export interface AdminClientList {
  total: number;
  /** Проекты клиентов, созданные за последние 7 дней (среди владельцев есть не сотрудник), от поиска и фильтров не зависит. */
  new: number;
  with_site: number;
  yandex_connected: number;
  /** Сколько клиентов подошло под поиск и фильтры (страница показывает часть). */
  matched: number;
  /** views: по поиску; остальное по поиску внутри отбора: клиентов на каждом этапе, с проблемой, без почты. */
  counts: Record<ClientStage, number> & { problem: number; no_email: number; dup: number; views: Record<ClientsView, number> };
  /** Кнопка «Переименовать slug» только у super_admin; решение всегда у сервера. */
  can_rename_slug: boolean;
  items: AdminClient[];
}

/** Оплаты клиентов (раздел finance, Issue #93). Деньги целым числом копеек (минимальных единиц) и кодом валюты. */
/** deleted: заглушка после исполнения удаления данных (Issue #627); ставит только исполнение, экран его не меняет. */
/** Сайт отключен владельцем проекта (POST /api/site/off): когда. null: сайт работает. */
export type SiteOff = { at: string } | null;

export type ClientStatus = "trial" | "active" | "suspended" | "closed" | "deleted";
/** paid: оплачен; expiring: 14 дней и меньше; upcoming: прошлых оплат нет, оплачен только будущий период; expired: сегодня не оплачен после прошлой оплаты; no_data: оплат нет. */
export type PaymentStateKind = "paid" | "expiring" | "upcoming" | "expired" | "no_data";
export interface PaymentState {
  state: PaymentStateKind;
  period_from: string | null;
  period_to: string | null;
  days_left: number | null;
  days_overdue: number | null;
  /** Ближайший оплаченный будущий период, если есть (например, при просрочке с уже внесенной оплатой вперед). */
  next_from: string | null;
  next_to: string | null;
  last: { amount_minor: number; currency: string; paid_on: string } | null;
}
export interface FinClient {
  id: string;
  name: string;
  site_url: string | null;
  /** null: статус не задан (не «активен»). */
  status: ClientStatus | null;
  status_changed_at: string | null;
  created_at: string;
  last_login_at: string | null;
  payment: PaymentState;
  /** Финансовый статус и договорные условия (решение 945, п. 4). null: сервер не прислал (старая версия). */
  commerce?: FinCommerce | null;
  /** Открытый тариф клиента. null: не назначен; undefined: сервер не прислал (старая версия). */
  plan?: AdminClientPlan | null;
  /** Тестовый проект и наш собственный сайт: в списке оплат стоят отдельно от клиентов. */
  test?: boolean;
  test_tag?: TestTag | null;
  internal?: boolean;
}
/** Финансовый статус: назначение тарифа не оплата (awaiting_payment, пока нет оплаты на сегодня). */
export type FinanceStatus = "unissued" | "no_tariff" | "awaiting_payment" | "paid" | "expiring" | "overdue" | "free" | "ended";
export interface FinCommerce {
  finance_status: FinanceStatus;
  domain_move?: "pending" | "cancelled";
  /** Цена в месяц по пакету клиента; null: цена не задана или пакет не платный. */
  price_minor: number | null;
  paid_until: string | null;
  days_paid_left: number | null;
  next_payment_on: string | null;
  last_paid_on: string | null;
  /** Оплачено сверх срока пакета до этой даты (оплата на 3 месяца при пакете на 1); null: переплаты нет. */
  paid_beyond_term_until: string | null;
  /** Срок начнет первая статья на сайте: дат конца и следующего платежа еще нет. */
  awaits_first_article?: boolean;
  /** Тариф заменили на дороже или больше по объему, а оплаченный период внесен еще по этому, прежнему. Нет поля: доплаты не ждем. */
  upgrade?: { title: string; price_minor: number | null; articles_per_month: number; new_articles_per_month: number; changed_on: string };
}
/** Сводка раздела «Финансы». Даты относятся к текущему месяцу по Москве. */
export interface BusinessSummary {
  history_missing?: number | null;
  pause_missing?: number | null;
  paid_organizations?: number | null;
  covered_without_organization?: number | null;
  covered_today: number;
  expected_missing: number;
  annual_minor: number | null;
  estimated_month_minor: number | null;
  estimated_debt_minor: number | null;
  estimate_missing: number;
  marked_minor: number | null;
  marked_count: number;
  statement_minor: number | null;
  statement_complete: boolean;
  /** Дневные поступления по выпискам, только при полном составе. */
  statement_daily?: { date: string; amount_minor: number }[] | null;
  unassigned_minor: number | null;
  difference_minor: number | null;
}
/** Показатели по договорам (решение 945, п. 6): обещанные деньги, не поступившие. */
export interface FinCommerceSummary {
  business?: BusinessSummary | null;
  /** Действующие платные договоры, в том числе без оплаты. */
  paying: number;
  mrr_minor: number;
  /** null: нет ни одного платного пакета с ценой (не ноль). */
  avg_minor: number | null;
  expected_30d_minor: number;
  price_missing: number;
  internal: number;
}
export interface FinClientList {
  total: number;
  active: number;
  status_unset: number;
  paid_now: number;
  expiring: number;
  expired: number;
  upcoming: number;
  no_data: number;
  today: string;
  commerce: FinCommerceSummary | null;
  items: FinClient[];
}
export interface FinTx {
  id: string;
  occurred_on: string;
  amount_minor: number;
  currency: string;
  deleted: boolean;
}
export interface ClientPayment {
  id: string;
  client_id: string;
  amount_minor: number;
  currency: string;
  paid_on: string;
  period_from: string;
  period_to: string;
  product_label: string | null;
  note: string;
  created_at: string;
  voided_at: string | null;
  void_reason: string | null;
  /** Справочная помесячная раскладка, в ДДС не участвует. */
  monthly: { from: string; to: string; amount_minor: number }[];
  /** none: нет операции; ok; mismatch: сумма или валюта не совпали; deleted: операция удалена отменой импорта. */
  link: "none" | "ok" | "mismatch" | "deleted";
  transaction: FinTx | null;
  client_name?: string;
}
export interface FinClientCard extends Omit<FinClient, "payment"> {
  payment: PaymentState;
  payments: ClientPayment[];
  /** Приходы с меткой этого клиента без записи оплаты: их можно привязать. */
  candidates: FinTx[];
  today: string;
}
export interface PaymentInput {
  amount_minor: number;
  currency: string;
  paid_on: string;
  period_from: string;
  period_to: string;
  product_label: string | null;
  note: string;
  fin_transaction_id?: string;
  allow_overlap: boolean;
  confirm_other_project?: boolean;
}
export interface Reconciliation {
  waiting: { total: number; items: ClientPayment[] };
  no_period: { total: number; items: (FinTx & { client_id: string; client_name: string })[] };
  mismatch: { total: number; items: ClientPayment[] };
}
/** Финансы компании (раздел finance, Issue #69): счета, статьи ДДС, операции выписок, отчеты. Деньги целым числом
 * копеек и кодом валюты; валюты не смешиваются. null в сумме и остатке = нет данных (не ноль). */
export type FinCategoryDirection = "in" | "out" | "transfer";
export type DdsSectionKey = "operating" | "investing" | "financing";
export interface FinCategory {
  id: string;
  name: string;
  /** transfer: перевод между своими счетами, в итоги ДДС не входит. */
  direction: FinCategoryDirection;
  dds_section: DdsSectionKey;
  sort: number;
  is_active: boolean;
  /** Сколько действующих операций размечено этой статьей. */
  used: number;
}
export interface FinCategoryInput {
  name: string;
  direction: FinCategoryDirection;
  dds_section: DdsSectionKey;
  sort: number;
}
export type FinCategoryPatch = Partial<FinCategoryInput & { is_active: boolean }>;
export type FinAccountKind = "bank" | "cash" | "payment_system";
export interface FinAccount {
  id: string;
  name: string;
  kind: FinAccountKind;
  currency: string;
  is_active: boolean;
  /** Последний день закрытого счета: после него выписок не ждем. null: счет открыт. */
  closed_on: string | null;
  /** Дата начального остатка. null: остатки не считаются («нет данных»). */
  opening_date: string | null;
  opening_balance_minor: number | null;
  /** Счет ведет банк (Issue #1613): операции приходят сами, файлы не загружают. null: обычный счет. */
  bank: FinAccountBank | null;
}
export interface FinAccountBank {
  last4: string;
  read_at: string | null;
  /** refused, bad_answer (есть непонятая операция или ответ), missing (счета нет в ответе банка). */
  error: string | null;
  /** Остаток, который назвал банк. null: не назвал. */
  balance_minor: number | null;
}
export interface FinAccountInput {
  name: string;
  kind: FinAccountKind;
  currency: string;
  opening_balance_minor: number;
  opening_date: string | null;
}
export type FinAccountPatch = Partial<Omit<FinAccountInput, "currency"> & { is_active: boolean; closed_on: string | null }>;
/** Покрытие выписками: full (каждый прошедший день в выписке без ошибок), partial, none, future (период еще не начался), closed (счет закрыт раньше периода). */
export type CoverageState = "full" | "partial" | "none" | "future" | "closed";
export interface FinCoverage {
  state: CoverageState;
  until: string | null;
  /** Дни без выписки, отрезками [с, по]. */
  gaps: [string, string][];
  /** Дни, покрытые только выпиской с непринятыми строками. */
  error_ranges: [string, string][];
}
/** Остаток на начало дня as_of. reason: no_opening, before_opening, no_statement, future. */
export interface FinBalance {
  amount_minor: number | null;
  reason: string | null;
  as_of?: string;
  gaps?: [string, string][];
}
export interface FinOverview {
  accounts: FinAccount[];
  today: string;
  /** closing: остаток на сегодня (часто «нет данных»); latest: на конец последнего полностью покрытого дня (end_of); leftover_minor: остаток закрытого счета по операциям, null у открытого. */
  balances: { id: string; closing: FinBalance; latest: FinBalance & { end_of: string | null }; last_statement: string | null; coverage: FinCoverage; leftover_minor: number | null }[];
  /** no_data: за месяц нет ни выписок, ни операций по валюте, суммы null. */
  month: { period: string; currencies: { currency: string; in_minor: number | null; out_minor: number | null; net_minor: number | null; uncategorized: DdsFlow; complete: boolean; no_data: boolean }[] };
  to_label: number;
  imports_parsed: number;
  /** Чтение выписки из банка. null: банк не подключен. read_at null: еще не читали. */
  bank: { read_at: string | null; error: string | null } | null;
}
export interface DdsLine {
  id: string;
  name: string;
  direction: FinCategoryDirection;
  is_active: boolean;
  in_minor: number;
  out_minor: number;
  count: number;
}
/** Суммы null только при no_data у блока: за период нет ни выписок, ни операций (нет данных, не ноль). */
export interface DdsSection {
  key: DdsSectionKey;
  in_minor: number | null;
  out_minor: number | null;
  net_minor: number | null;
  categories: DdsLine[];
}
export interface DdsFlow {
  in_minor: number | null;
  out_minor: number | null;
  count: number;
}
export interface DdsCurrency {
  currency: string;
  sections: DdsSection[];
  uncategorized: DdsFlow;
  transfers: DdsFlow & { net_minor: number | null };
  in_minor: number | null;
  out_minor: number | null;
  net_minor: number | null;
  /** За период нет ни одной принятой выписки ни по одному счету валюты и нет операций: суммы null. */
  no_data: boolean;
  opening_minor: number | null;
  closing_minor: number | null;
  accounts: number;
  /** Все счета этой валюты покрыты выписками за период полностью. */
  complete: boolean;
}
export interface DdsAccount {
  id: string;
  name: string;
  currency: string;
  is_active: boolean;
  coverage: FinCoverage;
  last_statement: string | null;
  in_minor: number | null;
  out_minor: number | null;
  /** Операции в другой валюте: в остаток счета не входят. */
  foreign_rows: number;
  opening: FinBalance;
  closing: FinBalance;
  sources: { id: string; filename: string; period_from: string; period_to: string; rows_error: number }[];
}
export interface DdsPrevious {
  period: string;
  from: string;
  to: string;
  currencies: { currency: string; in_minor: number | null; out_minor: number | null; net_minor: number | null; complete: boolean; no_data: boolean; categories: Record<string, { in_minor: number; out_minor: number }> }[];
}
export interface DdsReport {
  period: string;
  kind: "month" | "quarter" | "year";
  from: string;
  to: string;
  today: string;
  currencies: DdsCurrency[];
  accounts: DdsAccount[];
  previous: DdsPrevious | null;
}
export interface IncomeRow {
  /** null: строка «Без клиента» или скрытый от сотрудника проект (тогда имя «Скрытый проект»). */
  client_id: string | null;
  client_name: string | null;
  months: number[];
  total_minor: number;
  count: number;
  last_on: string | null;
}
export interface IncomeReport {
  year: number;
  today: string;
  currencies: { currency: string; rows: IncomeRow[]; unlabeled: IncomeRow | null; months: number[]; total_minor: number; unlabeled_minor: number }[];
  accounts: { id: string; name: string; currency: string; coverage: FinCoverage; last_statement: string | null; sources: DdsAccount["sources"] }[];
}
export type LedgerStatus = "new" | "categorized" | "confirmed";
export interface LedgerTx {
  id: string;
  account_id: string;
  account_name: string;
  account_currency: string | null;
  import_id: string | null;
  occurred_on: string;
  direction: "in" | "out";
  amount_minor: number;
  currency: string;
  counterparty_name: string;
  counterparty_inn: string;
  purpose: string;
  bank_ref: string;
  category_id: string | null;
  category_name: string | null;
  client_id: string | null;
  client_name: string | null;
  status: LedgerStatus;
  /** Банк исправил реквизиты, и статья человека им противоречит. */
  needs_check: boolean;
  note: string;
  is_manual: boolean;
  /** Действующая оплата клиента, связанная с операцией. */
  payment_id: string | null;
}
/** Фильтры операций. category_id и client_id: "none" = без статьи / без клиента. */
export interface LedgerFilters {
  account_id?: string;
  date_from?: string;
  date_to?: string;
  category_id?: string;
  client_id?: string;
  status?: string;
  direction?: string;
  import_id?: string;
  q?: string;
}
export interface LedgerPage {
  total: number;
  unlabeled: number;
  sums: { currency: string; direction: "in" | "out"; amount_minor: number; count: number }[];
  items: LedgerTx[];
}
/** Разметка: передаются только меняемые поля; null снимает статью или клиента. */
export interface LabelInput {
  category_id?: string | null;
  client_id?: string | null;
  note?: string;
  /** Отказать (409 client_already_set), если у операции уже другой клиент. */
  only_without_client?: boolean;
}
export interface FinImport {
  id: string;
  account_id: string;
  filename: string;
  status: "parsed" | "confirmed" | "rejected";
  uploaded_at: string;
  period_from: string | null;
  period_to: string | null;
  rows_total: number;
  rows_new: number;
  rows_duplicate: number;
  rows_error: number;
  /** api: операции из банка, отменить нельзя. */
  source: "file" | "api";
}
export interface FinImportPreview extends FinImport {
  income_minor: number;
  expense_minor: number;
  errors: { line: number; code: string }[];
}
/**
 * Здоровье сайта (GET /api/site/health, Issue #114): независимые источники, у каждого свой статус, дата и происхождение.
 * Нет данных = value null и status no_data, не ноль. reason: код причины, текст подбирает экран.
 */
export type HealthStatus = "ok" | "pending" | "stale" | "no_data" | "error" | "action_required" | "not_connected";
export interface HealthItem {
  key: string;
  label: string;
  /** Число. null = нет данных. */
  value: number | null;
  /** Готовый текст для не числовых значений (платформа сайта). null = нет данных. */
  text: string | null;
  unit: string;
}
export interface HealthSource {
  key: string;
  title: string;
  /** Откуда данные: «Яндекс Вебмастер», «Яндекс Метрика», «Google PageSpeed Insights», «Проба Echo AI». */
  origin: string;
  status: HealthStatus;
  reason: string | null;
  note: string | null;
  /** Когда получены данные (ISO). null = нет данных. */
  observed_at: string | null;
  /** За какие даты числа. null = период не передан. */
  period: { from: string; to: string } | null;
  items: HealthItem[];
}
export interface SiteHealth {
  generated_at: string;
  site: string | null;
  sources: HealthSource[];
}

/**
 * Числа источника за период (GET /api/site/health/periods, Issue #643, решение 148): только из чисел одного дня.
 * Ключи источников с числами по дням: search (Яндекс), goals (Метрика), google_search, google_genai, google_traffic.
 * Период: 28, 90 или start («с начала сотрудничества», средний месяц против исходного среза, no_control = true).
 * null у числа = «нет данных», не ноль.
 */
export type MetricPeriod = "28" | "90" | "start";
/** Период «Аналитики» (решение 879): custom это свой диапазон дат по Москве, from и to в запросе. */
export type AnalyticsPeriod = MetricPeriod | "custom";
/** Группа страниц (решение 879): весь сайт, материалы Echo AI, остальные страницы. */
export type MetricScope = "all" | "echo" | "rest";
/** Свой диапазон дат YYYY-MM-DD по Москве, не длиннее 366 дней, не в будущем. */
export interface DateRange {
  from: string;
  to: string;
}
/**
 * Фильтр групп у ответа periods (docs/ANALYTICS-FILTERS.md, п. 2). supported false: у источника группа не считается,
 * чисел нет, text объясняет причину; reason без supported false: группа считается, но данных пока нет.
 */
export interface MetricScopeInfo {
  key: MetricScope;
  supported: boolean;
  reason: string | null;
  text: string | null;
  basis: string | null;
  unsupported_metrics: { key: string; reason: string }[];
  leads_reason?: string;
  articles?: number | null;
  not_covered?: number | null;
  data_from?: string | null;
  /** Свои даты по «сегодня» у вклада статей (решение 934): сумма по этот день, последние дни не окончательные. */
  data_to?: string | null;
}
/**
 * Сравнение с исходным срезом (решение 85, 879, п. 3): values исходный срез на средний месяц, current числа периода на
 * средний месяц, changes их разница. status no_data с причиной: no_baseline_source, no_current, too_short,
 * before_baseline, no_baseline.
 */
export interface MetricBaseline {
  status: "ok" | "no_data";
  reason: string | null;
  from: string | null;
  to: string | null;
  values: Record<string, number | null> | null;
  current: Record<string, number | null> | null;
  changes: Record<string, MetricChange> | null;
}
/** Отметка на графике (GET /api/site/health/markers, решение 879): выход статьи или проверенная правка записи. */
export interface ChartMarker {
  kind: "publication" | "optimization";
  day: string;
  title: string | null;
  url: string | null;
  article_id: string;
  /** Правка: title (заголовок) или excerpt (краткое описание); null у выхода статьи. */
  field: "title" | "excerpt" | null;
}
export interface ChartMarkers {
  status: "ok" | "no_data";
  reason: string | null;
  from: string | null;
  to: string | null;
  markers: ChartMarker[];
  truncated: boolean;
}
export type MetricDaySource = "search" | "goals" | "google_search" | "google_genai" | "google_traffic";
export interface MetricChange {
  delta: number | null;
  pct: number | null;
}
export interface MetricWindow {
  from: string;
  to: string;
  days: number;
  values: Record<string, number | null>;
  /** Дни без точки (не собирали, сбой): число с таким днем = null. Есть только у нынешнего окна. */
  days_missing?: number;
  /** Дни, за которые сервис строки не прислал: «проверено, чисел нет». */
  days_empty?: number;
  days_backfilled?: number;
  /** month: счетные числа приведены к среднему месяцу (период start). */
  scale?: "month";
}
/** Одно изменение блока «Что изменилось» (docs/WHAT-CHANGED.md, раздел 4): наблюдение по числам, без причины. */
export interface InsightChange {
  /** volume: главный объем источника; leads: заявки; position: средняя позиция; indexing: страницы в поиске Яндекса. */
  code: "volume" | "leads" | "position" | "indexing";
  source: string;
  system: "yandex" | "google";
  metric: string;
  label: string;
  now: number;
  before: number;
  delta: number;
  /** Процент только при базе не меньше порога; у позиции и индексации null. */
  pct: number | null;
  /** flat: в пределах обычных колебаний; small_base: база меньше порога, «было, стало» без процента. */
  trend: "up" | "down" | "flat" | "small_base";
  text: string;
  from: string | null;
  to: string | null;
}

/** Пункт «Что делать» (раздел 5): client нужно от клиента, check где посмотреть. Текст фиксирован каталогом правил. */
export interface InsightAction {
  code: string;
  kind: "client" | "check";
  system: "yandex" | "google";
  text: string;
  link: string | null;
  link_text: string | null;
}

/** GET /api/site/health/insights: блок «Что изменилось и что делать» по тем же числам, что плитки периода. */
export interface Insights {
  /** custom: свои даты (решение 879), они в range. */
  period: AnalyticsPeriod;
  range?: DateRange;
  caption: string;
  status: "ok" | "no_data";
  changes: InsightChange[];
  /** Источник подключен, но период не сравнить: причина словами (не «без изменений» и не ноль). */
  /** status error: источник не читается (сбой или отказ сбора); тогда «ничего делать не нужно» не пишется. */
  not_compared: { source: string; system: "yandex" | "google"; title: string; reason: string; status: "error" | "no_data"; text: string }[];
  /** В эти даты: наши статьи и обновления поиска; text говорит, что совпадение по времени не причина. У start null. */
  context: { articles_published: number; text: string | null } | null;
  /** Все пункты каталога; экран показывает до трех по выбранной системе и пишет «и еще N». */
  actions: InsightAction[];
  google_hidden: boolean;
  nothing_to_do: boolean;
}

/** Состояние числа сводки Главной: ok есть; partial только часть дней (Яндекс по адресам); no_data нет, причина в reason. */
export type HomeStatus = "ok" | "partial" | "no_data";

/**
 * GET /api/home/results (решение 880, docs/HOME-RESULTS.md): что Echo AI сделал, какой результат, динамика, что дальше.
 * null это «нет данных» с причиной, не ноль. Окно работ (from..to) по сегодня; окна чисел сервисов свои (results).
 */
export interface HomeResults {
  period: MetricPeriod;
  from: string | null;
  to: string | null;
  /** start_unknown, too_early (у «с начала»). */
  reason: string | null;
  started_on: string | null;
  today: string;
  work: {
    published: { period: number | null; site: number | null; total: number };
    in_search: {
      yandex: { status: HomeStatus; reason: string | null; in_search: number | null; checked: number | null; total: number; checked_at: string | null; source: string };
      google: { status: HomeStatus; reason: string | null; shown: number | null; checked: number | null; total: number; source: string };
    };
    improved: { status: HomeStatus; reason: string | null; period: number | null; total: number | null };
  };
  results: {
    articles: ArticlesContribution;
    yandex: { status: HomeStatus; reason: string | null; impressions: number | null; clicks: number | null; days: number | null; days_total: number | null; from: string | null; to: string | null; source: string };
  };
  history: { month: string; published: number; cumulative: number; before: number | null }[];
  done: HomeDone[];
  done_total: number;
  planned: {
    month: { from: string; to: string; due: number | null; published: number | null; remaining: number | null } | null;
    package: boolean;
    queue: { title: string; state: "scheduled" | "awaiting_merge" | "in_progress"; after: string | null; waits_numbers?: boolean; stopped?: ReleaseStop }[];
    queue_total: number;
    revising: number;
    edits_waiting: number;
  };
  google_hidden: boolean;
  /** Чего обычно ждать дальше (Issue #2203), слова сервера. null или нет поля: строки нет. */
  outlook?: string | null;
}

export type HomeDone =
  | { kind: "published"; day: string; title: string; url: string | null; channels: string[] }
  | { kind: "improved"; day: string; title: string | null; field: string }
  | { kind: "plan_approved"; day: string; version: number };

export interface MetricPeriods {
  source: string;
  title: string;
  origin: string;
  period: AnalyticsPeriod;
  /** ok: числа есть; иначе причина в reason (not_collected_yet, start_unknown, too_early, incomplete_period, support_hidden...). */
  status: HealthStatus;
  reason: string | null;
  metrics: { key: string; label: string; unit: string }[];
  current: MetricWindow | null;
  /** Прежний период той же длины; у start исходный срез (нулевая точка). */
  previous: MetricWindow | null;
  changes: Record<string, MetricChange> | null;
  /** Почему сравнения нет: no_previous_period, no_baseline. */
  compare_reason: string | null;
  /** true: сравнение без контрольной группы (период start), нашей заслугой не называется. */
  no_control: boolean | null;
  /** reason history_short: первый день периода, с которого у сервиса есть числа (YYYY-MM-DD). */
  data_from?: string;
  /**
   * Ряд графика за тот же период, что и числа (Issue #808): по точке на каждый день current.from..current.to (у «с
   * начала» и при too_early: с даты начала). Есть и при неполном периоде (incomplete_period, history_short): итога нет,
   * а дни с числами видны. Пусто, если источник закрыт или дней нет.
   */
  days?: MetricDay[];
  /**
   * Дни прошлого периода той же длины (Issue 865): пунктир на графике, день к дню по порядку. У «с начала» пусто:
   * там сравнение с исходным срезом, а не с рядом дней.
   */
  previous_days?: MetricDay[];
  /** Фильтр групп страниц (решение 879); нет у старого сервера. */
  scope?: MetricScopeInfo;
  /** Сравнение с исходным срезом у «весь сайт» (решение 879); нет у старого сервера и под фильтром групп. */
  baseline?: MetricBaseline | null;
}

/**
 * Вклад статей Echo AI за период (GET /api/site/articles-contribution, Issue #604, решение 864): только то, что пришло
 * через адреса наших вышедших статей. google_search: показы и клики Google по страницам статей; metrika: визиты людей из
 * поиска, вошедших через страницу статьи, и заявки в них. site: итог сайта на той же основе (числа статей входят в него),
 * share: доля статей от сайта в процентах 0..100 с одним знаком, как round(part*100/whole, 1) у сервера. null = нет данных, не ноль. Показов и кликов Яндекса по статьям здесь нет (#608).
 * Режиму поддержки маршрут закрыт (нет в ALLOWED_GET).
 */
export interface ContributionBlock {
  source: string;
  status: "ok" | "no_data" | "error";
  reason: string | null;
  from: string | null;
  to: string | null;
  fetched_at: string | null;
  stale: boolean | null;
  articles: number | null;
  values: Record<string, number | null>;
  site: Record<string, number | null>;
  share: Record<string, number | null>;
  leads_reason?: "not_chosen" | "no_data";
  /**
   * Метрика: сколько визитов и заявок сайта она посчитала, не назвав страницу (страницы, куда вошло мало людей, она
   * прячет). Больше нуля: число статей это «не меньше», а null значит, что ни одна статья не названа.
   */
  unnamed?: Record<string, number>;
  /** Свои даты: сколько дней диапазона еще не собрано (тогда числа нет, неполная сумма не показывается). */
  days_missing?: number | null;
  /** Свои даты, Google: дней без строк у сайта, посчитанных нулем (позже есть окончательные данные). */
  zero_days?: number;
}
export interface ContributionTop {
  publication_id: string;
  title: string | null;
  url: string;
  published_on: string;
  impressions: number | null;
  clicks: number | null;
  visits: number | null;
  leads: number | null;
}
export interface ArticlesContribution {
  /**
   * custom: свои даты суммой дней (решение 934), они в range; data_from: диапазон начат до выхода первой статьи;
   * data_to: диапазон кончается позже последнего окончательного дня, сумма по data_to.
   */
  period: AnalyticsPeriod;
  range?: DateRange;
  data_from?: string | null;
  data_to?: string | null;
  /** ok: есть числа хоть одного источника; иначе reason (no_articles, not_collected_yet, start_unknown, too_early...). */
  status: "ok" | "no_data";
  reason: string | null;
  google_search: ContributionBlock | null;
  metrika: ContributionBlock | null;
  top: ContributionTop[];
}

/**
 * Статьи в ответах ИИ Google (GET /api/site/articles-ai, Issue #2036): что Google показал в AI Overviews и AI Mode за 28
 * дней. С числами поиска и замером нейросетей не складывается. Числа только у ok; shown 0 это ответ Google, а не сбой.
 */
export interface ArticleAiItem {
  publication_id: string;
  title: string | null;
  url: string;
  published_on: string | null;
  impressions: number;
  clicks: number;
}
export interface ArticlesAi {
  status: "ok" | "no_data" | "error";
  reason: string | null;
  from: string | null;
  to: string | null;
  fetched_at: string | null;
  stale: boolean | null;
  /** Статей, о которых Google мог сказать; null = нет данных. */
  articles: number | null;
  shown: number | null;
  items: ArticleAiItem[];
  /** Код сбоя последней попытки: показаны прежние числа. */
  last_error: string | null;
}

/** День ряда графика. ok: числа дня (ноль это ноль сервиса); empty: сервис строки не прислал; missing: не собирали. У empty и missing values = null. */
/**
 * Оперативные числа (GET /api/site/health/fresh, решение 937): сегодня, вчера и последние 7 дней по каждому источнику,
 * предварительные (сервис их еще дорабатывает), с датой обновления. Отдельно от чисел для анализа (MetricPeriods):
 * те кончаются на settled_through. not_supported: источник свежих чисел не отдает (Вебмастер, reason webmaster_delay).
 */
export type FreshStatus = HealthStatus | "not_supported";
export interface FreshWeek {
  /** Сумма дней с числами (у пользователей GA4 null: не складываются); null = нет данных, не ноль. */
  values: Record<string, number | null>;
  days: number;
  /** Сколько из days дней сервис прислал числа: сумма по ним, остальные дни без строк. */
  days_with_data: number;
  from_day: string | null;
}
export interface FreshSource {
  source: string;
  title: string;
  origin: string;
  status: FreshStatus;
  /** fresh_loading, fresh_not_loaded, fresh_no_visits, fresh_no_rows, webmaster_delay, коды подключения и сбоя. */
  reason: string | null;
  preliminary: boolean;
  /** Когда числа получены у сервиса (ISO); null: чисел нет. */
  fetched_at: string | null;
  lag_days: number;
  /** Числа для анализа (28, 90 дней) идут по этот день включительно (YYYY-MM-DD). */
  settled_through: string | null;
  /** Последний день с числами среди чисел для анализа. */
  latest_settled_day: string | null;
  metrics: { key: string; label: string; unit: string }[];
  today: MetricDay | null;
  yesterday: MetricDay | null;
  week: FreshWeek | null;
  days: MetricDay[];
  /** Код сбоя последней попытки обновления, если она не удалась (прежние числа остаются со своей датой). */
  last_error: string | null;
}
export interface FreshNumbers {
  today: string;
  generated_at: string;
  refreshing: boolean;
  sources: FreshSource[];
}

export interface MetricDay {
  day: string;
  state: "ok" | "empty" | "missing";
  values: Record<string, number | null> | null;
}

/**
 * Ряд источника по дням (GET /api/site/health/history, Issue #602, решение 136). У источников с периодом точка дня это
 * сумма за окно сборщика (28 дней), закончившееся в этот день, а не число одного дня. День без точки: values = null.
 */
export interface MetricPoint {
  day: string;
  values: Record<string, number | null> | null;
  period: { from: string; to: string } | null;
  fetched_at: string | null;
  origin: "observed" | "backfilled" | null;
}
export interface MetricSeries {
  source: string;
  title: string;
  origin: string;
  status: HealthStatus;
  reason: string | null;
  /** window: точка = сумма за 28 дней; snapshot: точка = состояние на день (индексация). */
  kind: "window" | "snapshot";
  weeks: number;
  from: string | null;
  to: string | null;
  metrics: { key: string; label: string; unit: string }[];
  points: MetricPoint[];
}

/** Визиты и заявки по источнику визита (GET /api/site/traffic-sources?days=28|90, Issue #613, решение 149). */
export interface TrafficLine {
  key: string;
  label: string;
  visits: number | null;
  /** null: заявок нет данных (цели не выбраны или посчитаны по другому набору). */
  leads: number | null;
  previous: { visits: number | null; leads: number | null } | null;
  change: { visits: MetricChange; leads: MetricChange } | null;
}
/** Изменение числа месяца к прошлому месяцу. pct считается по среднему за день: в месяцах разное число дней. */
export interface MonthChange {
  now: number | null;
  before: number | null;
  delta: number | null;
  pct: number | null;
  /** Почему нет процента или сравнения: small_base, no_data_month, no_data_previous, leads_not_comparable, leads_not_chosen. */
  reason: string | null;
}
export interface MonthSource {
  key: string;
  title: string;
  origin: string;
  /** ok, partial (часть чисел за месяц), no_data или состояние подключения. */
  status: HealthStatus | "partial";
  reason: string | null;
  /** Числа месяца; null у числа = нет данных, не ноль. null целиком: источник закрыт или не подключен. */
  values: Record<string, number | null> | null;
  changes: Record<string, MonthChange>;
}
export interface MonthTrafficLine {
  key: string;
  label: string;
  visits: number | null;
  leads: number | null;
  change: { visits: MonthChange; leads: MonthChange } | null;
}
export interface MonthMaterial {
  channel: string;
  title: string;
  /** Адрес только http(s); иной схемы и без адреса: null. */
  url: string | null;
  day: string;
}
export interface MonthSearchUpdate {
  id: string;
  platform: string;
  title: string;
  event_date: string;
  end_date: string | null;
  link: string;
}
/** Переходы из поиска одной системы: по названию компании (brand) и по остальным запросам (other). null = неизвестно, не ноль. */
export interface SearchSplitPart {
  status: "ok" | "no_data";
  /** few_data: Google не делит запросы этого сайта; no_name: название из обычных слов; no_title: названия не знаем; empty: запросов нет. */
  reason: string | null;
  period: DateRange | null;
  brand_clicks: number | null;
  other_clicks: number | null;
  /** Все переходы сайта за те же дни; null: сравнить не с чем. */
  total_clicks: number | null;
  /** За месяц прибавились только переходы по названию компании. */
  brand_growth_only: boolean;
  /** Месячный отчет: числа не за весь месяц, а за дни period. */
  partial: boolean;
}
export interface SearchSplit {
  yandex: SearchSplitPart | null;
  google: SearchSplitPart | null;
}

/** Одна из лучших статей месяца; clicks (Google) только в списке, собранном вместе с Google. */
export interface MonthTopArticle {
  title: string | null;
  url: string;
  published_on: string | null;
  visits: number | null;
  leads: number | null;
  clicks: number | null;
}
/** Замер ответов одной нейросети, законченный в этом месяце. named null: вывода нет, причина в note. */
export interface MonthAiSystem {
  system: string;
  kind: AiSystemRow["kind"];
  measured_on: string;
  named: number | null;
  answered: number;
  total: number;
  note: AiRunNote | null;
}
/** Сохраненный отчет одного месяца (Issue #1315, docs/MONTHLY-REPORT.md). */
export interface MonthlyReport {
  /** ГГГГ-ММ. */
  month: string;
  built_at: string;
  /** Собран позже срока. */
  late: boolean;
  period: DateRange | null;
  previous: DateRange | null;
  site: string | null;
  /** Чего обычно ждать дальше на конец месяца (Issue #2203). У отчетов, собранных раньше, строки нет. */
  outlook?: string | null;
  materials: {
    items: MonthMaterial[];
    /** Статей на сайте с начала работы. */
    site_total: number;
    /** Материалы, у которых дата выхода неизвестна: в списке месяца их нет. */
    date_unknown: number;
    package: { started_on: string; ends_on: string; articles: number; published: number } | null;
    /** Чужие свежие материалы, прочитанные перед набором тем, и темы из них; нет разбора = null. */
    research: { materials: number; topics: string[] } | null;
  };
  yandex: MonthSource[];
  google: MonthSource[];
  /** Режим поддержки: чисел Google в ответе нет (решение 110). */
  google_hidden: boolean;
  traffic: {
    status: HealthStatus;
    reason: string | null;
    lines: MonthTrafficLine[];
    ai: MonthTrafficLine[];
    total: MonthTrafficLine | null;
    data_from: string | null;
    leads: "ok" | "not_chosen" | "no_data" | null;
    previous_reason: string | null;
  };
  /**
   * Что пришло через страницы наших статей (Issue #2081). null: отчет собран до появления этой части. google null: часть
   * стерта отключением Google или скрыта от поддержки. top: до трех статей, порядок с Google, если его числа есть.
   */
  articles: { metrika: ContributionBlock; google: ContributionBlock | null; top: MonthTopArticle[] } | null;
  /** Ответы нейросетей; null: отчет собран до появления этой части или она закрыта режиму поддержки, пустой список: замера в этом месяце не было. */
  ai_answers: MonthAiSystem[] | null;
  /** Был ли замер включен у клиента в день сборки отчета; null: отчет собран раньше, чем это стали записывать. */
  ai_enabled: boolean | null;
  notes: string[];
  updates: MonthSearchUpdate[];
  search_split: SearchSplit;
}
export interface MonthlyReports {
  months: { month: string; built_at: string; late: boolean }[];
  /** Ближайший отчет, которого еще нет; from: обычный день сборки, to: крайний. */
  next: { month: string; state: "later" | "collecting" | "delayed" | "no_data" | "held"; from: string; to: string } | null;
}
/** Список недельных отчетов (Issue #723, docs/WEEKLY-REPORT.md, раздел 7.1). */
export interface WeeklyReports {
  project_id: string | null;
  weeks: { week_start: string; status: "ok" | "no_data" | "skipped"; late: boolean; built_at: string; signals_new: number | null }[];
  /** Прошлая неделя, отчета за которую еще нет. */
  pending: { week_start: string; state: "waiting" | "error"; reason: string | null } | null;
}
export interface WeeklySignalItem {
  rule: string;
  system: string;
  audience: "client" | "team";
  subject_kind: string;
  subject: string;
  /** Числа, по которым сработало правило; набор свой у каждого правила. */
  numbers: Record<string, unknown>;
  is_new: boolean;
  /** Текст запроса из нынешнего снимка; null: запроса в нем нет, текст не хранится. */
  query: string | null;
  /** Наша статья; адрес только http(s). */
  article: { title: string; url: string | null } | null;
}
/** Сохраненный отчет одной недели. Числа Google и режиму поддержки не приходят (google_hidden). null у числа = нет данных. */
export interface WeeklyReport {
  week_start: string;
  /** Неделя пропущена из-за сбоя запусков: отчета по ней нет. */
  skipped: boolean;
  late: boolean;
  built_at: string;
  site: string | null;
  previous_week: DateRange | null;
  yandex: MonthSource[];
  google: MonthSource[];
  google_hidden: boolean;
  traffic: MonthlyReport["traffic"] | null;
  articles: {
    published_week: number;
    published_total: number;
    young: number;
    package: { obligation: number; published: number } | null;
    metrika: ContributionBlock | null;
    metrika_previous: Record<string, number | null>;
    google: ContributionBlock | null;
    yandex: {
      status: "ok" | "no_data";
      reason: string | null;
      impressions: number | null;
      clicks: number | null;
      not_covered: number;
      /** Неделя еще досчитывается: сумма за дни from..to (#2089). */
      preliminary: boolean;
      period: DateRange | null;
      days: number | null;
      days_total: number | null;
    };
  } | null;
  /** Индексация на конец недели и неделей раньше; только для команды. */
  indexing: { day: string; values: Record<string, number | null>; previous: Record<string, number | null> } | null;
  ai: {
    runs: { system: string; kind: "search" | "model"; measured_on: string; mention_share: number | null; note: AiRunNote | null }[];
    /** Дата последнего замера; runs пуст, а дата есть: на этой неделе не замеряли. */
    last_measured_on: string | null;
    /** Визиты роботов нейросетей по статьям блога; null: данных нет. Только для команды. */
    robots: number | null;
  } | null;
  /** С начала работы: только источники с числами. */
  start: MetricPeriods[];
  signals: {
    built: boolean;
    items: WeeklySignalItem[];
    /** Все ли правила посчитаны: иначе «ничего не заметили» сказать нельзя. */
    complete: boolean;
    not_counted: { rule: string; system: string; text: string }[];
    /** Режим поддержки: находки Google приходят только числом по правилу (решение 110). */
    google_counts: { rule: string; count: number }[];
  };
  /** Части, которые сервер не собрал из-за своей ошибки: это не «нет данных» и не ноль. */
  failed: string[];
  notes: { code: string; text: string }[];
  updates: MonthSearchUpdate[];
  /** Служебное для команды: свежесть источников и сколько статей в каком состоянии. */
  team: {
    sources: { key: string; title: string; status: HealthStatus; last_day: string | null; days_missing: number; days_empty: number }[];
    failed_parts: string[];
    review: { text: string; count: number }[];
  };
}
export interface TrafficSources {
  status: HealthStatus;
  reason: string | null;
  /** Длина окна в днях: 28, 90 или длина своего диапазона. */
  days: number;
  period: { from: string; to: string } | null;
  previous_period: { from: string; to: string } | null;
  /** Фильтр системы (решение 879): yandex и google оставляют только строку поиска этой системы, total это она же. */
  engine?: "all" | "yandex" | "google";
  previous_reason: string | null;
  /** Первый день с визитами, если он позже начала окна: экран подписывает «данные с ...». */
  data_from: string | null;
  fetched_at: string | null;
  /** ok, not_chosen (цели-заявки не выбраны), no_data; null: окна нет. */
  leads: "ok" | "not_chosen" | "no_data" | null;
  leads_text: string | null;
  rows: TrafficLine[];
  ai: TrafficLine[];
  total: TrafficLine | null;
  notes: string[];
}

/** Числа страницы или группы за окно (GET /api/site/pages, решение 872): null = нет данных, не ноль. */
export interface PageNumbers {
  visits: number | null;
  /** Визиты из поиска (любая поисковая система, по последнему переходу). */
  search: number | null;
  leads: number | null;
}
export type PageGroup = "echo" | "blog" | "pages";
export interface SitePageRow extends PageNumbers {
  key: string;
  /** Путь на основном имени сайта («/blog/x»), иначе имя и путь. */
  path: string;
  url: string;
  title: string | null;
  group: PageGroup;
  /** Прежнее окно той же длины; null: сравнения нет (previous_reason или страница вне неполного прежнего снимка). */
  previous: PageNumbers | null;
  /** Только у «Статей Echo AI»: день выхода. */
  published_on?: string | null;
}
export interface SitePageGroupSum extends PageNumbers {
  key: PageGroup;
  label: string;
  pages: number;
}
/** Страницы и статьи сайта по данным Метрики (GET /api/site/pages?period=28|90|start|custom, решение 872, Issue #760). */
export interface SitePages {
  status: HealthStatus;
  reason: string | null;
  period: AnalyticsPeriod;
  origin: string;
  range: { from: string; to: string } | null;
  previous_range: { from: string; to: string } | null;
  previous_reason: string | null;
  fetched_at: string | null;
  leads: "ok" | "not_chosen" | "no_data" | null;
  leads_text: string | null;
  total: (PageNumbers & { previous: PageNumbers | null }) | null;
  groups: SitePageGroupSum[];
  rows: SitePageRow[];
  /** Страницы за пределами снимка (их больше 500) одним числом. */
  rest: (PageNumbers & { pages: number }) | null;
  /** Визиты на другие имена сайта (зеркала, переводчики). */
  other: PageNumbers | null;
  /** Визиты, у которых Метрика не дала адрес страницы входа. */
  no_page: PageNumbers | null;
  /** Отчет Метрики больше предела: визиты страниц вне отчета и без адреса входа вместе, источник не разложен. */
  cut: PageNumbers | null;
  blog_url: string | null;
  /** site: раздел статей указан клиентом; path_names: определен по обычным именам раздела (blog, news, ...). */
  blog_by: "site" | "path_names" | null;
  /** Только у своих дат: за какие дни подряд страницы собраны. */
  days: DateRange | null;
  /** День первого визита на счетчике, если он внутри периода: раньше данных нет. */
  data_from: string | null;
  notes: string[];
}

/** queued: согласовано списком, ждет очереди. */
export type PageEditStatus = "proposed" | "queued" | "opening" | "open" | "merged" | "verified" | "diverged" | "closed" | "failed" | "stale" | "rejected" | "expired" | "rolled_back" | "replaced";
/** Место для ссылки в тексте страницы: wrap - слова абзаца становятся ссылкой, line - новый абзац «Читайте также». */
export interface PageLinkPlace {
  mode: "wrap" | "line";
  /** Место в файле, как его назвал сервер: возвращаем без изменений. */
  at: number;
  text: string;
  before: string;
  after: string;
}
export interface PageLinkSource { url: string; title: string; file_sha: string; places: PageLinkPlace[] }
/** Страницы, с которых можно сослаться на url. Пустой список: сами не нашли, страницу можно назвать вручную. */
export interface PageLinkOptions { url: string; title: string; sources: PageLinkSource[] }
/** Правка вышедшей страницы через репозиторий сайта (Issue #1359): заголовок и описание или ссылка в тексте. */
export interface PageEditItem {
  id: string;
  /** rollback: возврат прежнего текста отдельным запросом. */
  kind: "edit" | "rollback";
  /** Правка без согласия человека, по разрешению владельца (docs/PAGE-IMPROVE.md). */
  auto: boolean;
  url: string;
  status: PageEditStatus;
  /** Код причины; текст строит экран (pageEdit.ts). */
  error: string | null;
  /** Меняется только заголовок для поиска, заголовок самой статьи остается. */
  search_title: boolean;
  /** Заголовки для поиска, которые меняются вместе с заголовком статьи и отличаются от него. */
  other_titles: { before: string; after: string }[];
  before_title: string;
  after_title: string;
  /** null: описания в файле нет. */
  before_description: string | null;
  after_description: string | null;
  /** Ссылка, которую ставит (rollback: убирает) правка; null: правка заголовка и описания. */
  link: (Omit<PageLinkPlace, "at"> & { url: string; title: string }) | null;
  /** Метка предпросмотра: согласие относится к тому, что видел владелец. */
  preview_sha: string;
  pr_url: string | null;
  created_at: string | null;
  expires_at: string | null;
  approved_at: string | null;
  merged_at: string | null;
  verified_at: string | null;
  checked_at: string | null;
  can_approve: boolean;
  can_reject: boolean;
  can_check: boolean;
  can_rollback: boolean;
}
/** Что человек видел, когда разрешал: версия текста, репозиторий и адрес сайта. */
export interface SeenPermission { version: string; repo: string | null; site_url: string | null }
/** Дойдет ли правка до сайта (docs/SITE-REPO.md, раздел 3б). edits one: из очереди уходит одна правка, пока сайт ее не покажет.
 *  checked_at null: проверки еще не было. pages и missing: страниц раздела статей в карте сайта и сколько из них без файла. */
export type ReachState = "yes" | "part" | "no" | "unknown";
export interface SiteReach {
  edits: "ok" | "one" | "stopped";
  merges: "ok" | "stopped";
  match: ReachState;
  pages: number | null;
  missing: number | null;
  checked_at: string | null;
}
export interface PageEditState {
  available: boolean;
  reason: string | null;
  enabled: boolean;
  /** Правки согласует сотрудник Echo AI. false при enabled: согласует только владелец. */
  staff: boolean;
  /** Владелец принял нынешний текст: заголовки слабых страниц Echo AI меняет сам. */
  auto: boolean;
  /** Включали с прежним текстом разрешения: нужно прочитать новый и включить заново. */
  renew: boolean;
  version: string | null;
  /** К какому репозиторию и сайту относится разрешение: показываем рядом с текстом и отправляем обратно (Issue #1563). */
  repo: string | null;
  site_url: string | null;
  url_pattern: string | null;
  reach?: SiteReach | null;
  limits: { per_day: number; title_max: number; description_max: number };
  edits: PageEditItem[];
}
/** Показы и клики страницы в Google за 28 дней (from и to: первый и последний день). */
export interface ImproveNumbers { shows: number; clicks: number; position: number | null; from: string | null; to: string | null }
/** applying: правка идет на сайт; watching: ждем чисел; returning: возвращаем прежнее; done: итог есть; stopped: не дошла. */
export type ImproveStatus = "applying" | "watching" | "returning" | "done" | "stopped";
/** Страница, которую Echo AI улучшил сам (GET /api/site/page-improve, docs/PAGE-IMPROVE.md). */
export interface ImprovedPage {
  id: string;
  /** Запись WordPress: меняется только заголовок и без запроса в репозиторий. */
  wordpress: boolean;
  url: string;
  status: ImproveStatus;
  before_title: string;
  after_title: string;
  before_description: string | null;
  after_description: string | null;
  applied_at: string | null;
  /** Когда ждем числа для сравнения, только у watching. */
  due_at: string | null;
  result: "better" | "worse" | "same" | "unknown" | null;
  /** Код причины; текст строит экран (ImprovedPages.tsx). */
  reason: string | null;
  returned: boolean;
  before: ImproveNumbers | null;
  after: ImproveNumbers | null;
}
export interface PageImprove {
  /** Владелец разрешил улучшать без согласия на каждую правку. */
  enabled: boolean;
  /** Улучшение не остановлено у всех сразу. */
  running: boolean;
  /** Проверка страниц включена: без ее чисел слабых страниц не найти. */
  numbers: boolean;
  /** Страниц, для которых текст готовится или ждет очереди. */
  preparing: number;
  /** Оставили человеку: в заголовке или описании персональные данные. */
  personal: number;
  /** Счет по всем страницам: items это только последние. */
  counts: { total: number; better: number; returned: number; waiting: number };
  items: ImprovedPage[];
}
/** Ссылка на страницу с мест 11-30 поиска и что она дала (Issue #2054, docs/PAGE-LIFT.md). */
export interface LiftedPage {
  url: string;
  engine: "google" | "yandex";
  placed_at: string;
  due_at: string | null;
  result: "better" | "worse" | "same" | "unknown" | null;
  reason: string | null;
  before: ImproveNumbers | null;
  after: ImproveNumbers | null;
}
export interface PageLift {
  /** Сколько страниц ждет ссылки; pages это первые из них. */
  total: number;
  pages: { url: string; title: string | null }[];
  /** Дальше только в своем кабинете: сотруднику чисел поиска не показываем. */
  raised: number;
  waiting: number;
  items: LiftedPage[];
}
export type PageEditApi = Pick<Api, "getPageLift" | "getPageEdit" | "setPageEditPermission" | "readPageForEdit" | "proposePageEdit" | "findPageLinks" | "proposePageLink" | "autoPageLink" | "approvePageLinks" | "approvePageEdit" | "actPageEdit">;
/** Слабая страница в списке объединения (Issue #1359, этап 3). moving и returning: ее пачка в работе. */
export type PageMergeStatus = "proposed" | "queued" | "moving" | "verified" | "returning" | "rolled_back" | "rejected" | "expired" | "stale" | "failed" | "closed";
/** Строка списка: target null это «убрать из поиска», section это раздел markdown для сильной страницы. */
export interface PageMergeRow { url: string; target: string | null; section: string | null }
export interface PageMergeItem {
  id: string;
  /** Запрос, которым страницу убрали (PageMergeBatch.id). */
  batch: string | null;
  url: string;
  title: string;
  target: string | null;
  target_title: string | null;
  /** Текст раздела, только у ждущих согласия; дальше остается has_section. */
  section: string | null;
  has_section: boolean;
  status: PageMergeStatus;
  /** Код причины; текст строит экран (pageMerge.ts). */
  error: string | null;
  /** Что теряем, только у ждущих согласия. visited: заходили ли из поиска за 28 дней по Метрике, null: данных нет.
   *  old_redirects: ведут ли на страницу прежние переадресации, только у исхода «убрать»; unknown: файл не прочитан.
   *  linked_from: сколько страниц сайта ссылается на нее по индексу страниц, тоже только у исхода «убрать». */
  info: { words: number; heads: string[]; visited: boolean | null; old_redirects?: "yes" | "no" | "unknown" | null; linked_from?: number | null } | null;
  preview_sha: string;
  expires_at: string | null;
  approved_at: string | null;
  verified_at: string | null;
  can_rollback: boolean;
}
export interface PageMergeBatch {
  id: string;
  kind: "merge" | "rollback";
  status: "opening" | "open" | "merged" | "verified" | "stale" | "failed" | "closed" | "diverged";
  error: string | null;
  count: number;
  pr_url: string | null;
  created_at: string | null;
  merged_at: string | null;
  checked_at: string | null;
}
export interface PageMergeState {
  available: boolean;
  reason: string | null;
  enabled: boolean;
  /** Разрешил нынешний владелец: сотрудник может работать со списком. */
  version: string | null;
  /** Как в PageEditState. */
  repo: string | null;
  site_url: string | null;
  /** Очередь ждет решения человека: error это код причины. */
  paused: { error: string } | null;
  reach?: SiteReach | null;
  limits: { rows: number; open: number; batch: number; per_day: number; section_max: number };
  items: PageMergeItem[];
  batches: PageMergeBatch[];
}
export interface PageMergeProposed { state: PageMergeState; results: { url: string; error: string | null }[] }
export type PageMergeApi = Pick<Api, "getPageMerge" | "setPageMergePermission" | "proposePageMerge" | "approvePageMerge" | "actPageMerge" | "nudgePageMerge">;
/** Страница, прочитанная для формы: file_sha это версия файла, которую видел человек. */
export interface PageEditPage {
  url: string;
  file_sha: string;
  title: string;
  page_title: string;
  description: string | null;
  description_editable: boolean;
  /** Заголовок для поиска лежит отдельно: правим его, заголовок самой статьи остается. */
  search_title: boolean;
  /** Прежние заголовки для поиска, которые новый заголовок заменит заодно. */
  other_titles: string[];
}

export type PageTaskKind = "fix" | "title" | "merge" | "rework" | "links";
export type PageTaskStatus = "in_work" | "done" | "dismissed";
/** Страница очереди «Страницы в поиске» (решение 1344). null = нет данных, не ноль. */
export interface PageWatchRow {
  url: string;
  title: string | null;
  /** Код причины: состояние у Google, yandex_low_quality, google_not_taken, both, low_ctr. */
  reason: string;
  impressions: number | null;
  clicks: number | null;
  position: number | null;
  /** Визиты из поиска по Метрике за 28 дней. */
  visits: number | null;
  target_url: string | null;
  /** Группа идущей проверки ссылок: link (нужна ссылка) или control (не трогаем). */
  trial?: "link" | "control" | null;
}
/** Проверка ссылок с контрольной группой (Issue #861): страницы делит жребий, итог считает сервер. */
export interface PageTrial {
  running: { started_at: string; apply_until: string; check_from: string | null; linked: number; pages: number; todo: string[] } | null;
  last: { result: "helped" | "worse" | "not_proven" | "no_data"; reason: string | null; finished_at: string; link: PageTrialArm; control: PageTrialArm } | null;
  can_start: boolean;
  apply_days: number;
  watch_days: number;
}
/** Формат поста автора (docs/SOCIAL-POSTS.md). */
export type PostFormat = "oshibka" | "chek" | "vopros" | "vybor" | "primer";
/** Числа поста снимаются один раз, в возрасте age_days. null: нет данных, это не ноль. */
export interface PostResult {
  title: string;
  url: string | null;
  day: string;
  /** null: анонс собрал сервер, в сравнение форматов он не входит. */
  format: PostFormat | null;
  views: number | null;
  reactions: number | null;
  comments: number | null;
  reposts: number | null;
  visits: number | null;
  /** Рано: посту меньше age_days. */
  waiting: boolean;
  visits_waiting: boolean;
}
export interface PostChannel {
  channel: string;
  /** По чему сравнили форматы. null: постов или чисел пока мало. */
  basis: "visits" | "views" | null;
  formats: { format: PostFormat; state: "more" | "test" | "less"; posts: number; views: number | null; visits: number | null }[];
  posts: PostResult[];
}
/** GET /api/site/post-results (Issue #1131). next: день следующего пересчета. */
export interface PostResults {
  channels: PostChannel[];
  age_days: number;
  min_posts: number;
  next: string;
}

/** Итог последних закончившихся двух недель (docs/LEARNING-CYCLE.md). before и after null: сравнить не с чем. */
export interface PageCycle {
  from: string;
  to: string;
  before: PageCycleEdge | null;
  after: PageCycleEdge | null;
  topics: { at: string; raised: number; lowered: number } | null;
  links: "links_start" | "links_wait" | "links_on" | "links_stop" | "links_unproven" | "links_again" | "google_back" | null;
  /** Сколько новых статей за две недели советуем; null: совета нет. */
  pace: number | null;
}
export interface PageCycleEdge {
  day: string;
  read: number;
  indexed: number;
  checked: number;
  total: number;
}
export interface PageTrialArm {
  read: number;
  pages: number;
}
export interface PageTaskDone {
  url: string;
  kind: PageTaskKind;
  status: PageTaskStatus;
  target_url: string | null;
  /** Визиты из поиска за 28 дней на дату решения и сейчас; у слияния по странице, с которой слили. */
  base_visits: number | null;
  base_to: string | null;
  visits: number | null;
}
/** Причина, по которой страницы сайта не попадают в поиск. site: нашла наша проверка. pages null: числа страниц нет. */
export interface SearchProblem {
  engine: "google" | "yandex" | "site";
  code: string;
  title: string;
  text: string;
  pages: number | null;
  /** Когда нашли и когда видели последний раз. */
  since: string | null;
  seen: string | null;
  /** Где стоят мертвые ссылки и куда они ведут, только у dead_link. Нет поля: прежний сервер. */
  links?: { page: string; to: string[] }[];
}
/** Последняя статья, которую Google не взял; blog: вышла в блоге на поддомене, такие Echo AI не правит. */
export interface StuckArticle { url: string; title: string | null; blog: boolean; reason: string }
/** Где статьи, из-за которых стоит выпуск. null: не знаем. */
export type StuckPlace = "site" | "blog" | "both";
/** Проверка страниц сайта в поиске (GET /api/site/page-watch, решение 1344). В режиме поддержки 403. */
export interface PageWatch {
  enabled: boolean;
  /** Выключена не человеком: ближайший суточный проход включит ее сам, когда Google готов. */
  starts_itself: boolean;
  problems: SearchProblem[];
  /** Почему проверку не включить: not_connected, action_required, no_permission, no_site. */
  not_ready: string | null;
  run: { at: string | null; status: "ok" | "partial" | "error" | null; error: string | null };
  total: number | null;
  checked: number | null;
  indexed: number | null;
  yandex_in_search: number | null;
  buckets: Record<string, number | null>;
  /** auto: held (запрет поставила сама проверка), released (владелец его снял), null. */
  gate: { hold_new: boolean; auto: "held" | "released" | null; by: ("share" | "recent" | "owner")[]; stuck: number | null; articles: StuckArticle[]; place: StuckPlace | null; min_share: number; blocked: boolean; reason: string | null };
  numbers: { from: string; to: string } | null;
  visits: { search: number | null; previous: number | null; from: string | null; to: string | null };
  groups: { kind: PageTaskKind; count: number; rows: PageWatchRow[] }[];
  decided: PageTaskDone[];
  /** null: проверка страниц выключена или сервер о проверке ссылок не знает. */
  trial: PageTrial | null;
  cycle: PageCycle | null;
  history: { day: string; total: number; checked: number; indexed: number; yandex_in_search: number | null }[];
}

/**
 * Раздел «Нейросети», контрольные вопросы (GET /api/ai-panel/results, Issue #610, решение 159). Только замеры live:
 * поддельные клиенту не приходят. Доля считается по полным ответам; null = вывода нет (note), не ноль.
 */
export type AiRunNote = "small_sample" | "not_done" | "limit";
export interface AiRunRow {
  planned_for: string;
  /** Дата замера для показа: день фактического окончания по Москве (замер мог ждать ключа или службы). */
  measured_on: string;
  status: "done" | "limit" | "failed";
  panel_version: number;
  conclusion: boolean;
  mention_share: number | null;
  link_share: number | null;
  note: AiRunNote | null;
  general_total: number;
  general_answered: number;
  branded: { total: number; answered: number; linked: number };
  /** Версия списка вопросов сменилась: с предыдущим замером не сравнивать. */
  series_break: boolean;
}
export interface AiSystemRow {
  system: string;
  kind: "search" | "model";
  model: string | null;
  model_version: string | null;
  region_applied: string | null;
  /** От новых к старым. */
  history: AiRunRow[];
}
export interface AiAnswerFlags {
  system: string;
  kind: "search" | "model";
  status: "ok" | "partial" | "no_answer" | "limit";
  /** Название или домен в ответе. null = нет данных (ответа нет или он оборван). */
  mentioned: boolean | null;
  linked: boolean | null;
}
export interface AiQuestionRow {
  key: string;
  kind: "general" | "branded";
  text: string;
  answers: AiAnswerFlags[];
}
export interface AiResults {
  /** null = список вопросов еще не утвержден. */
  panel_version: number | null;
  /** Около какой даты следующий замер; null, пока расписание не работает (дату не обещаем). */
  next_planned: string | null;
  systems: AiSystemRow[];
  questions: AiQuestionRow[];
}
/** GET /api/ai-panel/results/{key}: ответы последнего замера каждой системы на один вопрос. */
export interface AiAnswer extends AiAnswerFlags {
  planned_for: string;
  measured_on: string;
  model: string | null;
  /** null: ответа нет или текст удален по сроку хранения (purged). */
  text: string | null;
  purged: boolean;
  sources: string[];
}
export interface AiQuestionAnswers {
  key: string;
  text: string;
  answers: AiAnswer[];
}

/**
 * GET /api/ai-bots (Issue #611, docs/AI-BOTS.md): заходы роботов ИИ на статьи блога на нашем поддомене. Визит робота не
 * цитирование и не рекомендация. Состояния без чисел (no_blog, blog_not_live, no_collector, unknown) это «нет данных», не ноль.
 * Адресов и строк агента в ответе нет. В режиме поддержки 403.
 */
export type AiBotsState = "ok" | "no_blog" | "blog_not_live" | "no_collector" | "unknown";
export interface AiBotClass {
  class: string;
  label: string;
  hits: number;
  confirmed: number;
}
export interface AiBotFamily {
  family: string;
  publisher: string;
  class: string;
  hits: number;
}
export interface AiBots {
  state: AiBotsState;
  days: number;
  since: string | null;
  until: string | null;
  host: string | null;
  /** Служба подсчета писала не позже 30 минут назад. null: состояние службы не пришло. */
  fresh: boolean | null;
  flushed_at: string | null;
  classes: AiBotClass[];
  families: AiBotFamily[];
  /** Заходы, не прошедшие проверку адреса: в числа не входят. */
  fake_hits: number;
  top_paths: { path: string; hits: number }[];
}

/**
 * GET /api/site/traffic-sources (Issue #613, решение 149): переходы людей из нейросетей по ссылке из ответа (Метрика, без
 * роботов). Из ответа берем только нужное блоку «Люди из нейросетей». Нет данных = null, не ноль.
 * Поддержке маршрут открыт (решение 149 п. 7), но блок «Люди из нейросетей» его там пока не запрашивает.
 */
export type TrafficLeads = "ok" | "not_chosen" | "no_data";
export interface TrafficAiRow {
  key: string;
  label: string;
  visits: number;
  /** null: заявки не посчитаны (цели не выбраны или нет данных). */
  leads: number | null;
  /** Визиты и заявки прежнего окна; null: прежнего окна нет. */
  previous: { visits: number; leads: number | null } | null;
}
export interface TrafficAi {
  status: HealthStatus;
  reason: string | null;
  days: number;
  period: { from: string; to: string } | null;
  previous_period: { from: string; to: string } | null;
  data_from: string | null;
  fetched_at: string | null;
  leads: TrafficLeads | null;
  leads_text: string | null;
  /** Группа «нейросети» целиком; null: окно без чисел. */
  total: TrafficAiRow | null;
  /** По системам, только с переходами в одном из двух окон. */
  systems: TrafficAiRow[];
  notes: string[];
}

/**
 * План оптимизации сайта (GET и POST /api/site/plan, Issue #364): что исправить, где, почему, насколько срочно и кто может.
 * Сайт только читается. Нет данных = status no_data у проверки с причиной, не «в порядке» и не ноль.
 */
export type PlanPriority = "high" | "medium" | "low";
export type PlanRole = "client" | "developer" | "hosting";
export type PlanCheckStatus = "ok" | "problem" | "no_data";
export interface PlanSource {
  name: string;
  /** crawl, probe или integration (Вебмастер, PageSpeed). */
  kind: string;
  /** Когда получены данные (ISO). null = дата неизвестна. */
  checked_at: string | null;
}
export interface PlanItem {
  id: string;
  group: string;
  /** problem: найдено на сайте; recommendation: совет, не ошибка. */
  kind: "problem" | "recommendation";
  priority: PlanPriority;
  title: string;
  what: string;
  /** Адреса или строки «откуда → куда»; не больше 20, остальное считает count. */
  where: string[];
  count: number;
  of: number;
  why: string;
  fix: string;
  fix_by: PlanRole[];
  /** fits: подходит под будущую безопасную правку (#365); available: правка уже включена (пока всегда false). */
  adapter: { fits: boolean; available: boolean; note: string | null };
  source: PlanSource;
}
export interface PlanCoverage {
  id: string;
  title: string;
  group: string;
  status: PlanCheckStatus;
  reason: string | null;
  source: PlanSource | null;
}
export interface OptimizationPlan {
  status: "ok" | "no_data";
  reason: string | null;
  site_url: string | null;
  engine: string;
  checked_at: string | null;
  built_at: string | null;
  crawl: { checked: number; found: number; stop: string | null; partial: boolean; skipped_by_robots: number };
  items: PlanItem[];
  coverage: PlanCoverage[];
  totals: { items: number; high: number; medium: number; low: number; checks: number; ok: number; no_data: number };
  groups: Record<string, string>;
  note: string;
}
/** Стратегия продвижения сайта (Issue #452, docs/STRATEGY.md). */
export type StrategyPriority = "high" | "medium" | "low";
export type StrategyDecision = "new" | "update" | "refuse" | "check";
export interface StrategyDemand {
  count: number;
  month: string;
  region: string | null;
  checked_at: string;
  source: string;
  /** чей это спрос: запрос людей из снимка; у ручного набора его может не быть */
  phrase?: string | null;
}
export interface StrategyTopic {
  key: string;
  cluster: string;
  query: string;
  intent: string;
  intent_text: string;
  asset: string | null;
  reason_external: string | null;
  demand: StrategyDemand | null;
  /** noindex: ближайшая своя страница закрыта от индексации (Issue #624): она все равно своя. */
  nearest: { url: string | null; slug: string | null; title: string | null; kind: string; noindex?: boolean } | null;
  decision: StrategyDecision;
  decision_reason: string;
  /** Что ответило правило до решения человека Echo AI (Issue #624); у версий до этой правки нет. */
  rule_decision?: StrategyDecision;
  /** Решение человека Echo AI по теме: «новая» вместо «нужна проверка» или «отказ» с причиной. applied: изменило итог. */
  review?: StrategyReview | null;
  priority: StrategyPriority;
  reasons: string[];
  /** Отклонена клиентом сейчас (после сборки тоже). */
  vetoed_now: { reason: string | null; at: string | null } | null;
  page_check: string;
  pages_checked: number;
  /** Комментарий клиента к теме без отклонения (приоритет 3 владельца 18.12.2026). Нет комментария или версия старая: null. */
  note?: { text: string; at: string | null } | null;
  /** Тема выбрана клиентом из резерва на место другой (replaces: запрос замененной темы). */
  pinned?: { replaces: string | null } | null;
}
/** Где тема плана сейчас на пути от темы до опубликованной страницы (сервер: strategy_plan.py). */
export type PlanStage =
  | "topic"
  | "queued"
  | "preparing"
  | "review"
  | "revision"
  | "approved"
  | "awaiting"
  | "problem"
  | "published"
  | "rejected"
  | "withdrawn"
  | "page_update";
export interface StrategyPlanItem {
  key: string;
  stage: PlanStage;
  /** Дата ГГГГ-ММ-ДД по Москве: плановая (plan), у подготовленной статьи ее дата (article), у вышедшей день выхода (published). */
  date: string | null;
  date_kind: "plan" | "article" | "published" | null;
  /** Срок по графику прошел, а статья еще не вышла. */
  late: boolean;
  article_id: string | null;
  url: string | null;
  /** Готовая статья ждет решения клиента: сама не выйдет. */
  needs_client?: boolean;
  /** Заголовок статьи этой темы. */
  title?: string | null;
  /** Где стоит текст каждого канала. Канала, куда статья не пойдет, здесь нет. */
  channels?: PlanChannel[];
}
/** out вышло, approved текст утвержден (пост клиентом, статья еще и системой), waits ждет «Утвердить», auto утверждать не нужно, sent отправлено и ждем итога, failed не вышло. */
export type PlanChannelState = "out" | "approved" | "waits" | "auto" | "sent" | "failed";
export interface PlanChannel {
  channel: string;
  state: PlanChannelState;
  to_dzen: boolean;
}
export interface StrategyPlanView {
  /** График: нет данных, пока нет плана или потолка статей в месяц; `basis` approved от даты согласования, preview «если согласовать сегодня». */
  schedule: { status: string; reason: string | null; basis: "approved" | "preview" | null; from: string | null; per_month: number | null; window_days: number | null; lead_days: number | null };
  items: StrategyPlanItem[];
  /** Ключи допущенных тем, которые не вошли в план: из них можно выбрать замену. */
  reserve: string[];
  /** Замену можно сделать сейчас: версия актуальна и план не согласован (планы согласует система: и после согласования). */
  swap: boolean;
}
export interface StrategyReview {
  decision: "new" | "refuse";
  reason: string | null;
  at: string | null;
  applied: boolean;
}
/** Индекс страниц сайта по карте сайта (Issue #624): полный, когда карта прочитана целиком и по каждому адресу есть ответ. */
export interface StrategyPageIndex {
  complete: boolean;
  /** Неполный, но почти: карта сайта прочитана целиком, пробелов не больше малой доли. Новые темы разрешены. */
  near?: boolean;
  total: number;
  read: number;
  unreadable: number;
  pending: number;
  sitemap_state: string | null;
  running: boolean;
  /** Своих ссылок на прочитанных страницах не видно (страница прочитана не вся или адрес глубже предела). */
  lost?: number;
  /** Адресов больше предела списка. */
  cut?: boolean;
}
export interface StrategyStateItem {
  key: string;
  title: string;
  origin: string | null;
  status: string;
  reason: string | null;
  observed_at: string | null;
  items: { label: string; value: number | null; unit: string; text: string | null }[];
}
export interface StrategyResult {
  built_at: string | null;
  site_url: string | null;
  goals: Record<string, { label: string; value: string | null; reason: string | null }>;
  state: StrategyStateItem[];
  site_actions: { status: string; reason: string | null; built_at: string | null; items: { id: string; title: string; priority: string; count: number; of: number }[] };
  pages: { status: string; checked: number; index: StrategyPageIndex | null };
  clusters: { name: string; priority: StrategyPriority | null; topics: string[]; admitted: number; reason: string }[];
  topics: StrategyTopic[];
  month_plan: { status: string; reason: string | null; month_articles: number | null; topics: string[] };
  topic_set: { source: string; generator: string | null; imported_at: string | null; count: number; brief_match: boolean } | null;
  note: string;
}
export interface StrategyState {
  site: string | null;
  /** Планы месяца согласует система (решение 1267, режим по умолчанию). Нет поля: сервер прежней версии, согласует клиент. */
  auto_approve?: boolean;
  strategy: { version: number; built_at: string | null; plan_sha: string; approved: boolean; approved_at: string | null; result: StrategyResult;
    /** Эту версию согласовала система, а не владелец проекта. */
    approved_by_system?: boolean;
    /** Передача плана (#548). `waiting` до подтверждения, `handed` после сверки манифеста или ручной выдачи архива (`handed_at`). Без статуса возвращается null. */
    generation?: { state: "waiting" | "handed"; handed_at: string | null } | null;
    /** Плановые даты, этап подготовки по каждой теме и резерв для замены (приоритет 3 владельца 18.12.2026). */
    plan?: StrategyPlanView | null } | null;
  versions: { version: number; built_at: string | null; approved_at: string | null }[];
  topic_set: { source: string; count: number; imported_at: string | null } | null;
  vetoes: { key: string; query: string; reason: string | null; rejected_at: string | null }[];
  /** Что изменилось после сборки последней версии (site_changed, topics_changed, vetoes_changed, brief_changed, month_changed, plan_changed). */
  stale: string[];
  builds_left: number;
  /** Числа Вордстата сервер отдает только своим проектам (решение владельца 28.12.2026). false: спроса в ответе нет, колонку не показываем. */
  demand_shown?: boolean;
}
export interface SitePlanState {
  site: string | null;
  /** Запуск идет сейчас: экран опрашивает сервер, пока не придет результат. */
  running: boolean;
  started_at: string | null;
  finished_at: string | null;
  plan: OptimizationPlan | null;
  /** Адрес сайта сменился после запуска: план относится к прежнему адресу. */
  outdated: boolean;
  /** Через сколько секунд можно запустить заново (0 = можно). */
  retry_after: number;
  /** Сайт сохранен, а диагностика этого адреса еще не запускалась (Issue #439): ее поставит сервер или экран «Обзор». */
  waiting: boolean;
  /** Проверка закончилась «нет данных», сервер повторит ее сам в это время; null: сам не повторит. */
  retry_at?: string | null;
}

/** «О компании» с автозаполнением с сайта (решение 935, docs/COMPANY-PROFILE.md, раздел 8.3). Пакет П0: контракт; экран и логика в П2 и П3.
 * Все маршруты /api/company-profile за выключателем ECHO_COMPANY_PROFILE: для клиента вне значения 404 `feature_off`, кабинет оставляет прежнюю анкету. */
export type CompanyItemStatus = "found" | "suggested" | "confirmed" | "needs_input";
export type CompanyItemOrigin = "site" | "system" | "client" | "brief";
/** Состояние извлечения: not_started (запуска нет), queued и running (идет изучение), done, partial, unavailable (сайт не отвечает), skipped, failed. */
export type CompanyAnalysisStatus = "not_started" | "queued" | "running" | "done" | "partial" | "unavailable" | "skipped" | "failed";
export interface CompanyConflictOption {
  text: string;
  page_title: string | null;
  quote: string;
}
export interface CompanyItem {
  id: string;
  text: string;
  status: CompanyItemStatus;
  origin: CompanyItemOrigin;
  /** Цены, гарантии, лицензии, достижения, числа о компании: показываются только в развернутом блоке «Цены, цифры и обещания» с цитатами. */
  sensitive: boolean;
  /** Откуда взято: заголовок страницы (у найденного и предложенного); сама цитата приходит запросом GET /api/company-profile/sources?item=. */
  sources: { page_title: string | null }[];
  /** Для «нужно уточнить»: противоречащие варианты с цитатами; иначе null. */
  conflict: CompanyConflictOption[] | null;
  /** Услуга или регион «в первую очередь» (пример: «В первую очередь: А, Б» в анкете). */
  priority?: boolean;
  /** Причина одной фразой: у «предложено системой» почему предложено («по словам «для бизнеса» на 3 страницах»),
   * у «нужно уточнить» что уточнить (пакет П3, раздел 6.1). Нет причины: null или поля нет. */
  reason?: string | null;
}
export interface CompanyField {
  /** Поле анкеты (BriefField): company, services, price_note, experience, audience, regions и другие поля раздела «О компании». */
  id: string;
  required: boolean;
  /** Блок «Дополнительно»: свернут, пока клиент его не раскрыл; в `seen` подтверждения входит только раскрытый. */
  collapsed: boolean;
  items: CompanyItem[];
  /** Что показать, когда пусто («Не нашли на сайте»). */
  empty_text: string | null;
}
export interface CompanyQuestionOption {
  id: string;
  label: string;
  /** Выбран сейчас: ответ клиента, а пока ответа нет, предвыбор системы (раздел 6.3). */
  preselected: boolean;
  /** Вариант предложила система по признакам сайта (аудитория «Компании», найденные отрасли): пометка «Предложено системой». */
  suggested?: boolean;
}
export interface CompanyQuestion {
  /** Вопросы раздела 6.3: q_services, q_audience, q_regions, q_goal, q_avoid (решение 967). Ответ кабинет шлет операцией
   * choose ({field: id вопроса, value: id выбранных вариантов через запятую, весь выбор целиком}), свой ответ операцией
   * set_text ({field: id вопроса, value: текст, без item_id; пустой текст убирает}). */
  id: string;
  /** Поле анкеты, куда идет ответ (services, audience, regions, goal, banned_words). */
  field?: string;
  text: string;
  options: CompanyQuestionOption[];
  multiple: boolean;
  /** Свой ответ клиента текстом или пусто. */
  own?: string;
}
export interface CompanyProfileState {
  enabled: boolean;
  analysis: { status: CompanyAnalysisStatus; pages_read: number; facts: number; finished_at: string | null; reason_text: string | null };
  fields: CompanyField[];
  questions: CompanyQuestion[];
  /** Сколько предложений повторного обхода ждет решения. */
  changes_pending: number;
  /** Версия черновика: растет на каждой записи; confirm и PATCH шлют ее назад (409 version_conflict). */
  version: number;
  saved_at: string | null;
  confirmed_at: string | null;
  /** Есть неподтвержденное: кнопка «Подтвердить» основная. */
  needs_confirm: boolean;
  /** Поля, пришедшие с сайта после показа клиенту: их надо проверить. */
  unseen: string[];
  /** Обязательные поля анкеты без значения. */
  required_missing: string[];
}
export type CompanyDraftOp = {
  op: "set_text" | "add" | "remove" | "move" | "mark_priority" | "choose" | "resolve" | "rebase";
  field: string;
  item_id?: string;
  value?: string;
  /** У rebase: чье значение оставить после `field_changed`. */
  keep?: "draft" | "brief";
};
export interface CompanyConfirmBody {
  version: number;
  /** Версия черновика, показанная клиенту: элементы новее не подтверждаются. */
  seen_version: number;
  /** Несохраненные правки, применяются первыми. */
  ops: CompanyDraftOp[];
  /** Поля, показанные клиенту (свернутое «Дополнительно» входит, только если его раскрывали). */
  seen: string[];
}
export interface CompanyConfirmResult {
  confirmed_at: string;
  fields: string[];
  /** Поля «нужно уточнить», оставшиеся неподтвержденными. */
  left: string[];
  unseen: string[];
  /** Элементы новее показанной версии, оставшиеся неподтвержденными (решение 967). */
  new_items?: string[];
  version?: number;
}
export interface CompanyChange {
  id: string;
  field: string;
  action: "add" | "replace" | "remove";
  item_id: string | null;
  old_text: string | null;
  new_text: string | null;
  sources: { page_title: string | null; quote: string }[];
}
export interface CompanySource {
  page_url: string;
  page_title: string | null;
  quotes: string[];
  captured_at: string;
}

/** Карточка клиента в админке, раздел «О компании» (решение 935, раздел 6.6): все, что видит клиент, плюс запуски изучения
 * с кодами причин и версией правил, отброшенное числом, журнал подтверждений (поля без значений) и предложения изменений.
 * GET /api/admin/clients/{id}/company-profile, админ и поддержка, только чтение. Технические сведения облачного брифа
 * (хеш, одобрение, выгрузки) по-прежнему в «Действиях» карточки (BriefPublicPanel). */
export interface AdminCompanyRun {
  status: CompanyAnalysisStatus;
  /** Код причины (dns, server_error, robots_closed, script_site...) или null. */
  reason: string | null;
  reason_text: string | null;
  trigger: string | null;
  pages_read: number;
  facts: number;
  extractor_version: string | null;
  started_at: string | null;
  finished_at: string | null;
  /** Хост сайта, для которого шел запуск (решение 967). */
  host?: string | null;
}
export interface AdminCompanyConfirm {
  confirmed_at: string;
  fields: string[];
  /** Короткий хеш облачного брифа до и после подтверждения (решение 967); кто подтвердил, сервер не отдает. */
  brief_sha_before: string | null;
  brief_sha_after: string | null;
}
/** Факт последнего законченного запуска изучения (таблица company_profile_fact, раздел 5.2): значение, дословная цитата,
 * страница и правило, которое его нашло. Телефонов, почты и имен нет: они отброшены до записи (раздел 4.3). */
export interface AdminCompanyFact {
  field: string;
  /** Вид факта: service, price, region, experience и т.п. (раздел 4.3). */
  kind: string;
  value: string;
  /** Одна или две дословные цитаты. */
  quotes: string[];
  page_path: string;
  page_title: string | null;
  /** Имя правила извлечения (версия правил у запуска, extractor_version). */
  rule: string;
  sensitive: boolean;
}
export interface AdminCompanyProfile {
  profile: CompanyProfileState;
  runs: AdminCompanyRun[];
  /** Отброшено при извлечении числом по причинам, если сервер отдает (необязательно). */
  /** null: запуск отброшенное не считал. */
  dropped: Record<string, number> | null;
  confirms: AdminCompanyConfirm[];
  /** Предложения повторного обхода, ждущие решения клиента. */
  changes: CompanyChange[];
  /** Факты последнего запуска для текущего хоста (раздел 8.3а). */
  facts: AdminCompanyFact[];
}

/** Безопасная правка сайта (Issue #365, решение 109): GET /api/site/edit и действия. Наши записи: заголовок и краткое описание. Старые записи сайта: еще внутренняя ссылка в тексте и новый текст статьи. */
export type SiteEditStatus = "proposed" | "applying" | "verified" | "failed" | "unknown" | "stale" | "rolling_back" | "rolled_back" | "rejected" | "expired";
/** Только у старых записей: link внутренняя ссылка в тексте, text новый текст статьи, merge адрес ведет на другую статью, trash статья в корзине. */
export type SiteEditField = "title" | "excerpt" | "link" | "text" | "merge" | "trash";
/** Статья уходит: куда поведет ее адрес (у корзины пусто) и что теряем. linked: сколько страниц на нее ссылаются; visits: визиты из поиска за 28 дней, только сотруднику. null: данных нет. */
export interface SiteEditRetire { url: string; title: string; words: number; headings: string[]; linked: number | null; visits: number | null }
/** Ссылка в тексте записи: куда ведет, на каких словах, и что читатель видит вокруг них. */
/** line: ссылка встает отдельным абзацем «Читайте также» после абзаца before; иначе ею становятся слова words между before и after. */
export interface SiteEditLink { url: string; title: string; words: string; before: string; after: string; line: boolean }
export interface SiteEditItem {
  id: string;
  publication_id: string;
  /** Старая запись сайта (Issue #1590): предложил и согласовал сотрудник Echo AI. */
  old: boolean;
  /** Echo AI изменил сам, по разрешению владельца. */
  auto: boolean;
  post_url: string;
  field: SiteEditField;
  link: SiteEditLink | null;
  retire: SiteEditRetire | null;
  before: string;
  after: string;
  basis: string;
  status: SiteEditStatus;
  status_text: string;
  /** Код причины (сбой, отказ, сверка); текст строит экран. */
  error: string | null;
  /** Метка предпросмотра: уходит вместе с согласием, чтобы согласие относилось к тому, что вы видели. */
  before_sha: string;
  created_at: string | null;
  expires_at: string | null;
  verified_at: string | null;
  can_approve: boolean;
  can_reject: boolean;
  can_rollback: boolean;
  can_check: boolean;
}
export interface SiteEditPost {
  publication_id: string;
  post_id: number;
  url: string;
  article_title: string;
}
export interface SiteEditEvent {
  at: string | null;
  edit_id: string | null;
  actor: string;
  action: string;
  outcome: string;
}
export interface SiteEditState {
  available: boolean;
  /** no_site, not_wordpress, no_access или null. */
  reason: string | null;
  enabled: boolean;
  /** Сайт, к которому относится разрешение: экран показывает его рядом с условиями и возвращает при включении. */
  site_url: string | null;
  note: string;
  limits: { per_day: number; used_today: number; title_max: number; excerpt_max: number };
  posts: SiteEditPost[];
  edits: SiteEditItem[];
  journal: SiteEditEvent[];
  /** Старые записи сайта. open: их открывает доступ (отметка в плагине); enabled: владелец разрешил; allowed: сотрудник может править сейчас; text: и переписать текст статьи; retire: почему нельзя объединить или убрать статью, null: можно; current: владелец принял нынешний текст разрешения. */
  old: { open: boolean; enabled: boolean; allowed: boolean; auto: boolean; text: boolean; retire: string | null; current: boolean };
}
/** Кусок текста записи для показа. insert: видео, форма, скрипт, картинка или таблица с сайта, n: ее номер; more: граница анонса. */
export interface OldTextBlock { kind: "h" | "p" | "li" | "quote" | "insert" | "more"; text: string; n: number }
/** Прежний текст записи, с которого сотрудник начинает новый. must: вставка останется обязательно. min и max: знаков в новом тексте. */
export interface OldText { url: string; title: string; words: number; blocks: OldTextBlock[]; draft: string; inserts: { n: number; what: string; must: boolean }[]; min: number; max: number }
/** Прежний и новый текст рядом. dropped: картинки и таблицы, которых в новом нет; moved: вставки, которым места не назвали, они в конце. */
export interface OldTextPair { before: OldTextBlock[]; after: OldTextBlock[]; dropped: string[]; moved: string[] }
/** Правка старых записей сотрудником: /api/admin/clients/{id}/site-edit, раздел «Клиенты». Разрешение включает только владелец. */
export interface OldPostsApi {
  getOldPosts(): Promise<SiteEditState>;
  /** Предпросмотр по адресу записи: сайт только читаем. У поля link value это адрес страницы, куда поставить ссылку, у text новый текст в Markdown, у merge адрес сильной статьи, у trash пусто. */
  proposeOldPost(input: { url: string; field: SiteEditField; value: string }): Promise<SiteEditState>;
  /** confirm: сотрудник отдельно подтвердил корзину. */
  actOldPost(item: Pick<SiteEditItem, "id" | "before_sha">, kind: "approve" | "reject" | "rollback" | "check", confirm?: boolean): Promise<SiteEditState>;
  /** POST .../text: прочитать прежний текст записи. На сайте ничего не меняется. */
  readOldPost(url: string): Promise<OldText>;
  /** GET .../{id}/text: прежний и новый текст правки. */
  oldPostText(id: string): Promise<OldTextPair>;
}
/** Отметка «вышло», которую поставил человек в ручной публикации. Раздел «Клиенты». */
export interface ManualMark {
  id: string;
  title: string;
  channel: AttentionChannel;
  url: string | null;
  published_at: string | null;
}
export interface SiteEditProposal {
  publication_id: string;
  field: SiteEditField;
  value: string;
}

/** Подключение канала в работе: код выдан и ждет поста в канале или канал найден и ждет подтверждения владельца. */
export type TelegramPending =
  | { state: "waiting"; expires_at: string }
  | { state: "found"; expires_at: string; found_at: string; channel: string | null; channel_title: string | null; /** Для какого сайта разрешают анонсы: по данным сервера, окно могло устареть. */ site: string | null };

/** Telegram-канал клиента, куда публикует общий бот Echo AI (GET /api/connections/telegram). */
export interface TelegramAccess {
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. Нет: старый сервер или не подключено. */
  version?: string | null;
  status: "none" | "active" | "needs_action";
  reason: string | null;
  /** Имя бота Echo AI без @. null: бот не настроен, подключить канал нельзя. */
  bot: string | null;
  /** Ссылка Telegram: выбрать канал и добавить бота с правом публиковать. */
  add_url: string | null;
  channel: string | null;
  channel_title: string | null;
  checked_at: string | null;
  pending: TelegramPending | null;
  /** Анонсы новых статей уходят в канал сами. Выключено, пока сервер прямо не сказал «включено». */
  autopost: boolean;
  /** Что показывает переключатель анонсов (канал, сайт, разрешение): возвращаем серверу вместе с решением. */
  autopost_version: string | null;
  /** О статьях какого сайта анонсы: по данным сервера, окно могло устареть. */
  site: string | null;
  consent_version: string;
  problem: string | null;
}
export interface TelegramConfirm {
  found_at: string;
  consent: boolean;
  consent_version: string;
}

/** Сообщество ВКонтакте клиента (GET /api/connections/vk). Ключ сообщества обратно не возвращается никогда. */
export interface VkAccess {
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. Нет: старый сервер или не подключено. */
  version?: string | null;
  status: "none" | "active" | "needs_action";
  reason: string | null;
  group: string | null;
  group_url: string | null;
  checked_at: string | null;
  autopost: boolean;
  /** Можно ли подключить сообщество: сервер может закрыть новые подключения (docs/VK.md). */
  available: boolean;
  consent_version: string;
  problem: string | null;
}
/** Профиль Threads клиента (GET /api/connections/threads). Токен профиля обратно не возвращается никогда. */
export interface ThreadsAccess {
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. */
  version?: string | null;
  status: "none" | "active" | "needs_action";
  reason: string | null;
  profile: string | null;
  profile_url: string | null;
  checked_at: string | null;
  autopost: boolean;
  /** Можно ли подключить профиль этому человеку (docs/THREADS.md). */
  available: boolean;
  /** Приложение Echo AI в Meta настроено (админка, «Ключи и боты»). */
  ready: boolean;
  consent_version: string;
  problem: string | null;
}
/** Канал клиента в Дзене (GET /api/connections/dzen): адрес назвал владелец проекта, сам перенос Echo AI не видит. */
export interface DzenAccess {
  url: string | null;
  /** Публичное имя подключенного Telegram-канала без @: из него Дзен берет посты. null: переносить нечего. */
  telegram: string | null;
  setup: DzenSetup;
  /** Что показала проверка метатега: только в ответе на сохранение и проверку. */
  check?: DzenCheck;
}
export interface DzenSteps { site: string | null; site_confirmed?: boolean; subscribers?: number; status?: "none" | "sent" | "accepted" | "rejected" }
/** Шаги подключения. Подтверждение сайта, подписчиков и ответ Дзена называет клиент, Echo AI их не видит. */
export interface DzenSetup {
  site: string | null;
  /** Кто ставит метатег: blog и plugin сами, manual тот, кто ведет сайт. */
  via: "blog" | "plugin" | "manual" | null;
  tag: string | null;
  tag_seen_at: string | null;
  site_confirmed: boolean;
  subscribers: number | null;
  status: "sent" | "accepted" | "rejected" | null;
  status_at: string | null;
  /** Что нужно от клиента: нажать «Проверить», подать заявку, починить ленту. */
  ask?: "dzen_tag" | "dzen_ready" | "dzen_down" | null;
}
export interface DzenCheck {
  found: "seen" | "absent" | "no_data";
  problem: "no_plugin" | "no_access" | "paused" | "forbidden" | "failed" | "busy" | null;
}
/** Картинка канала Дзена (GET /api/connections/dzen/avatar): PNG 600x600 строкой data:. site: значок сайта клиента. */
export interface DzenAvatar {
  image: string;
  source: "site" | "letters";
}
/** Лента полных статей для Дзена (GET /api/connections/dzen/feed): то, что сейчас лежит на сайте клиента. */
export interface DzenFeed {
  feed: string | null;
  /** Ленту кладет Echo AI (блог на поддомене). Нет: ее ставит тот, кто ведет сайт. */
  managed: boolean;
  /** Ленту отдает плагин Echo AI Connect на сайте клиента. */
  plugin: boolean;
  /** no_data: прочитать не вышло. cyrillic: Дзен не берет ленту с кириллического домена. blog_wait: блог еще не подключен. */
  state: "ok" | "blog_wait" | "not_found" | "broken" | "no_data" | "no_site" | "cyrillic";
  items: number;
  recent: number;
  bad: number;
  ready: boolean;
  need: { items: number; recent: number; subscribers: number };
}
/** Страница ключей сообщества по его адресу. url нет: номер не узнали, сообщество не нашлось или это не его адрес. */
export interface VkKeyPage {
  url: string | null;
  problem: "bad_address" | "not_group" | "unknown" | null;
}
export interface VkConnect {
  key: string;
  consent: boolean;
  consent_version: string;
}

/** Доступ к сайту на WordPress (GET /api/connections/wordpress). Пароль приложения обратно не возвращается никогда. */
export type WordPressStatus = "not_connected" | "connected" | "action_required" | "revoked";
export interface WordPressAccess {
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. Нет: старый сервер или не подключено. */
  version?: string | null;
  status: WordPressStatus;
  /** https://хост[/путь], куда уходит пароль. */
  site_url: string | null;
  username: string | null;
  /** Право edit_others_posts без unfiltered_html: автоматическая сверка после сбоя связи. */
  can_reconcile: boolean;
  /** Отметка плагина 1.9.0: можно объединять старые статьи и убирать их в корзину. */
  can_retire: boolean;
  /** WordPress сам подтвердил, что это пароль приложения. */
  app_password_confirmed: boolean;
  /** Код причины при action_required или revoked. */
  reason: string | null;
  checked_at: string | null;
  updated_at: string | null;
  /** Раздел сайта для статей. Нет: старый сервер. */
  section?: WordPressSectionChoice | null;
  /** Разделы сайта на последней проверке, самые наполненные первыми, не больше WP_SECTIONS_MAX. null: еще не читали. */
  sections?: WordPressSection[] | null;
  /** Только в ответе проверки: временный сбой, доступ не проверен, статус прежний. */
  problem?: string | null;
}
export const WP_SECTIONS_MAX = 300;
export interface WordPressSection {
  id: number;
  /** С родителями: «Блог / Ремонт». */
  name: string;
  count: number;
}
export interface WordPressSectionChoice {
  /** auto: искали сами (id null: не нашли); manual: выбрал человек (id null: рубрика по умолчанию); null: не выбирали. */
  source: "auto" | "manual" | null;
  id: number | null;
  name: string | null;
}
export interface WordPressInput {
  username: string;
  app_password: string;
  /** Подкаталог, если WordPress стоит не в корне сайта, например /blog. */
  path?: string;
}

/**
 * Доступ к репозиторию сайта (GET /api/repo-access, решение 131). Токен обратно не возвращается никогда, только маска.
 * none: доступа нет (reason: site_changed или client, если его стерли); no_format: доступ сохранен, а формат статьи еще не
 * подтвердила команда Echo AI (публикация ждет); active: можно публиковать; needs_action: доступ перестал работать (reason).
 */
export type RepoAccessStatus = "none" | "no_format" | "active" | "needs_action";
export interface RepoFormatView {
  dir: string | null;
  url: string | null;
}
/** Откуда подтвержденный формат статьи: contract (.echo-ai.json), detect (распознавание), admin (команда). */
export type RepoFormatSource = "contract" | "detect" | "admin";
/** Предложение формата статьи (решение 895, часть 4): high подтверждает владелец, team проверяет команда Echo AI. */
export interface RepoFormatProposal {
  proposed_at: string;
  hash: string;
  source: "contract" | "detect" | null;
  confidence: "high" | "team";
  /** Коды причин, почему нужна проверка команды (или предупреждения). */
  reasons: string[];
  /** Доступ (ключ или приложение) дает запись во весь репозиторий, в том числе в код продукта. */
  product_code: boolean;
  dir: string | null;
  /** «{slug}.md» или «{slug}/index.md». */
  file: string | null;
  /** Шаблон адреса статьи с {slug}. */
  url: string | null;
  body: "html" | "markdown" | null;
  /** Адрес существующей статьи на сайте клиента; только https://. */
  sample_url: string | null;
  /** Не хватает только одной статьи на сайте: по ней проверим адрес. */
  needs_article: boolean;
  /** Предложение устарело: нужно изучить репозиторий заново. */
  stale: boolean;
}
export interface RepoAccess {
  /** Версия подключения: вернуть при отключении, чтобы старое окно не отключило новое. Нет: старый сервер или не подключено. */
  version?: string | null;
  status: RepoAccessStatus;
  reason: string | null;
  repo: string | null;
  /** «…» и последние 4 знака токена. */
  token_mask: string | null;
  /** Срок токена из ответа GitHub; null: GitHub срок не сообщил (бессрочный, нет данных). */
  expires_at: string | null;
  checked_at: string | null;
  format: RepoFormatView | null;
  /** Откуда подтвержденный формат; null: формата нет или источник неизвестен. */
  format_source: RepoFormatSource | null;
  /** Предложение формата; null: нет (у статуса none поля нет). */
  proposal: RepoFormatProposal | null;
  /** Версия текста согласия, которую ждет сервер; кабинет возвращает ее при сохранении. */
  consent_version: string;
  /** Нынешний доступ сохранен с действующим текстом согласия; false: текст обновился, нужно подтвердить заново. */
  consent_current: boolean;
  /** Автослияние запросов со статьями по согласию (Issue #755): действует ли. */
  auto_merge: boolean;
  /** Согласие на автослияние давалось к прежнему тексту: не действует, пока его не подтвердят заново. */
  auto_merge_outdated: boolean;
  /** Согласие разрешает сливать и при защите ветки, которую GitHub не применяет (закрытый репозиторий на бесплатном тарифе). */
  auto_merge_unenforced?: boolean;
  /** Версия текста согласия на автослияние, которую ждет сервер. */
  auto_merge_version: string;
  /** Способ доступа: token (ключ клиента), app (приложение Echo AI на GitHub), null: доступа нет. */
  method: RepoMethod | null;
  /** Сервер умеет подключать через приложение GitHub; false: кнопку приложения не показываем. */
  app_available: boolean;
  /** Версия текста согласия для подключения через приложение, которую ждет сервер. */
  app_consent_version: string;
  /** Публичная страница приложения на GitHub (там «Configure»: сменить репозитории или удалить); null: приложения нет. */
  app_page: string | null;
}
export type RepoMethod = "token" | "app";
/** Репозиторий, который клиент выбирает после установки приложения (GET /api/repo-access/github-app/choices). */
export interface GithubAppChoice {
  installation_id: number;
  repository_id: number;
  repo: string;
  account: string;
  /** Поле Website репозитория называет адрес этого сайта. */
  names_site?: boolean;
}
/** Ответ выбора: more: показаны не все (сначала похожие на адрес сайта); wholeAccount: приложению отдан весь аккаунт («All repositories»). */
export interface GithubAppChoices {
  items: GithubAppChoice[];
  more: boolean;
  wholeAccount: boolean;
  /** Охрана убрала из списка репозитории аккаунта, где лежит программа Echo AI. */
  hidden: boolean;
}
export interface RepoAccessInput {
  repo: string;
  token: string;
  consent: boolean;
  consent_version: string;
}
/** Итог проверки: problem: временный сбой GitHub (network, unexpected), статус тогда не менялся. */
export type RepoAccessCheck = RepoAccess & { problem: string | null };

/**
 * Единый статус подключения автоматической публикации (GET /api/publish-connection, docs/CONNECT-BLOG.md, раздел 3).
 * Сохраненный адрес блога подключением не считается: connected только при рабочем канале (то же правило, что у публикатора).
 */
export type PublishConnectionState = "connected" | "action_required" | "developer_pending" | "team_pending" | "manual" | "error";
export type PublishHandoff = "agent" | "developer" | "later";
export type FormatWait = "study" | "confirm" | "article" | "team";
export interface PublishConnection {
  state: PublishConnectionState;
  kind: "wordpress" | "repo" | "tilda" | "blog" | null;
  reason: string | null;
  /** Код того, что исправить (no_site, place_unknown, no_access, dns_pending, blog_dns, place_conflict, причины доступа и др.). */
  fix: string | null;
  handoff: PublishHandoff | null;
  handoff_at: string | null;
  blog_place: BlogPlace | null;
  blog_url: string | null;
  /** Публикатор Echo AI: on, запускался за последние 30 минут; off, не запускался; hold, запрет после восстановления базы. Нет поля: старый сервер. */
  publisher?: "on" | "off" | "hold";
  /** Только при доступе к репозиторию: auto, PR статей сливаем мы по согласию; manual, сливает владелец сайта. */
  merge?: "auto" | "manual" | null;
  /** Есть сохраненный доступ, который проверяет «Проверить подключение»; нет: кнопки нет. */
  checkable?: boolean;
  /** Учетка Echo AI для Тильды включена на сервере. */
  tilda_ready?: boolean;
  /** Только при reason format_pending: чего ждет формат статьи. article: в репозитории нет ни одной статьи, адрес проверить не на чем. */
  format_wait?: FormatWait | null;
  /** Имя работающего блога на поддомене, даже если новые статьи идут уже на сам сайт. null: такого блога нет. */
  blog_host?: string | null;
}
/** Итог «Проверить подключение»: ran = живая проверка выполнилась; error: код, почему не выполнилась; problem: временный сбой. */
export type PublishConnectionCheck = PublishConnection & {
  check: { ran: boolean; kind: "repo" | "wordpress" | "blog" | null; error: string | null; problem: string | null };
};

/** Почему проект клиента нельзя передать другому сотруднику. null: можно. */
export type HandoffReason = "project_unavailable" | "owner_unavailable" | "domain_move_pending" | "personal_connection" | "last_project" | "team_project";
export type HandoffPerson = { id: string; name: string; login: string };
export interface ProjectHandoff {
  reason: HandoffReason | null;
  owner: HandoffPerson | null;
  /** Сервисы, подключенные личным аккаунтом сотрудника. При reason personal_connection передать нельзя, при null (человек
   *  отключен или снят с роли) их отключит сама передача: этот список повторяется в disconnect. */
  personal: ("yandex" | "google")[];
  staff: (HandoffPerson & { problem: "project_limit" | "project_exists" | "staff_unavailable" | null })[];
}
export type ProjectHandoffRequest = { expected_url: string; from_user_id: string; to_user_id: string; disconnect: ("yandex" | "google")[] };
export type DomainMoveTarget = { id: string; url: string; display_url?: string };
export type DomainMoveAction = { cancel_reason?: "client_request" | "duplicate" | "error" | "other"; expected_url: string; project_id: string; url: string; confirmed: true };
export type DomainMoveRequest = { expected_url: string; url: string; reason: "relocation" | "correction" | "new_site"; confirmed: true };
export interface OrganizationData {
  today: string;
  organizations: { id: string; label: string; version?: string | null; sites: number; covered_today: number; mrr_minor: number | null; price_missing: number }[];
  projects: { id: string; name: string; site_url: string | null; slug: string; organization_id: string | null;
    link_id: string | null; covered: boolean; mrr_minor: number | null; active: boolean }[];
  history: { client_id: string; organization_id: string; started_at: string; ended_at: string | null }[];
}
export interface AuditProposalContent {
  package: string; prerequisites: string; validity: string;
  conclusion: string; terms: string; duration: string; scope: string; price: string; first_month_plan: string;
}
export interface AuditProposalSource {
  site: string; checked_at: string | null; page_sample: number | null;
  findings: { title: string; status: string; summary: string; area: "search" | "ai" }[];
  limits: string[];
}
export interface AuditProposal {
  id: string; version: number; status: "draft" | "approved"; created_at: string; author: string;
  approved_at: string | null; approved_by: string | null; source: AuditProposalSource; content: AuditProposalContent;
}
export interface AuditProposalList { enabled: boolean; lead_at: string; items: AuditProposal[]; hidden_versions?: number[]; source: AuditProposalSource }
export interface LeadAttribution {
  enabled: boolean;
  total: number;
  linked: number;
  credited: number;
  items: {
    client_id: string; name: string; payment_id: string; paid_on: string;
    selected: string | null; version: string | null;
    candidates: { report_id: string; host: string; lead_at: string; link_version: string; same_day: boolean }[];
    history: { report_id: string; reason: string; recorded_at: string }[];
  }[];
}
/** Настройка обслуживания выбранного сайта в админке. */
export interface ServiceActivation {
  site_id: string | null;
  package_id: string | null;
  enabled: boolean;
  /** Режим никто не переключал: он включен по умолчанию. */
  by_default?: boolean;
  /** Сайт переехал из проекта, где статьи согласовал клиент: в новом режим еще не включали. */
  earlier_client?: boolean;
  /** Режим выключен, а клиент вошел в кабинет: включить может только он. */
  client_decides?: boolean;
  /** Режим включен, адрес сменили, а клиент вошел в кабинет: новый адрес подтверждают, не выключая режим. */
  confirm_address?: boolean;
  /** Адрес сайта сменили: режим ждет сверки сотрудником. */
  site_changed?: boolean;
  eligible: boolean;
  reason: string | null;
  sites: { id: string; url: string }[];
}

export interface ServicePackageView {
  package: { id: string; title: string; articles_per_month: number; term_months: number; started_on: string; ends_on: string | null; kind: PackageKind; awaits_first_article?: boolean } | null;
  plans: { id: string; title: string; articles_per_month: number; term_months: number; active: boolean }[];
  /** Статей на сайте еще не было: срок нового тарифа начнет первая из них. */
  starts_with_article?: boolean;
}

export interface ServicePackageBody {
  expected_package_id: string | null;
  plan_id: string;
  started_on: string;
  carry_over: boolean;
  auto_publish?: { site_id: string; site_url: string };
}

export interface ServiceActivationBody {
  site_id: string;
  site_url: string;
  package_id: string;
  enabled: boolean;
}

// ---------- настройка сайта под ключ (Issue #1207) ----------

export type SiteSetupStatus = "off" | "active" | "done" | "expired";
export type SiteSetupChannel = "wordpress" | "repo" | "tilda" | "bitrix" | "static" | "other";
export type SiteSetupStep = "counter" | "webmaster" | "code" | "data";
/** Что нужно от человека. code: причина словом сервера, тексты в src/siteSetup.ts. */
export interface SiteSetupNeed {
  code: string;
  reason: string | null;
  counters: { id: string; name: string; site: string }[];
  url: string | null;
  connected: boolean;
  /** Доступ к Яндексу дал клиент по ссылке: шаг за ним, а не за сотрудником. */
  link: boolean;
  /** Клиент отложил Яндекс по действующей ссылке. */
  skipped?: boolean;
  /** Логин Яндекса, которым дали доступ по ссылке: сотрудник узнает по нему клиента. */
  account?: string;
  /** Строки Вебмастера на главной точно нет (страница прочитана вся). */
  tag?: boolean;
  /** На главной есть строка yandex-verification без кода: ее заменить, а не ставить вторую. */
  empty_tag?: boolean;
  /** Что добавляет на сайт запрос в репозиторий: counter, tag. */
  adds?: string[];
  /** Номер прежнего счетчика, который этот запрос убирает. */
  drops?: string;
  /** Номер нашего запроса в репозиторий. */
  number?: number;
  /** Доступа к репозиторию нет: закрыт ли запрос, мы не видим, верим слову человека. */
  lost?: boolean;
  /** Наш прежний запрос уже не нужен: принимать его нельзя. */
  outdated?: boolean;
}
export interface SiteSetupAction {
  code: string;
  /** Текст, на который человек соглашается; пишет сервер. */
  text: string;
  /** В общее согласие не входит: человек отмечает отдельно. */
  separate: boolean;
}
export interface SiteSetupOp {
  id: string;
  action: string;
  status: "sent" | "unknown" | "done" | "failed" | "rolling_back" | "rolled_back";
  error: string | null;
  resource: string | null;
  url: string | null;
  /** Номер запроса, который убирает наш код из репозитория; его принимает человек. */
  undo_pull: number | null;
  at: string | null;
  undone_at: string | null;
  can_undo: boolean;
}
export interface SiteSetupValues {
  counter_id: string | null;
  counter_code: string | null;
  verification_code: string | null;
  verification_tag: string | null;
  /** Код подтверждения Google, если его вставляет человек (карточка Google ждет того же кода). */
  google_tag: string | null;
}
/** GET /api/site/setup. null: сайт еще не указан. */
/** Добавление сайта в Search Console за клиента (Issue #357). need: причина словом сервера, тексты в src/googleSite.ts. */
export interface GoogleSiteAdd {
  status: "off" | "active" | "done" | "expired";
  need: string | null;
  busy: boolean;
  /** Начать можно кнопкой: доступ есть, сайт не выбран, проверка не идет. */
  can_start: boolean;
  /** Готовый метатег, если его вставляет человек. Поддержке не приходит. */
  tag: string | null;
  site: string | null;
  channel: SiteSetupChannel;
  /** Доступ давал клиент по ссылке: заново его дает тоже он. */
  by_link: boolean;
  /** Какое подключение на экране: его отправляем с подтверждением аккаунта. */
  version: string;
  checked_at: string | null;
}

export interface SiteSetup {
  site: string;
  host: string;
  status: SiteSetupStatus;
  /** Сервер сейчас работает с сайтом: экран опрашивает его. */
  busy: boolean;
  /** Обслуживание клиента остановлено: сами ничего не делаем. */
  held: boolean;
  yandex: boolean;
  channel: SiteSetupChannel;
  consent: { at: string | null; version: string; actions: string[]; source: string } | null;
  offer: { version: string; actions: SiteSetupAction[] };
  steps: Record<SiteSetupStep, boolean>;
  needs: SiteSetupNeed[];
  values: SiteSetupValues;
  /** В блоге стоит прежний счетчик, который поставили мы, а у сайта выбран уже другой. */
  blog_counter?: string;
  checked_at: string | null;
  next_at: string | null;
  deadline_at: string | null;
  journal: SiteSetupOp[];
}

/** lost: доступ по ссылке был и перестал работать; клиент вернет его по ней же, а отключенное в кабинете (disconnected) по новой. */
export type AccessLinkStatus = "pending" | "connected" | "skipped" | "failed" | "waiting" | "missing" | "lost";
export type AccessLinkReason = "denied" | "scopes" | "other_account" | "unavailable" | "too_many" | "saved" | "unproven" | "expired" | "disconnected";
export interface AccessLink {
  /** Номер действующей ссылки (не секрет): выпуск и отзыв называют ту, что была на экране. */
  id?: string | null;
  active: boolean;
  /** Почему ссылка больше не действует; null: действует, ссылок не было или сменился домен. */
  ended?: "revoked" | "expired" | null;
  domain: string;
  yandex: AccessLinkStatus;
  google: AccessLinkStatus;
  /** Telegram-канал по той же ссылке. null: общий бот не настроен, строки нет; старый ответ без поля так же. */
  telegram?: "pending" | "waiting" | "connected" | "missing" | "lost" | null;
  /** Название или имя подключенного канала: по нему сотрудник заметит чужой. */
  telegram_channel?: string | null;
  /** Соцсети для анонсов со слов клиента на странице по ссылке. chosen: null, если еще не ответил, пусто, если соцсетей нет. */
  social?: { chosen: ("tg" | "vk" | "dzen")[] | null; vk: "none" | "connected" | "lost"; vk_group: string | null; dzen: string | null };
  /** Сайт на WordPress, доступ к нему дает плагин по той же ссылке. null: сайт на другом движке, строки нет. */
  wordpress?: "pending" | "connected" | "missing" | "lost" | null;
  /** Сайт из репозитория GitHub, приложение ставит клиент по той же ссылке. null или нет поля: шаг сайту не нужен, строки нет.
   *  main: без него статьям некуда выходить; иначе только спрашиваем. next: чей шаг после подключения, study: кабинет еще не
   *  изучил репозиторий, confirm: предложение подтверждает сотрудник, article: на сайте
   *  нет ни одной статьи, team: команда Echo AI. */
  github?: {
    status: "pending" | "waiting" | "choosing" | "requested" | "connected" | "skipped" | "failed" | "missing" | "lost" | "off";
    reason: string | null; main: boolean; repo: string | null; next: FormatWait | null;
  } | null;
  /** Блог на поддомене. offer: кнопка заведет его вместе со ссылкой; дальше состояние записи домена: pending (ждем клиента),
   *  fix (домен подтвержден, но запись пропала или с ошибкой, исправляет клиент), wait (запись есть, проверяем или доделываем мы), done. null: предлагать и ждать нечего. */
  blog?: { status: "offer" | "pending" | "fix" | "wait" | "done"; host: string; name: string } | null;
  /** Почему шаг не удался или на что посмотреть; null = причины нет или она неизвестна. */
  reasons: Record<"yandex" | "google", AccessLinkReason | null>;
  /** Каких прав не хватает работающему доступу Google; пусто или нет поля: выданы все. */
  google_gap?: ("gsc" | "ga4")[];
  /** Клиент увидел просьбу дать недостающее право и пропустил ее. */
  google_gap_skipped?: boolean;
  /** Клиент дал доступ, а сайта в его аккаунте Google нет: завести его должен сотрудник. */
  google_missing?: boolean;
  /** Google подключен, а ресурс не выбран или выбран не тот. gsc: не выбран, выбран раздел, выбран чужой адрес. ga4: коды
   *  G-..., которые работают на сайте, если их ресурс не выбран. */
  google_notes?: { gsc: "none" | "part" | "other" | null; ga4: string[] };
  /** false: подключение Google на сервере выключено, на странице клиента его нет. */
  google_available?: boolean;
  expires_at: string | null;
  /** Возвращается только при выпуске. */
  url?: string;
}

/** «Состояние движка» (Issue #1100). Везде счетчики: ни имен, ни адресов, ни id клиентов. */
export interface EngineState {
  generated_at: string;
  clients: { total: number; deleted: number; failed: number };
  connections: Record<"yandex" | "google", { active: number; needs_action: number; revoked: number; none: number }>;
  /** Состояние подключения сайта (publish_connection) и no_site. */
  site: Record<string, number>;
  channels: Record<string, number>;
  channels_broken: number;
  sources: Record<"goals" | "indexing" | "google_search" | "google_traffic" | "speed", Record<string, number>>;
  publications: { statuses: Record<string, number>; publisher: "on" | "off" | "hold"; restore_check: number; alerts_overdue: number };
  attention: Record<"unknown" | "unknown_needs_human" | "failed" | "awaiting_needs_human" | "revision_requested" | "rejected", number>;
  jobs: { total: number; known: number; last_run_at: string | null; failing: (EngineJob & { overdue: boolean })[]; silent: EngineJob[] };
}

export type ImportSource = "release" | "ext";

/** Запрет отправки после простоя или восстановления базы (docs/BACKUP.md, app/echo_api/publisher_guard_routes.py). */
export interface PublisherGuard {
  held: boolean;
  /** null при действующем запрете: в базе нет записи публикатора, снимать пока нечего. */
  hold_since: string | null;
  hold_reason: string;
  /** С этого времени пост мог выйти без следа в базе. */
  window_from: string | null;
  /** Последний полный импорт статей по источнику; null: импорта в базе нет. missing: каталогов клиентов, которых нет в базе. */
  imports: Record<ImportSource, { started_at: string; missing: number } | null>;
  /** Без этих импортов сервер запрет не снимет. */
  missing_imports: ImportSource[];
  /** Публикаций ждут сверки с площадкой. */
  restore_check: number;
  unknown_needs_human: number;
}

export interface EngineJob { title: string; errors: number; last_ok_at: string | null }

export interface Api {
  /** Клиент API для экрана одного кабинета: когда вкладка покажет другой, новых запросов он не шлет (Issue #1269). */
  forScreen?(view: { client: string; support: boolean }): Api;
  getAccessLink(): Promise<AccessLink>;
  /** forget: прежний доступ к Яндексу потерян насовсем, снять выбранные счетчик и сайт Вебмастера.
   * link: действующая ссылка с экрана, null: ее не было. Действует уже другая: 409 `link_changed`.
   * setup: согласие на показанный у кнопки список действий, настройка начнется сама после подтверждения клиента.
   * blog: имя блога, показанное у кнопки (`AccessLink.blog`, offer): завести его вместе со ссылкой. */
  issueAccessLink(domain: string, link: string | null | undefined, forget?: boolean, setup?: { version: string; actions: string[] }, blog?: string): Promise<AccessLink>;
  /** Предложенный блог к уже выданной ссылке; 409 blog_offer_changed: предложение изменилось, ничего не записано. */
  addAccessBlog(domain: string, host: string): Promise<AccessLink>;
  revokeAccessLink(domain: string, link: string | null | undefined): Promise<AccessLink>;
  listOrganizations(): Promise<OrganizationData>;
  renameOrganization(id: string, input: { label: string; expected_version: string | null }): Promise<OrganizationData>;
  createOrganization(label: string): Promise<OrganizationData>;
  setOrganization(clientId: string, input: { organization_id: string | null; expected_link_id: string | null; confirmed: boolean }): Promise<OrganizationData>;
  getProfitability(month: string, byArticles: boolean): Promise<ProfitabilityReport>;
  /** Только просмотр для совладельца: раздел «finance_view» или «finance». Месяц ГГГГ-ММ. */
  getFinanceViewProfit(month: string): Promise<FinanceViewProfit>;
  /** 409 account_not_chosen: в настройках банка выбран не один счет. */
  getFinanceViewAccount(month: string): Promise<FinanceViewAccount>;
  /** Приходы без клиента: раздел «receipts» или «finance». 409 account_not_chosen, как у движения по счету. */
  getReceipts(): Promise<ReceiptQueue>;
  /** Клиент и оплаченный период одной записью. 409 period_overlap и same_money_entered (в data.overlaps даты), similar_project_payment, receipt_not_open, payment_changed, terms_changed. */
  assignReceipt(id: string, input: ReceiptAssign): Promise<ReceiptAssigned>;
  getReceiptsWaiting(): Promise<ReceiptsWaiting>;
  /** Только суперадмин: первые limit привязок, последние сверху. */
  getLinkedReceipts(limit: number): Promise<{ items: ReceiptLinked[]; more: boolean }>;
  /** Только суперадмин: отметка об оплате снимается, поступление возвращается в очередь. Привязка уже другая: 409 receipt_not_linked. */
  undoReceipt(id: string, paymentId: string): Promise<{ id: string }>;
  recordSiteCost(body: CostInput): Promise<{ id: string }>;
  voidSiteCost(id: string): Promise<{ id: string }>;
  getSales(q?: SalesQuery): Promise<SalesIndex>;
  getSale(id: string): Promise<SaleDetail>;
  recordSale(id: string, input: SaleInput): Promise<SaleDetail>;
  /** Заявка от человека, который обратился сам. 409 lead_exists: такая уже есть. */
  addLead(input: NewLead): Promise<AuditLead>;
  /** Повторить проверку сайта у внесенной вручную заявки без отчета. */
  recheckLead(id: string, expectedLeadAt: string): Promise<AuditLead>;
  /** Заметка: без noteId новая, с ним правка своей; text null удаляет свою. */
  saveSaleNote(id: string, expectedLeadAt: string, text: string | null, noteId?: string): Promise<SaleDetail>;
  listAuditProposals(leadId: string): Promise<AuditProposalList>;
  createAuditProposal(leadId: string, content: AuditProposalContent, expectedLeadAt: string): Promise<AuditProposal>;
  approveAuditProposal(leadId: string, proposalId: string): Promise<AuditProposal>;
  listLeadAttribution(): Promise<LeadAttribution>;
  assignLeadCredit(input: { expected_link: string; payment_id: string; report_id: string; expected_version: string | null; reason: "confirmed" | "correction" | "same_day" | "withdrawn" }): Promise<{ id: string }>;
  /** GET /api/publish-connection: единый статус подключения публикации (читают все участники клиента). */
  getPublishConnection(): Promise<PublishConnection>;
  /** POST /api/publish-connection/check (только владелец): живая проверка сохраненного доступа и свежий статус. */
  checkPublishConnection(): Promise<PublishConnectionCheck>;
  /** PUT /api/publish-connection/handoff (только владелец): кому передано подключение; null сбрасывает отметку. */
  setPublishHandoff(mode: PublishHandoff | null): Promise<PublishConnection>;
  /** GET /api/repo-access: доступ к репозиторию сайта (читают все участники клиента). */
  getRepoAccess(): Promise<RepoAccess>;
  /** PUT /api/repo-access (только владелец): проверить доступ чтением и сохранить токен зашифрованным; нужно согласие. */
  saveRepoAccess(input: RepoAccessInput): Promise<RepoAccess>;
  /** POST /api/repo-access/check (только владелец): повторная проверка чтением. */
  checkRepoAccess(): Promise<RepoAccessCheck>;
  /** Изучить репозиторий и составить предложение формата (POST /api/repo-access/format/detect), владелец. */
  detectRepoFormat(): Promise<RepoAccess>;
  /** Подтвердить предложение высокой уверенности по его хэшу (POST /api/repo-access/format/confirm), владелец. */
  confirmRepoFormat(hash: string): Promise<RepoAccess>;
  /** DELETE /api/repo-access (только владелец): стереть токен у нас и отозвать его в GitHub. remote_revoked: GitHub принял отзыв. */
  disconnectRepoAccess(expected?: string | null): Promise<{ remote_revoked: boolean; method?: RepoMethod; app_page?: string | null }>;
  /** POST /api/repo-access/github-app/start (только владелец): адрес GitHub. install: установка приложения; authorize: приложение уже установлено. */
  startGithubApp(mode: "install" | "authorize", consentVersion: string): Promise<{ url: string }>;
  /** GET /api/repo-access/github-app/choices: репозитории на выбор (список живет 10 минут, потом 404 no_choice). */
  getGithubAppChoices(): Promise<GithubAppChoices>;
  /** POST /api/repo-access/github-app/choose (только владелец): привязать выбранный репозиторий. */
  chooseGithubAppRepo(installationId: number, repositoryId: number): Promise<RepoAccess>;
  /** Подтвердить новый текст согласия без нового ключа (POST /api/repo-access/consent). */
  reconfirmRepoConsent(consentVersion: string): Promise<RepoAccess>;
  /** Включить (с версией текста) или выключить автослияние (PUT /api/repo-access/auto-merge). */
  setRepoAutoMerge(enabled: boolean, consentVersion?: string): Promise<RepoAccess>;
  /** Адрес архива плагина Echo AI Connect: открыт без входа, данных клиентов в нем нет. */
  sitePluginUrl(): string;
  /** GET /api/site/setup: ход настройки сайта под ключ (читают все участники клиента). */
  getSiteSetup(): Promise<SiteSetup | null>;
  /** POST /api/site/setup (только владелец): согласие на показанные действия и запуск. */
  startSiteSetup(version: string, actions: string[]): Promise<SiteSetup | null>;
  /** POST /api/site/setup/check (только владелец): проверить сейчас. closed: номер нашего запроса, который человек закрыл сам. */
  checkSiteSetup(closed?: number): Promise<SiteSetup | null>;
  /** DELETE /api/site/setup (только владелец): остановить и отозвать согласие; сделанное остается. */
  stopSiteSetup(): Promise<SiteSetup | null>;
  /** POST /api/site/setup/ops/{id}/undo (только владелец): убрать наш код с сайта. */
  undoSiteSetup(id: string): Promise<SiteSetup | null>;
  /** GET /api/site/edit: разрешение, записи, которые можно править, правки и журнал (читают все участники клиента). */
  getSiteEdit(): Promise<SiteEditState>;
  /** PUT /api/site/edit/permission (только владелец): включить или выключить безопасную правку. site: адрес, который видел человек; сменился: 409 site_changed. */
  setSiteEditEnabled(enabled: boolean, site?: string | null): Promise<SiteEditState>;
  /** POST /api/site/edit/proposals (только владелец): предпросмотр «было / станет», на сайте ничего не меняется. */
  proposeSiteEdit(input: SiteEditProposal): Promise<SiteEditItem>;
  /** PUT /api/site/edit/old-posts: только владелец. Включение с версией прочитанного текста и сайтом с экрана; 409 consent_outdated, site_changed, no_access. */
  setOldPosts(enabled: boolean, seen?: { version: string; site: string | null }): Promise<SiteEditState>;
  clientOldPosts(clientId: string): OldPostsApi;
  /** POST /api/site/edit/{id}/approve (только владелец): согласие на запись на сайт. */
  approveSiteEdit(id: string, beforeSha: string): Promise<SiteEditItem>;
  /** POST /api/site/edit/{id}/reject (только владелец). */
  rejectSiteEdit(id: string): Promise<SiteEditItem>;
  /** POST /api/site/edit/{id}/rollback (только владелец): вернуть прежнее значение. */
  rollbackSiteEdit(id: string): Promise<SiteEditItem>;
  /** POST /api/site/edit/{id}/check (только владелец): сверить правку с неизвестным исходом. */
  checkSiteEdit(id: string): Promise<SiteEditItem>;
  /** GET /api/site/edit/{id}/text: прежний и новый текст старой записи, если правка шла на сайт. */
  getSiteEditText(id: string): Promise<OldTextPair>;
  getTelegramAccess(): Promise<TelegramAccess>;
  /** POST /api/connections/telegram/code (только владелец): одноразовый код для поста в канале, второй раз его не показать. */
  issueTelegramCode(): Promise<TelegramAccess & { code: string }>;
  /** POST /api/connections/telegram/confirm (только владелец): подключить именно тот канал, который видел владелец. */
  confirmTelegram(input: TelegramConfirm): Promise<TelegramAccess>;
  checkTelegramAccess(): Promise<TelegramAccess>;
  /** expected: autopost_version с экрана; канал, сайт или разрешение уже другие: 409 autopost_changed. */
  setTelegramAutopost(enabled: boolean, expected: string | null): Promise<TelegramAccess>;
  disconnectTelegram(expected?: string | null): Promise<{ disconnected: boolean }>;
  getVkAccess(): Promise<VkAccess>;
  getThreadsAccess(): Promise<ThreadsAccess>;
  /** POST /api/connections/threads/start (только владелец): адрес входа в Threads. */
  startThreads(consentVersion: string): Promise<{ url: string }>;
  checkThreadsAccess(): Promise<ThreadsAccess>;
  setThreadsAutopost(enabled: boolean): Promise<ThreadsAccess>;
  disconnectThreads(expected?: string | null): Promise<{ disconnected: boolean }>;
  /** site: сайт на экране. Его сменили, а вкладка старая: сервер откажет (site_changed). */
  saveDzenTag(tag: string, site: string | null): Promise<DzenAccess>;
  checkDzenTag(): Promise<DzenAccess>;
  saveDzenSteps(steps: DzenSteps): Promise<DzenAccess>;
  getDzenAccess(): Promise<DzenAccess>;
  saveDzenAccess(url: string): Promise<DzenAccess>;
  removeDzenAccess(): Promise<DzenAccess>;
  getDzenFeed(): Promise<DzenFeed>;
  getDzenAvatar(): Promise<DzenAvatar>;
  /** PUT /api/connections/vk (только владелец): сервер проверяет ключ сообщества и включает анонсы. */
  connectVk(input: VkConnect): Promise<VkAccess>;
  /** POST /api/connections/vk/page (только владелец): номер сообщества по адресу. Ничего не меняет. */
  findVkPage(address: string): Promise<VkKeyPage>;
  checkVkAccess(): Promise<VkAccess>;
  setVkAutopost(enabled: boolean): Promise<VkAccess>;
  disconnectVk(expected?: string | null): Promise<{ disconnected: boolean }>;
  /** GET /api/connections/wordpress: статус доступа к WordPress (читают все участники клиента). */
  getWordPressAccess(): Promise<WordPressAccess>;
  /** PUT /api/connections/wordpress (только владелец): проверить права и сохранить пароль приложения в зашифрованном виде. */
  saveWordPressAccess(input: WordPressInput): Promise<WordPressAccess>;
  /**
   * POST /api/connections/wordpress/authorize (только владелец): сервер находит на сайте страницу «Разрешить» WordPress
   * и отдает ее адрес; кабинет переводит туда браузер. Ошибка no_authorize: на сайте этот способ выключен, остается ручной ввод.
   */
  authorizeWordPress(input?: { path?: string }): Promise<{ authorize_url: string }>;
  /** POST /api/connections/wordpress/check (только владелец): повторная проверка доступа. */
  checkWordPressAccess(): Promise<WordPressAccess>;
  /** PUT /api/connections/wordpress/section (только владелец): раздел для следующих статей, null: рубрика по умолчанию. */
  setWordPressSection(sectionId: number | null, expected?: string | null): Promise<WordPressAccess>;
  /** DELETE /api/connections/wordpress (только владелец). remote_revoked: пароль удален и на сайте. */
  disconnectWordPress(expected?: string | null): Promise<{ remote_revoked: boolean }>;
  /** POST /auth/yandex/start с согласием: возвращает адрес Яндекса, на который кабинет переводит браузер. */
  /** offer: отметка о принятии оферты; без нее новый клиент получит `offer_required`. */
  startLogin(offer: boolean): Promise<string>;
  /** GET /auth/methods. Ошибка сети: только Яндекс (форма почты не показывается). */
  authMethods(): Promise<AuthMethods>;
  /** POST /auth/email/start с согласием: сервер отправляет код на почту и ставит cookie потока. Ответ одинаковый для нового и существующего адреса. */
  startEmailLogin(email: string): Promise<EmailCodeSent>;
  /** POST /auth/email/verify: код из письма, тот же браузер. После успеха сервер ставит cookie сессии. */
  verifyEmailLogin(code: string, offer: boolean): Promise<EmailLoginResult>;
  /** POST /auth/email/password с согласием: вход по почте и паролю. Ошибки: bad_credentials (одинаково для любого адреса),
   * rate_limited (retry_after), disabled, use_yandex, busy, password_login_disabled. */
  loginPassword(email: string, password: string): Promise<void>;
  /** PUT /api/account/start-page: что открывать сотруднику при входе; null: по открытым разделам. */
  setStartPage(page: string | null): Promise<void>;
  /** GET /api/account/login-methods. */
  loginMethods(): Promise<LoginMethods>;
  /** POST /api/account/password: задать или сменить пароль. Ошибки: password_short, password_long, password_weak,
   * reauth_required (нужен свежий вход или текущий пароль), bad_password, email_required, use_yandex, rate_limited. */
  setPassword(password: string, currentPassword?: string): Promise<{ sessions_ended: number }>;
  /** POST /api/account/password/remove. */
  removePassword(currentPassword?: string): Promise<{ sessions_ended: number }>;
  /** POST /api/account/yandex/unlink и /api/account/email/unlink: только в свежей сессии и если остается другой способ. */
  unlinkYandex(): Promise<{ sessions_ended: number }>;
  unlinkEmail(): Promise<{ sessions_ended: number }>;
  /** GET /api/account/sessions: текущий первым. */
  listSessions(): Promise<AccountSession[]>;
  /** POST /api/account/sessions/{id}/end: завершить другой сеанс. */
  endSession(id: string): Promise<void>;
  /** POST /api/account/email/start: код на новую почту вошедшего пользователя. */
  startAccountEmail(email: string): Promise<EmailCodeSent>;
  /** POST /api/account/email/verify: merged=true, если аккаунты объединены. */
  verifyAccountEmail(code: string): Promise<{ merged: boolean }>;
  /** POST /api/account/yandex/link: адрес Яндекса, на который переводим браузер для привязки Яндекс ID. */
  linkYandex(): Promise<string>;
  /** project: проект для этого запроса вместо проекта вкладки (переключение: сначала данные нового проекта, потом смена вкладки). */
  /** firstScreen: кабинета на экране еще нет, ждем ответ не дольше ME_WAIT_MS. Открытый кабинет медленный ответ не закрывает. */
  me(project?: string, firstScreen?: boolean): Promise<Me | null>;
  /** GET /api/projects: проекты человека (переключатель в шапке). */
  listProjects(): Promise<ProjectList>;
  /** Сводка по сайтам, где человек состоит. Общего сайта команды без членства в ней нет. */
  sitesOverview(): Promise<SiteSummary[]>;
  /** GET /api/projects/{id}/overview: та же строка одного своего сайта. null: ответ не разобран. */
  siteSummary(id: string): Promise<SiteSummary | null>;
  /** Подключения любого своего сайта с названиями, вкладка на него не переключается. */
  siteConnections(id: string): Promise<SiteConnection[]>;
  /** Недельный отчет любого своего сайта, вкладка на него не переключается. */
  siteReport(id: string): Promise<SiteReport>;
  /** week: понедельник недели на экране. Собралась новая: 409 report_changed. */
  siteReportPdf(id: string, week: string): Promise<Blob>;
  /** Отправить отчет в чат этого сайта. now: false, если отправка ждет утра по Москве. */
  sendSiteReport(id: string, chatId: string, week: string): Promise<{ now: boolean }>;
  /** Пример с вымышленными числами: по сообщению на каждый включенный отчет. */
  sendReportSample(id: string, chatId: string): Promise<{ now: boolean }>;
  /** Какие отчеты приходят в этот чат сами. */
  chooseReports(id: string, chatId: string, choice: { weekly: boolean; monthly: boolean }): Promise<void>;
  /** Тема группы по ссылке из Telegram, пустая строка: общий чат. Бот проверяет тему сообщением в нее. */
  chooseReportTopic(id: string, chatId: string, link: string): Promise<{ thread_id: number | null }>;
  /** Одноразовая ссылка: добавить бота в группу Telegram, где ведут этот сайт, и включить там отчеты. */
  connectReportGroup(id: string): Promise<ReportGroupLink>;
  reportGroupState(id: string, linkId: string): Promise<ReportGroupState>;
  /** Отвязать чат этого сайта: бот в него больше не пишет. */
  disconnectReportChat(id: string, chatId: string): Promise<void>;
  teamSetting(): Promise<{ project_id: string | null }>;
  setTeamProject(id: string | null): Promise<{ project_id: string | null }>;
  /** POST /api/projects: новый проект, человек становится его владельцем. Ошибки: project_limit, project_exists, bad_name, bad_url. */
  createProject(input: ProjectInput): Promise<Project>;
  /** PUT /api/projects/current: проект по умолчанию для этого браузера. Чужой и несуществующий: 404 project_not_found. */
  selectProject(id: string): Promise<Project>;
  /** PATCH /api/projects/{id}: новое название (только владелец проекта). */
  renameProject(id: string, name: string): Promise<Project>;
  logout(): Promise<void>;
  /** POST /auth/logout-all: закрыть все сессии человека, включая эту. */
  logoutAll(): Promise<void>;
  /** GET /auth/accounts: аккаунты, в которые входили в этом браузере и чьи сеансы живы (адреса с маской). Работает и без входа. */
  browserAccounts(): Promise<BrowserAccount[]>;
  /** POST /auth/switch: сделать текущим другой аккаунт этого браузера без повторного входа. Нет такого: 404 account_not_found. */
  switchAccount(key: string): Promise<void>;
  /** POST /auth/logout-browser: выйти из всех аккаунтов этого браузера (сеансы на других устройствах остаются). */
  logoutBrowser(): Promise<void>;
  /** GET /api/me/deletion-request: состояние заявки на удаление данных (владелец и участник видят, поддержка нет). */
  getDeletionRequest(): Promise<DeletionState>;
  /** «Написать нам»: номер обращения. code: последний отказ кабинета на этом шаге. */
  sendHelp(input: { step: string; code: string | null; note: string }): Promise<{ number: number }>;
  /** POST /api/me/deletion-request: подать заявку (только владелец, слово «удалить», вход не старше 10 минут; у админа с TOTP свежий код). Данные не удаляются. */
  requestDeletion(confirm: string): Promise<DeletionState>;
  /** DELETE /api/me/deletion-request: отозвать заявку до рассмотрения. */
  withdrawDeletion(): Promise<DeletionState>;
  /** GET /api/admin/deletion-requests (раздел clients). */
  listDeletionRequests(status?: DeletionStatus): Promise<AdminDeletionList>;
  /** GET /api/admin/publications/attention (раздел clients): публикации, исход которых неясен или не вышел, и статьи на правках и отказах клиента. */
  listAttention(): Promise<AdminAttention>;
  /**
   * POST /api/admin/publications/{clientId}/{publicationId}/decision (раздел clients): человек решает исход.
   * published (адрес https на сайте клиента или площадке канала), not_published (только confirmed=true), failed.
   * Ошибки: reauth_required, section_closed, not_found, not_waiting (уже решено), bad_outcome, confirm_required, invalid_url, foreign_host, not_material.
   */
  decidePublication(clientId: string, publicationId: string, outcome: AttentionOutcome, url?: string, confirmed?: boolean): Promise<{ status: string }>;
  /**
   * POST /api/admin/publications/files/{fileId}/decision (раздел clients): решение по файлу блога.
   * approve только с confirmed=true (текст прочитан в репозитории). Ошибки: reauth_required, section_closed, not_found,
   * not_waiting (уже решено), bad_outcome, confirm_required.
   */
  decideBlogFile(fileId: string, outcome: BlogFileOutcome, confirmed?: boolean): Promise<{ status: string }>;
  /** POST /api/admin/publications/{clientId}/{publicationId}/retry: повторить попытку. confirmed=true, если прошлая попытка могла выйти (confirm_required). Ошибки как у decision. */
  retryPublication(clientId: string, publicationId: string, confirmed?: boolean): Promise<{ status: string }>;
  /**
   * POST /api/admin/publications/{clientId}/{publicationId}/prices-checked: цены на странице вышедшей статьи верны. prices: отпечаток из списка.
   * Ошибки: not_waiting и prices_changed 409, not_found 404, reauth_required 403.
   */
  confirmPrices(clientId: string, publicationId: string, prices: string): Promise<void>;
  /** GET /api/admin/publications/{clientId}/manual (раздел clients): последние отметки «вышло», поставленные человеком. */
  listManualMarks(clientId: string): Promise<ManualMark[]>;
  /**
   * POST /api/admin/publications/{clientId}/{publicationId}/undo-published: отменить ошибочную отметку, причина обязательна (до 500 знаков).
   * Ответ: status unknown, если строка вернулась в «Ждет решения», и каналы, куда уже ушли посты со ссылкой на этот адрес. Ошибки: reason_required 400, not_marked 409, not_found 404, reauth_required 403.
   */
  undoManualMark(clientId: string, publicationId: string, reason: string): Promise<{ status: string; sent_channels: AttentionChannel[] }>;
  /** POST /api/admin/publications/{clientId}/revisions.md: правки клиента для автора, Markdown (только суперадмин: super_admin_only, reauth_required; 409 service_hold). */
  downloadRevisions(clientId: string): Promise<Blob>;
  /** POST /api/admin/deletion-requests/{id}/approve|decline (только суперадмин; отказ с причиной). Ничего не удаляет. */
  decideDeletion(id: string, decision: "approve" | "decline", note: string): Promise<AdminDeletion>;
  /** POST /api/admin/deletion-requests/{id}/reopen (только суперадмин): вернуть одобренную заявку в рассмотрение, пока исполнения не было. Доступы, отозванные при одобрении, не возвращаются. */
  reopenDeletion(id: string): Promise<AdminDeletion>;
  /** POST /api/support/start (админ с разделом «Клиенты»): открыть кабинет клиента на просмотр, 30 минут; причина обязательна. */
  startSupport(clientId: string, reason: string): Promise<void>;
  /** POST /api/support/end: выйти из режима поддержки. */
  endSupport(): Promise<void>;
  /** GET /api/publishing: куда уходят статьи, пауза, пределы в сутки. */
  getPublishing(): Promise<PublishingState>;
  /** POST /api/publishing/pause (только владелец, причина обязательна). */
  pausePublishing(reason: string): Promise<PublishingState>;
  /** POST /api/publishing/resume (только владелец; паузу админа клиент не снимает). */
  resumePublishing(): Promise<PublishingState>;
  /** POST /api/site/off (только владелец): отключить сайт, вся работа по нему на паузе (решение 917). */
  turnSiteOff(): Promise<SiteOff>;
  /** POST /api/site/on (только владелец): включить отключенный сайт. */
  turnSiteOn(): Promise<SiteOff>;
  /** POST /api/connections/yandex/start (только владелец): адрес Яндекса для подключения Метрики и Вебмастера. */
  startConnect(opts?: { webmasterAccess: "statistics" }): Promise<string>;
  discover(): Promise<DiscoverResponse>;
  /**
   * POST /api/connections/google/start (только владелец): адрес согласия Google. 503 not_configured, если приложение Google на сервере не настроено.
   * Сервер всегда просит все предложенные права на чтение: Search Console и GA4 (решение владельца 19.12.2026); ga4 остался для совместимости.
   * add: у кнопки сказано, что сайт добавим сами; только тогда сервер просит права на это.
   */
  startGoogleConnect(opts?: { ga4?: boolean; add?: boolean }): Promise<string>;
  /** GET /api/site/google/add: ход добавления сайта в Search Console (читают все участники клиента). */
  getGoogleSiteAdd(): Promise<GoogleSiteAdd>;
  /** POST /api/site/google/add (только владелец): начать или проверить сейчас. 429 rate_limited, 409 not_available, service_hold. */
  checkGoogleSiteAdd(): Promise<GoogleSiteAdd>;
  /** POST /api/site/google/add/account (только владелец): доступ дал сам клиент. 409 connection_changed. */
  confirmGoogleAccount(version: string): Promise<GoogleSiteAdd>;
  /** POST /api/connections/google/discover (только владелец): сайты Search Console и ресурсы GA4 на доступе клиента. */
  discoverGoogle(): Promise<GoogleDiscoverResponse>;
  /** PUT /api/site/google (только владелец): выбрать или снять сайт Search Console и ресурс GA4. */
  saveGoogleSite(input: GoogleSiteInput): Promise<Site>;
  /** DELETE /api/connections/google (только владелец): стереть токены у нас и отозвать доступ у Google, если он не нужен другому сайту. */
  revokeGoogle(expected?: string | null): Promise<GoogleRevokeResult>;
  saveSite(input: SiteInput): Promise<Site>;
  /** PUT /api/site/blog-place (только владелец): где выходят статьи. url обязателен у path. 422 bad_blog_url, blog_url_other_site, blog_url_needed; 409 no_site. */
  saveBlogPlace(place: BlogPlace | null, url?: string | null): Promise<Site>;
  /** POST /api/site/lead-goals/list (только владелец): цели выбранного счетчика Метрики с отметкой «заявка». */
  listLeadGoals(): Promise<LeadGoalsList>;
  /** PUT /api/site/lead-goals (только владелец): цели-заявки счетчика counterId; пустой список снимает выбор. */
  chooseLeadGoals(counterId: string, ids: string[]): Promise<Site>;
  /** POST /api/site/probe (только владелец): проверить сайт без его участия. Не чаще раза в 30 секунд (429 rate_limited). */
  probeSite(url: string): Promise<SiteProbe>;
  /** GET /api/site/probe: последняя проба или null, если сайт еще не проверяли. */
  getProbe(): Promise<SiteProbe | null>;
  /** GET /api/site/health: здоровье сайта по независимым источникам. Только чтение. */
  getSiteHealth(): Promise<SiteHealth>;
  /** GET /api/site/health/periods: числа источника за 28 или 90 дней или «с начала» и сравнение. 422 not_daily_source, bad_period. */
  /** range только у period custom; scope по умолчанию all (решение 879). */
  getMetricPeriods(source: MetricDaySource, period: AnalyticsPeriod, opts?: { range?: DateRange; scope?: MetricScope }): Promise<MetricPeriods>;
  /** Оперативные числа: сегодня, вчера, 7 дней (решение 937). */
  getFreshNumbers(): Promise<FreshNumbers>;
  /** Отметки графика «Аналитики» за период (решение 879). */
  getChartMarkers(period: AnalyticsPeriod, range?: DateRange): Promise<ChartMarkers>;
  /** GET /api/site/health/insights: «Что изменилось и что делать» за период. 422 bad_period. */
  getInsights(period: AnalyticsPeriod, range?: DateRange): Promise<Insights>;
  /** Сводка результатов Echo AI для Главной (решение 880). */
  getHomeResults(period: MetricPeriod): Promise<HomeResults>;
  /** GET /api/site/health/history: ряд источника по дням за weeks недель (4-156). 422 unknown_source, bad_weeks. */
  getMetricHistory(source: string, weeks?: number): Promise<MetricSeries>;
  /** GET /api/site/traffic-sources: визиты и заявки по источнику визита за 28 или 90 дней. */
  /** range вместо days у своего диапазона; source оставляет только поиск этой системы (решение 879). */
  getTrafficSources(days: 28 | 90, opts?: { range?: DateRange; source?: "all" | "yandex" | "google" }): Promise<TrafficSources>;
  /** GET /api/site/articles-contribution: вклад статей Echo AI за период (решение 864). Режиму поддержки 403. */
  getArticlesContribution(period: AnalyticsPeriod, range?: DateRange): Promise<ArticlesContribution>;
  getArticlesAi(): Promise<ArticlesAi>;
  getArticleVisits(period: "28" | "90"): Promise<ArticleVisits>;
  getSitePages(period: AnalyticsPeriod, range?: DateRange): Promise<SitePages>;
  /** GET /api/site/page-watch: страницы карты сайта в индексе и очередь работы (решение 1344). */
  getPageWatch(): Promise<PageWatch>;
  /** PUT /api/site/page-watch/settings: только владелец проекта. 409 not_connected, action_required, no_permission, no_site. */
  savePageWatch(input: { enabled?: boolean; hold_new: boolean }): Promise<PageWatch>;
  /** POST /api/site/page-watch/tasks: решение по странице; status null возвращает ее в очередь. 409 not_in_queue. */
  decidePage(input: { url: string; kind: PageTaskKind; status: PageTaskStatus | null }): Promise<PageWatch>;
  /** PUT /api/site/page-watch/trial: начать или остановить проверку ссылок, только владелец. 409 watch_off, edit_off, few_pages, trial_running, no_trial. */
  setPageTrial(on: boolean): Promise<PageWatch>;
  /** GET /api/site/page-edit: разрешение и правки вышедших страниц (Issue #1359). */
  getPageEdit(): Promise<PageEditState>;
  /** GET /api/site/page-improve: что улучшено без человека и что показали числа. В режиме поддержки 403. */
  getPageImprove(): Promise<PageImprove>;
  /** PUT /api/site/page-edit/permission: только владелец. Включение с версией прочитанного текста, репозиторием и сайтом с экрана; 409 consent_outdated, place_changed. */
  setPageEditPermission(enabled: boolean, seen?: SeenPermission): Promise<PageEditState>;
  /** POST /api/site/page-edit/read: файл и живая страница сейчас, ничего не меняет. 429 rate_limited. */
  readPageForEdit(url: string): Promise<PageEditPage>;
  /** POST /api/site/page-edit/proposals: предпросмотр. null: это поле не меняем. */
  proposePageEdit(input: { url: string; title: string | null; description: string | null; file_sha: string }): Promise<PageEditState>;
  /** POST /api/site/page-edit/links: где поставить ссылку на url; source: на этой странице, null: сервер подберет. */
  findPageLinks(url: string, source: string | null): Promise<PageLinkOptions>;
  /** POST /api/site/page-edit/links/proposals: предпросмотр ссылки со страницы source на url. */
  proposePageLink(input: { url: string; source: string; file_sha: string; mode: "wrap" | "line"; at: number; text: string }): Promise<PageEditState>;
  /** POST /api/site/page-edit/links/auto: сервер сам выбирает страницу и место и готовит предпросмотр. 409 no_sources, sources_not_in_repo, link_exists. */
  autoPageLink(url: string): Promise<PageEditState>;
  /** POST /api/site/page-edit/links/approve: одно согласие на все показанные ссылки или ни на одну. */
  approvePageLinks(items: { id: string; preview_sha: string }[]): Promise<PageEditState>;
  approvePageEdit(id: string, previewSha: string): Promise<PageEditState>;
  /** Те же действия сотрудника над сайтом клиента: /api/admin/clients/{id}/page-edit, раздел «Клиенты». Разрешение включает только владелец. */
  clientPageEdit(clientId: string): PageEditApi;
  /** GET /api/site/page-lift: каким страницам почти на первой странице поиска нужна ссылка и что дали прежние. */
  getPageLift(): Promise<PageLift>;
  actPageEdit(id: string, kind: "reject" | "rollback" | "check"): Promise<PageEditState>;
  /** GET /api/site/page-merge: объединение слабых страниц (docs/PAGE-MERGE.md). Ни сайт, ни GitHub не вызываются. */
  getPageMerge(): Promise<PageMergeState>;
  /** PUT /api/site/page-merge/permission: только владелец, включение как у page-edit. */
  setPageMergePermission(enabled: boolean, seen?: SeenPermission): Promise<PageMergeState>;
  /** POST /api/site/page-merge/proposals: до limits.rows строк, ответ по каждой. busy: повторить через 3 секунды. */
  proposePageMerge(rows: PageMergeRow[]): Promise<PageMergeProposed>;
  /** POST /api/site/page-merge/approve: одно согласие на все показанные страницы или ни на одну. */
  approvePageMerge(items: { id: string; preview_sha: string }[]): Promise<PageMergeState>;
  /** reject: снять из списка или очереди; rollback: вернуть убранные страницы на сайт. */
  actPageMerge(kind: "reject" | "rollback", ids: string[]): Promise<PageMergeState>;
  /** resume: продолжить остановленную очередь; check: проверить начатое сейчас. */
  nudgePageMerge(kind: "resume" | "check"): Promise<PageMergeState>;
  /** То же для сотрудника над сайтом клиента: /api/admin/clients/{id}/page-merge, раздел «Клиенты». */
  clientPageMerge(clientId: string): PageMergeApi;
  /** Снимки Яндекс Вебмастера клиента (Issue #973). Яндекс при этом не вызывается. */
  getClientWebmasterDetails(clientId: string): Promise<WebmasterDetails>;
  /** GET /api/site/health/search-split: переходы по названию компании отдельно, последнее собранное окно (Issue #2055). */
  getSearchSplit(): Promise<SearchSplit>;
  /** GET /api/reports/monthly: собранные отчеты по месяцам и ближайший следующий. */
  listMonthlyReports(): Promise<MonthlyReports>;
  /** GET /api/reports/monthly/{ГГГГ-ММ}: отчет месяца. 404 report_not_found, 422 bad_month. */
  getMonthlyReport(month: string): Promise<MonthlyReport>;
  /** GET /api/reports/weekly: отчеты по неделям проекта вкладки (Issue #723). */
  listWeeklyReports(): Promise<WeeklyReports>;
  /** GET /api/reports/weekly/{понедельник}: отчет недели; нет отчета: 404 report_not_found. */
  getWeeklyReport(week: string): Promise<WeeklyReport>;
  /** GET /api/ai-panel/results: замеры нейросетей по контрольным вопросам. В режиме поддержки 403. */
  getAiResults(): Promise<AiResults>;
  /** GET /api/ai-panel/results/{key}: тексты и источники ответов на один вопрос. 404 вопроса нет. */
  getAiAnswers(key: string): Promise<AiQuestionAnswers>;
  /** GET /api/ai-bots: заходы роботов ИИ на статьи блога на нашем поддомене за 30 дней. В режиме поддержки 403. */
  getAiBots(): Promise<AiBots>;
  /** GET /api/site/traffic-sources?days=28: переходы людей из нейросетей (группа «нейросети»). Блок в поддержке его не запрашивает. */
  getTrafficAi(): Promise<TrafficAi>;
  /** GET /api/site/plan: последний план оптимизации сайта или plan null, если его еще не составляли. Только чтение. */
  getSitePlan(): Promise<SitePlanState>;
  /** GET /api/analysis (решение 958): этапы анализа бизнеса и сайта с состоянием и причиной. Только чтение. */
  getAnalysis(): Promise<AnalysisState>;
  /** POST /api/site/plan (только владелец): запустить проверку сохраненного сайта. 409 no_site, 429 rate_limited (retry_after), 503 busy. */
  runSitePlan(): Promise<SitePlanState>;
  /** GET /api/company-profile (решение 935): состояние «О компании»; без побочных действий. 404 feature_off: выключатель не включен для клиента. */
  getCompanyProfile(): Promise<CompanyProfileState>;
  /** POST /api/company-profile/start (редактор): первый запуск изучения сайта. 202, 409 service_hold, 429 rate_limited (retry_after). */
  startCompanyProfile(): Promise<{ status: string }>;
  /** PATCH /api/company-profile/draft (редактор): автосохранение. 409 version_conflict, 422 too_long и bad_value (с полем). */
  patchCompanyDraft(version: number, ops: CompanyDraftOp[]): Promise<{ version: number; saved_at: string }>;
  /** POST /api/company-profile/confirm (редактор): одно подтверждение, пишет анкету. 409 version_conflict, field_changed, service_hold; 422 как у анкеты. */
  confirmCompanyProfile(body: CompanyConfirmBody): Promise<CompanyConfirmResult>;
  /** POST /api/company-profile/refresh (редактор): «Заполнить с сайта». 202 {status: run|running}, 429 rate_limited. */
  refreshCompanyProfile(): Promise<{ status: string }>;
  /** GET /api/company-profile/changes: предложения изменений, ждущие решения. */
  getCompanyChanges(): Promise<CompanyChange[]>;
  /** POST /api/company-profile/changes/decide (редактор): принять или отклонить предложения; принятые пишутся в анкету. */
  decideCompanyChanges(version: number, ids: string[], accept: boolean): Promise<{ version: number }>;
  /** GET /api/company-profile/sources?item=: источник элемента черновика (адрес, заголовок, цитаты). 404 item_not_found. */
  getCompanySource(item: string): Promise<CompanySource>;
  /** GET /api/package (Issue #601): пакет услуги клиента по месяцам; только чтение, цен нет. package null: тариф не назначен. */
  getPackage(): Promise<PackageView>;
  /** GET /api/package/history: вышедшие статьи с месяцем пакета, от новых к старым. */
  getPackageHistory(limit?: number, offset?: number): Promise<{ items: PackageHistoryItem[]; total: number }>;
  /** GET /api/admin/tariffs : справочник тарифов. */
  listTariffs(): Promise<ServicePlan[]>;
  /** POST /api/admin/tariffs: новый тариф. 409 title_taken, 422 bad_title, bad_articles, bad_term. */
  createTariff(body: { title: string; articles_per_month: number; term_months: number; price_minor?: number | null }): Promise<ServicePlan[]>;
  /** PATCH /api/admin/tariffs/{id}: правка условий или active; назначенные пакеты не меняются. */
  updateTariff(id: string, body: Partial<{ title: string; articles_per_month: number; term_months: number; active: boolean; price_minor: number | null }>): Promise<ServicePlan[]>;
  /** GET /api/admin/clients/{id}/package: пакет клиента, прежние назначения, справочник. */
  getServicePackage(clientId: string): Promise<ServicePackageView>;
  setServicePackage(clientId: string, body: ServicePackageBody): Promise<ServicePackageView>;
  getServiceActivation(clientId: string): Promise<ServiceActivation>;
  setServiceActivation(clientId: string, body: ServiceActivationBody): Promise<ServiceActivation>;
  getClientPackage(clientId: string): Promise<PackageView>;
  /** PUT /api/admin/clients/{id}/package: назначить тариф с даты (ГГГГ-ММ-ДД); открытый пакет закрывается, остаток переносится при carry_over. 404 plan_not_found, 409 plan_inactive, 422 bad_start. */
  assignClientPackage(clientId: string, body: AssignPackageBody): Promise<PackageView>;
  /** POST /api/admin/clients/{id}/package/end: снять тариф. 404 no_package. */
  endClientPackage(clientId: string): Promise<PackageView>;
  /** Решение 945, п. 7: создать пакет по условиям приглашения с сегодняшнего дня. */
  activateClientPackage(clientId: string): Promise<PackageView>;
  /** POST .../package/extend (решение 945): продлить на месяцы, дни или до даты. 409 extend_not_longer. */
  extendClientPackage(clientId: string, body: { months?: number; days?: number; until?: string; reason?: string }): Promise<PackageView>;
  /** GET .../package/history: история изменений тарифа, новые выше. */
  getClientPackageChanges(clientId: string): Promise<PackageEvent[]>;
  /** POST .../service/suspend и .../service/resume: приостановить и возобновить обслуживание, причина обязательна. */
  setClientService(clientId: string, action: "suspend" | "resume", reason: string): Promise<PackageView>;
  /** POST .../internal (только суперадмин): внутренний проект. 409 internal_needs_free. */
  setClientInternal(clientId: string, internal: boolean): Promise<PackageView>;
  /** GET /api/strategy: последняя версия стратегии, версии, набор тем, отклоненные темы. Только чтение. */
  getStrategy(): Promise<StrategyState>;
  /** POST /api/site/plan/auto (только владелец): поставить диагностику сохраненного адреса, если ее еще не было или пришло время повтора неудачной. Лимиты те же, что у кнопки; retry_after > 0 значит «рано». */
  autoSitePlan(): Promise<SitePlanState>;
  /** POST /api/strategy (только владелец): собрать новую версию. 409 no_site, 429 rate_limited. */
  buildStrategy(): Promise<StrategyState>;
  /** POST /api/strategy/topics/reject и restore (только владелец): отклонить или вернуть тему. */
  rejectStrategyTopic(key: string, reason: string): Promise<StrategyState>;
  restoreStrategyTopic(key: string): Promise<StrategyState>;
  /** POST /api/strategy/topics/note (только владелец): комментарий к теме без отклонения; пустой текст удаляет. 422 too_long. */
  noteStrategyTopic(key: string, text: string): Promise<StrategyState>;
  /** POST /api/strategy/topics/swap (только владелец): заменить тему плана темой из резерва (клиент согласует планы сам: пока план не согласован). 409 stale, already_approved, already_in_plan, already_written, not_in_reserve. */
  swapStrategyTopic(key: string, withKey: string): Promise<StrategyState>;
  /** POST /api/strategy/approve (только владелец): согласовать план месяца версии. 409 stale, empty_plan, already_approved. */
  approveStrategy(version: number, planSha: string): Promise<StrategyState>;
  /** PUT /api/strategy/approval-mode (только владелец): планы месяца согласует система (true) или владелец кнопкой (false). */
  setStrategyApprovalMode(auto: boolean): Promise<StrategyState>;
  /** expected: версия подключения с экрана. Оно уже другое: 409 connection_changed, ничего не отключено (так у всех отключений). */
  revokeYandex(expected?: string | null): Promise<void>;
  getBrief(): Promise<Brief>;
  saveBrief(patch: BriefData): Promise<Brief>;
  /** GET /api/brief/public: облачный бриф клиента (что читает ИИ-автор), хеш и находки автопроверки ПДн. */
  getBriefPublic(): Promise<BriefPublic>;
  /** POST /api/brief/public/approve: владелец подтверждает просмотренный полный хеш. */
  approveBriefPublic(sha: string): Promise<BriefPublic>;
  listArticles(): Promise<ArticleSummary[]>;
  /** Принимаются ли статьи проекта автоматически; выключить может владелец, включает обратно команда Echo AI. */
  getAutoAccept(): Promise<AutoAccept>;
  setAutoAccept(enabled: boolean): Promise<AutoAccept>;
  getArticle(id: string): Promise<ArticleDetail>;
  /** Файл картинки версии статьи (Issue #806): с выбранным проектом вкладки, поэтому не адрес для img. */
  getArticleMedia(id: string, name: string): Promise<Blob>;
  decideArticle(id: string, d: ArticleDecision): Promise<ArticleDetail>;
  /** POST /api/articles/{id}/announcements/{channel}/decline (только владелец): анонс этой статьи в канал не уйдет. */
  declineAnnouncement(id: string, channel: string): Promise<ArticleDetail>;
  /** PUT /api/articles/{id}/announcements/{channel}/call (только владелец): призыв в конце поста, этого или всех в сети. Пустой text убирает. */
  setAnnouncementCall(id: string, channel: string, body: { text: string; every: boolean; by_rule?: boolean }): Promise<ArticleDetail>;
  /** GET /api/signatures: подписи под именем и правило каждой сети. */
  getSignatures(): Promise<ChannelSignatures[]>;
  /** PUT /api/signatures/{channel} (только владелец): сохранить подпись. every 0: ставить вручную, 1, 3, 5: самой в каждый такой пост. */
  saveSignature(channel: string, body: { id: string | null; name: string; text: string; every: number }): Promise<ChannelSignatures[]>;
  /** DELETE /api/signatures/{channel}/rule: больше не ставить подпись самой. */
  stopSignature(channel: string): Promise<ChannelSignatures[]>;
  deleteSignature(channel: string, id: string): Promise<ChannelSignatures[]>;
  /** POST /api/articles/{id}/announcements/{channel}/ask-check: слова просьбы, из-за которых пост станет рекламой. refused: в этой сети просьбу не выполним. */
  checkAsk(id: string, channel: string, ask: string): Promise<{ words: string[]; refused: boolean }>;
  /** PUT /api/articles/{id}/announcements/{channel}/keep: отклонить новый вариант, прежний текст выходит как раньше. */
  keepDraft(id: string, channel: string, sha: string): Promise<ArticleDetail>;
  /** POST /api/articles/{id}/announcements/{channel}/rewrite (только владелец): переделать черновик по просьбе. Ответ до нескольких минут. */
  rewriteDraft(id: string, channel: string, ask: string): Promise<ArticleDetail>;
  /** PUT /api/articles/{id}/announcements/{channel}/version (только владелец): вернуть версию черновика. */
  setDraftVersion(id: string, channel: string, version: string): Promise<ArticleDetail>;
  /** PUT /api/articles/{id}/announcements/{channel}/approve (только владелец): утвердить измененный черновик или снять согласие. */
  approveDraft(id: string, channel: string, body: { sha: string; on: boolean }): Promise<ArticleDetail>;
  /** POST /api/articles/{id}/announcements/{tg или site}/picture: нарисовать картинку по промпту. seen: что видит человек, другой на сервере: 409 prompt_changed. Ответ до нескольких минут. */
  drawPicture(id: string, channel: string, seen: { style: string; scene: string }): Promise<ArticleDetail>;
  /** PUT .../picture-prompt: промпт картинки публикации, бесплатно. default: сделать template стилем площадки или снять его, null: стиль площадки не менять. */
  savePicturePrompt(id: string, channel: string, body: { style: string; scene: string; template: string | null; default: boolean | null }): Promise<ArticleDetail>;
  /** PUT /api/articles/{id}/announcements/{tg или site}/picture: поставить прежнюю картинку. null: ту, что была до просьб. */
  setPicture(id: string, channel: string, picture: string | null): Promise<ArticleDetail>;
  /** GET /api/articles/{id}/pictures/{номер или original}: original это обложка поста, которую рисует сервер. */
  getPostPicture(id: string, picture: string): Promise<Blob>;
  /** POST /api/articles/{id}/picture-templates: сохранить описание, то же имя заменяет прежнее. */
  savePictureTemplate(id: string, body: { name: string; text: string }): Promise<ArticleDetail>;
  deletePictureTemplate(id: string, template: string): Promise<ArticleDetail>;
  /** POST /api/articles/{id}/announcements/{channel}/repost (только владелец): удалить вышедший пост и опубликовать анонс заново. */
  repostAnnouncement(id: string, channel: string): Promise<ArticleDetail>;
  /** GET /api/articles/{id}/manual: ручные строки статьи. Читают все участники. */
  getManualState(articleId: string): Promise<ManualState>;
  /** POST .../manual/site/take (только владелец): публиковать статью на сайт вручную, автоматика строку не берет. */
  takeManual(articleId: string, channel: string): Promise<void>;
  /** POST .../manual/site/release (только владелец): вернуть автоматике, пока текст не выдавался. */
  releaseManual(articleId: string, channel: string): Promise<void>;
  /** POST .../manual/{channel}/text (только владелец): выдать текст; при паузе клиента сервер отказывает (409 paused). */
  getManualText(articleId: string, channel: string): Promise<ManualText>;
  /** POST .../manual/{channel}/published (только владелец): адрес вышедшего материала; сервер проверяет паузу и адрес. */
  markManualPublished(articleId: string, channel: string, url: string): Promise<void>;
  /** GET /api/published: вышедшие материалы клиента. */
  listPublished(): Promise<PublishedList>;
  /** Результаты по вышедшим статьям: индексация, показы и клики до и после выхода (Issue #453). */
  listPublishedResults(): Promise<PublishedResults>;
  getArticleWorks(): Promise<ArticleWorks>;
  getPostResults(): Promise<PostResults>;
  /** GET /api/articles/{id}/card: карточка статьи по запросу (показы, переходы, цели, история, рекомендации). 404 not_found: чужая и несуществующая одинаково. */
  getArticleCard(id: string): Promise<ArticleCard>;
  /** GET /api/articles/{id}/reading: как читают статью по закрытым неделям (Issue 858). Режим поддержки получает 403. */
  getArticleReading(id: string): Promise<ArticleReading>;
  /** GET /api/audit/reports: отчеты аудита этого клиента (читают все участники). */
  listAuditReports(): Promise<AuditReportSummary[]>;
  /** GET /api/audit/reports/{id}: чужой и несуществующий отчет одинаково 404 not_found. */
  getAuditReport(id: string): Promise<AuditReportDetail>;
  /** POST /api/audit/claim (только владелец): привязать отчет по ключу. 404 not_found: ключ чужого и неизвестного отчета неразличимы. */
  claimAuditReport(key: string): Promise<AuditClaim>;
  /** POST /api/audit/claim/check (только владелец): какой отчет привязывается, без записи. 404 not_found как у claim. */
  checkAuditClaim(key: string): Promise<AuditClaimCheck>;
  /** GET /api/audit/reports/{id}/pdf: файл PDF полного отчета. */
  getAuditPdf(id: string, scope?: "preview" | "full"): Promise<Blob>;
  /** GET /api/admin/ai-keys (admin, super_admin). */
  listAiKeys(): Promise<AiKeyList>;
  /** POST /api/admin/ai-keys. Ключ уходит на сервер один раз и обратно не возвращается. */
  createAiKey(input: AiKeyInput): Promise<AiKey>;
  /** PATCH /api/admin/ai-keys/{id}. */
  updateAiKey(id: string, patch: AiKeyPatch): Promise<AiKey>;
  /** DELETE /api/admin/ai-keys/{id}. */
  deleteAiKey(id: string): Promise<void>;
  /** POST /api/admin/ai-keys/{id}/check: проверка шлюза не чаще раза в 10 секунд (429 rate_limited). */
  checkAiKey(id: string): Promise<AiKeyCheck>;
  /** GET /api/admin/telegram-bot (раздел «Ключи ИИ»): имя бота, маска токена, состояние webhook. Токена нет. */
  getNotifyBot(): Promise<NotifyBot>;
  /** PUT /api/admin/telegram-bot: только super_admin. Токен уходит один раз и обратно не возвращается. */
  setNotifyBotToken(token: string): Promise<NotifyBot>;
  /** DELETE /api/admin/telegram-bot: только super_admin. */
  removeNotifyBot(): Promise<void>;
  /** GET /api/admin/engine: состояние платформы одними счетчиками, только super_admin. */
  getEngineState(): Promise<EngineState>;
  /** GET /api/admin/publisher/guard: действует ли запрет отправки, только super_admin. */
  getPublisherGuard(): Promise<PublisherGuard>;
  /** POST .../guard/hold: включить запрет, даже если он уже действует. window_from: время копии. 400 bad_window: оно в будущем. */
  holdPublisherGuard(input: { window_from: string }): Promise<PublisherGuard>;
  /** POST .../guard/release: снять запрет. 400: `detail` это код отказа; 409 not_held: уже снят. */
  releasePublisherGuard(input: { note: string; confirmed: boolean; without_ext: boolean }): Promise<PublisherGuard>;
  /** /api/admin/draft-rewrite: переделка черновиков клиентами, только super_admin. */
  getDraftRewrite(): Promise<DraftRewriteState>;
  setDraftRewrite(enabled: boolean): Promise<DraftRewriteState>;
  /** PUT /api/admin/draft-rewrite/pictures: 409 picture_price_unknown, если каталог шлюза не назвал цену. */
  setDraftPictures(enabled: boolean): Promise<DraftRewriteState>;
  /** /api/admin/vk-key: смотреть может раздел «Ключи ИИ», менять только super_admin. */
  getVkKey(): Promise<VkKeyState>;
  setVkKey(key: string): Promise<VkKeyState>;
  removeVkKey(): Promise<VkKeyState>;
  /** /api/admin/ai-probe: выбор, цена и включение платного замера нейросетей, только super_admin. */
  getAiProbe(): Promise<AiProbeState>;
  launchAiProbe(input: AiProbeLaunch): Promise<AiProbeState>;
  stopAiProbe(): Promise<AiProbeState>;
  /** /api/admin/clients/{id}/ai-panel: вопросы клиента к нейросетям (раздел «Клиенты»). */
  getAiPanel(clientId: string): Promise<AiPanelAdmin>;
  startAiPanel(clientId: string): Promise<AiPanelAdmin>;
  dropAiPanel(clientId: string): Promise<AiPanelAdmin>;
  approveAiPanel(clientId: string): Promise<AiPanelAdmin>;
  setAiPanelQuestion(clientId: string, key: string, text: string): Promise<AiPanelAdmin>;
  addAiPanelQuestion(clientId: string, text: string, kind: "general" | "branded"): Promise<AiPanelAdmin>;
  removeAiPanelQuestion(clientId: string, key: string): Promise<AiPanelAdmin>;
  /** Названия компании; домены и конкуренты уходят прежними: сервер заменяет весь набор. */
  setAiPanelBrands(clientId: string, brands: string[], keep: Pick<AiPanelDraft, "domains" | "competitors">): Promise<AiPanelAdmin>;
  /** /api/admin/threads-app: смотреть может раздел «Ключи ИИ», менять только super_admin. */
  getThreadsApp(): Promise<ThreadsAppState>;
  setThreadsApp(appId: string, secret: string): Promise<ThreadsAppState>;
  removeThreadsApp(): Promise<ThreadsAppState>;
  /** GET /api/admin/telegram-bot/team-chat (раздел «Ключи ИИ»): привязан ли чат оповещений команды. */
  getTeamAlertChat(): Promise<TeamAlertChat>;
  /** POST /api/admin/telegram-bot/team-chat/code: только super_admin; код на 30 минут. */
  issueTeamAlertCode(): Promise<TeamAlertCode>;
  /** POST /api/admin/telegram-bot/team-chat/test: пробное сообщение в привязанный чат; sent=false: Telegram не принял. */
  /** topic_lost: темы нет или она закрыта, сообщение ушло в общий чат группы. */
  testTeamAlertChat(): Promise<{ sent: boolean; topic_lost: boolean }>;
  /** PUT /api/admin/telegram-bot/team-chat/topic: тема группы по ссылке; пустая строка: общий чат. */
  setTeamAlertTopic(link: string): Promise<TeamAlertChat>;
  /** DELETE /api/admin/telegram-bot/team-chat: отвязать чат. */
  unlinkTeamAlertChat(): Promise<void>;
  /** /api/admin/bank-income: только super_admin (Issue #1595). */
  getBankIncome(): Promise<BankIncome>;
  setBankToken(token: string): Promise<BankIncome>;
  setBankShowPayer(on: boolean): Promise<BankIncome>;
  /** Три галочки счетов: ключи из accounts. Операции выбор не меняет. */
  setBankAccounts(pick: BankPick): Promise<BankIncome>;
  issueBankCode(): Promise<BankCode>;
  /** Тема подключенной группы по ссылке из Telegram; пустая строка: общий чат. */
  setBankTopic(link: string): Promise<BankIncome>;
  testBankChat(): Promise<{ sent: boolean }>;
  removeBankIncome(): Promise<void>;
  /** GET /api/notify/telegram (владелец клиента). */
  getMailNotify(): Promise<MailNotify>;
  /** Меняется только названное: письма о действии (on) или об отчете (reports_on). */
  setMailNotify(input: { on?: boolean; reports_on?: boolean }): Promise<MailNotify>;
  notifyOverview(): Promise<NotifyOverview>;
  /** POST /api/notify/telegram/codes: одноразовый код привязки (30 минут). */
  notifyNewCode(purpose: NotifyPurpose): Promise<NotifyCode>;
  /** PATCH /api/notify/telegram/chats/{id}: частота, виды сводок, пауза. Первое сохранение с видами = согласие. */
  notifyPatchChat(id: string, patch: NotifyChatPatch): Promise<NotifyChat>;
  /** DELETE /api/notify/telegram/chats/{id}: отвязать. В чат ничего не пишется. */
  notifyUnlinkChat(id: string): Promise<void>;
  /** GET /api/site/webmaster: что мы знаем о подтверждении прав (Яндекс не вызывается). */
  webmasterStatus(): Promise<WebmasterStatus>;
  /** POST /api/site/webmaster/add (владелец): добавить сайт в Вебмастер клиента и получить код подтверждения. */
  webmasterAdd(): Promise<WebmasterStatus>;
  /** POST /api/site/webmaster/check (владелец): прочитать состояние подтверждения у Яндекса. */
  webmasterCheck(): Promise<WebmasterStatus>;
  /** POST /api/site/webmaster/verify (владелец): запустить проверку способом, код клиент уже разместил. */
  webmasterVerify(method: WebmasterMethod): Promise<WebmasterStatus>;
  /** GET /api/blog: настройки блога на поддомене, записи DNS и что уже подтверждено (сеть не вызывается). */
  getBlog(): Promise<BlogView>;
  /** PUT /api/blog (владелец): имя поддомена и настройки. Смена имени сбрасывает подтверждение. */
  saveBlog(input: BlogInput): Promise<BlogView>;
  /** POST /api/blog/check (владелец): прочитать DNS и подтвердить владение доменом (не чаще раза в 10 секунд). */
  /** pressed: проверить попросил человек кнопкой; служба тогда и сама начинает проверять заново. */
  checkBlog(pressed?: boolean): Promise<BlogView>;
  /** DELETE /api/blog (владелец): выключить блог и освободить имя. seen: блог, о котором спросили человека; действует уже другой: 409 blog_changed. */
  disableBlog(seen: BlogView): Promise<BlogView>;
  /** GET /api/admin/audit (admin с открытым разделом «Журнал действий», super_admin). */
  listAudit(q?: AuditQuery): Promise<AuditPage>;
  /** GET /api/admin/site-audits (раздел «clients»): последние 100 проверок сотрудников. */
  listSiteAudits(): Promise<SiteAudit[]>;
  /** POST /api/admin/site-audits: проверить сайт. Готовый отчет не старше месяца отдается вместо новой проверки;
   *  again: проверить все равно (отчет моложе 15 минут вернется и тогда). */
  startSiteAudit(url: string, again?: boolean): Promise<SiteAuditStart>;
  /** POST /api/admin/site-audits/{id}/pdf: отчет для отправки клиенту; скачивание пишется в журнал. */
  getSiteAuditPdf(id: string, fixes?: boolean): Promise<Blob>;
  /** /api/admin/site-audits/bot: свой чат с ботом для диагностики. */
  getSiteBot(): Promise<SiteBotState>;
  issueSiteBotCode(): Promise<{ link: string; expires_at: string }>;
  unlinkSiteBot(): Promise<SiteBotState>;
  /** GET /api/admin/audit-leads (раздел «Заявки аудита»): список с замаскированными контактами и счетчиками. */
  listAuditLeads(q?: AuditLeadQuery): Promise<AuditLeadPage>;
  /** POST /api/admin/audit-leads/{id}/contact: контакт целиком; каждый показ пишется в журнал действий. */
  revealAuditLead(id: string, expectedLeadAt: string): Promise<LeadContact>;
  /** Полный PDF по заявке в работе. Не отправляет файл и не меняет статус. */
  getAuditLeadPdf(id: string, expectedLeadAt: string): Promise<Blob>;
  /** POST /api/admin/audit-leads/{id}/status: new -> in_work -> done, назад нельзя. */
  setAuditLeadStatus(id: string, status: "in_work" | "done", expectedLeadAt: string): Promise<AuditLead>;
  /** POST /api/admin/audit-leads/{id}/erase: удалить заявку (отзыв согласия). */
  eraseAuditLead(id: string, input: LeadEraseInput, expectedLeadAt: string): Promise<LeadErase>;
  /** POST /api/admin/audit-leads/erase-by-contact: удалить все заявки человека по его контакту. */
  eraseAuditLeadsByContact(kind: LeadContactKind, value: string, receivedOn?: string): Promise<LeadErase>;
  /** POST /api/admin/audit-leads/stop-mail: не слать на эту почту советы и предложения, заявки не трогать. */
  stopAuditLeadMail(email: string): Promise<LeadMailStop>;
  /** GET /api/admin/audit-consent: версия согласия, при которой сбор контактов включен, и чего не хватает. */
  getAuditConsent(): Promise<AuditConsent>;
  /** PUT /api/admin/audit-consent (только super_admin): включить сбор для версии согласия. */
  setAuditConsent(version: string, confirmed: string[]): Promise<AuditConsent>;
  /** POST /api/admin/audit-consent/off (только super_admin): выключить сбор контактов. */
  disableAuditConsent(): Promise<AuditConsent>;
  /** GET /api/admin/clients (admin с открытым разделом «Клиенты», super_admin). */
  listClients(query?: AdminClientsQuery): Promise<AdminClientList>;
  /** GET /api/admin/clients/{id}/overview (раздел «Клиенты»): карточка клиента. */
  /** Передача проекта клиента другому сотруднику: только суперадмин. */
  getProjectHandoff(id: string): Promise<ProjectHandoff>;
  handoffProject(id: string, input: ProjectHandoffRequest): Promise<{ id: string; owner_id: string }>;
  getDomainMove(id: string): Promise<{ available: boolean; pending: DomainMoveTarget | null; source_display_url?: string }>;
  prepareDomainMove(id: string, input: DomainMoveRequest): Promise<DomainMoveTarget>;
  activateDomainMove(id: string, input: Omit<DomainMoveAction, "cancel_reason">): Promise<DomainMoveTarget>;
  cancelDomainMove(id: string, input: DomainMoveAction): Promise<DomainMoveTarget>;
  getClientOverview(clientId: string): Promise<AdminClientCard>;
  /** Где появиться, чтобы нейросети назвали клиента: только чтение последнего замера. */
  getAiPlaces(clientId: string): Promise<AiPlaces>;
  /** Что отправить клиенту: текст целиком и группы, куда может писать бот. */
  getClientAsks(clientId: string): Promise<ClientAsks>;
  clientAsksPdf(clientId: string, codes: string[], version: string): Promise<Blob>;
  sendClientAsks(clientId: string, chatId: string, codes: string[], version: string): Promise<{ result: "sent" | "unknown" }>;
  getGoogleCheck(clientId: string): Promise<GoogleCheck>;
  /** GET, PUT /api/admin/clients/{id}/index-gate: берет ли Яндекс новые статьи в поиск, раздел «clients» (docs/INDEX-GATE.md). null: порог по умолчанию. */
  getIndexGate(clientId: string): Promise<IndexGate>;
  setIndexGate(clientId: string, input: { enabled: boolean; min_share: number | null; min_pages: number | null }): Promise<IndexGate>;
  /** Отметка сотрудника. note: что написал Google, только у found. paused_now: запись поставила паузу публикаций. */
  markGoogleCheck(clientId: string, result: "clean" | "found", note?: string): Promise<GoogleCheck & { paused_now: boolean }>;
  /** Пригласить клиента в его готовый кабинет; у кого аккаунт уже есть, получает сайт сразу. */
  openClientLogin(clientId: string, email: string): Promise<ClientLogin>;
  closeClientLogin(clientId: string, userId: string): Promise<ClientLogin>;
  /** GET /api/admin/clients/{id}/company-profile (решение 935, раздел 6.6): «О компании» клиента для админа и поддержки. 404 feature_off: не включено для клиента. */
  getAdminCompanyProfile(clientId: string): Promise<AdminCompanyProfile>;
  /** Из чего выбирать в форме нового клиента. sale: форму открыли из этой заявки. */
  getClientForm(sale?: string): Promise<ClientForm>;
  /** Такой сайт уже есть у клиента: номер его карточки. Скрытого проекта сотрудник здесь не увидит. */
  findClientBySite(site: string): Promise<{ client_id: string | null }>;
  /** Завести клиента одной записью: отказ ничего не меняет. 409 client_exists: такой сайт уже есть, в data.client_id чей. */
  addClient(input: NewClient): Promise<ClientAdded>;
  /** Контакт для связи по клиенту (решение 949) и кто его привел: переданные поля меняются, null стирает. Раздел clients. */
  setClientContacts(clientId: string, patch: Partial<Record<"name" | "email" | "phone" | "referred_by", string | null>>): Promise<{ contacts: ClientContacts | null; changed: boolean }>;
  /** POST /api/admin/clients/{id}/test: метка «тестовый проект», работу проекта не меняет. Раздел clients. */
  setClientTest(clientId: string, test: boolean, tag?: TestTag | null): Promise<void>;
  /** Убрать из списка «Клиенты» в архив или вернуть; работу проекта не меняет. */
  setClientArchived(clientId: string, archived: boolean): Promise<void>;
  /** Скрыть проект от остальных администраторов или показать снова; только суперадмин. */
  setClientHidden(clientId: string, hidden: boolean): Promise<void>;
  /** POST /api/admin/clients/{id}/publishing/pause (раздел «Клиенты»): пауза публикаций клиента, причина обязательна. */
  pauseClientPublishing(clientId: string, reason: string): Promise<void>;
  /** POST /api/admin/clients/{id}/publishing/resume: снять паузу (свою, клиента или другого админа). */
  resumeClientPublishing(clientId: string): Promise<void>;
  /** POST /api/admin/clients/{id}/slug (только super_admin, Issue #457): переименовать slug клиента, пока к нему ничего не привязано. 400 invalid_slug; 409 slug_reserved, slug_taken, slug_unchanged, slug_has_articles, slug_has_blog, slug_has_brief_export, slug_public_repo. */
  renameClientSlug(clientId: string, slug: string): Promise<{ slug: string; previous: string }>;
  /** GET /api/admin/clients/{id}/brief-public (раздел «Клиенты»): облачный бриф клиента на просмотр. */
  getClientBriefPublic(clientId: string): Promise<BriefPublic>;
  /** POST .../brief-public/approve (только super_admin): версия с полным хешем sha (full_sha) просмотрена. 409: stale, incomplete, pii_found. */
  approveClientBriefPublic(clientId: string, sha: string): Promise<BriefPublic>;
  /** POST .../brief-public/export (только super_admin): текст для content/<клиент>/brief-public.md названному получателю; выгрузка пишется в журнал. 422 bad_recipient, 409 recipient_not_allowed. */
  exportClientBriefPublic(clientId: string, sha: string, recipient: BriefRecipient): Promise<BriefPublic>;
  /** Исходный срез показателей сайта клиента (раздел «Клиенты», решение 85, Issue #625). */
  getClientBaseline(clientId: string): Promise<AdminBaseline>;
  /** POST .../baseline: начать срез (черновик) текущего адреса сайта. 409 exists, already_changed, site_missing. */
  startClientBaseline(clientId: string): Promise<AdminBaseline>;
  /** POST .../baseline/capture: копия свежих чисел «Здоровья сайта»; result по источнику added или причина пропуска. */
  captureClientBaseline(clientId: string): Promise<AdminBaseline>;
  /** POST .../baseline/items: запись «нет данных» с причиной из закрытого списка. */
  addClientBaselineNoData(clientId: string, source: BaselineSource, origin: string, subject: string, reason: string): Promise<AdminBaseline>;
  /** PUT .../baseline/control: контрольная страница того же сайта либо причина ее отсутствия. */
  setClientBaselineControl(clientId: string, body: { control_url: string } | { control_reason: string }): Promise<AdminBaseline>;
  /** POST .../baseline/seal: печать; после нее срез неизменен. 409 incomplete, control_missing, already_changed. */
  sealClientBaseline(clientId: string): Promise<AdminBaseline>;
  /** GET /api/admin/clients/{id}/strategy-topics (раздел «Клиенты»): действующий набор тем, потолок, текущий brief_sha. */
  getClientStrategyTopics(clientId: string): Promise<AdminStrategyTopics>;
  /** GET /api/admin/clients/{id}/webmaster-queries (раздел «Клиенты», Issue #679): популярные запросы Яндекс Вебмастера клиента, только просмотр; выгрузки наружу нет. */
  getClientWebmasterQueries(clientId: string): Promise<AdminWebmasterQueries>;
  /** GET /api/admin/clients/{id}/repo-access (раздел «Клиенты», решение 131): состояние доступа к репозиторию сайта и подтвержденный формат статьи, без токена. */
  getClientRepoAccess(clientId: string): Promise<AdminRepoAccess>;
  /** POST .../repo-access/format/suggest (этап 4а, Issue #754): сервер читает репозиторий ключом клиента и предлагает формат; сохраняет само предложение, формат не меняет. 409 no_access, needs_action; 429 rate_limited; 422 и 503 с кодом. */
  suggestClientRepoFormat(clientId: string): Promise<AdminRepoFormatSuggestion>;
  /** PUT .../repo-access/format: подтвердить формат (с этого момента публикатор берет статьи клиента). repo: по какому репозиторию составлен формат; клиент сменил его: 409 repo_changed. 422 {error: "format", code}. */
  setClientRepoFormat(clientId: string, format: AdminRepoFormat, repo?: string | null, htmlChecked?: boolean): Promise<AdminRepoAccess>;
  /** POST .../strategy-topics: загрузить набор тем (JSON, docs/STRATEGY.md, раздел 4). 422 с кодом, index, field; 409 brief_mismatch. */
  importClientStrategyTopics(clientId: string, body: unknown): Promise<AdminStrategyTopics>;
  /** PUT .../strategy-month: потолок статей в месяц (1-60 или null). */
  /** value: исключение из тарифа (1-60, причина обязательна); null снимает исключение, потолок снова из тарифа. */
  setClientStrategyMonth(clientId: string, value: number | null, reason?: string): Promise<AdminStrategyTopics>;
  /** POST .../strategy-reviews: решение человека по теме последней версии (Issue #624). 409 not_check, 422 reason_required. */
  reviewClientStrategyTopic(clientId: string, key: string, decision: "new" | "refuse", reason: string): Promise<AdminStrategyTopics>;
  /** POST .../strategy-reviews/remove: снять решение, тема возвращается к решению правила. */
  unreviewClientStrategyTopic(clientId: string, key: string): Promise<AdminStrategyTopics>;
  /** PUT .../strategy-ymyl (PR #833): ymyl темы согласованного плана (null снимает). 422 bad_ymyl, 404 topic_not_found, 409 not_approved. */
  setClientStrategyYmyl(clientId: string, key: string, ymyl: string | null): Promise<AdminStrategyTopics>;
  /** GET /api/admin/clients/{id}/generation-input (раздел «Клиенты»): что войдет в выгрузку для генерации статей (Issue #514); журнал не пишется. */
  getClientGenerationInput(clientId: string): Promise<GenerationInputPreview>;
  /** POST .../generation-input (только super_admin): архив content/<slug>/ (plan.tsv, site-pages.tsv, brief-public.md); ymyl по ключу темы и plan_sha просмотра; выгрузка брифа пишется в журнал. 409/422 с кодом и причиной. */
  exportClientGenerationInput(clientId: string, ymyl: Record<string, string>, planSha: string): Promise<Blob>;
  /** GET /api/admin/clients/{id}/topics-input (раздел «Клиенты»): вход треда набора тем (Issue #516), до плана; журнал не пишется. */
  getClientTopicsInput(clientId: string): Promise<TopicsInputPreview>;
  /** POST .../topics-input (только super_admin): архив content/<slug>/ (brief-public.md, site-pages.tsv); brief_sha просмотра; выгрузка брифа пишется в журнал. 409 с кодом и причиной. */
  exportClientTopicsInput(clientId: string, briefSha: string): Promise<Blob>;
  /** GET /api/admin/clients/{id}/brief-exports (раздел «Клиенты»): журнал выгрузки облачного брифа. */
  getClientBriefExports(clientId: string): Promise<BriefExports>;
  /** POST /api/admin/brief-exports/{id}/copy-deleted (только super_admin): копия удалена у получателя (эта и более ранние тому же получателю). */
  markBriefCopyDeleted(exportId: string): Promise<BriefExports>;
  /** GET /api/admin/brief-exports?client_ref= (раздел «Клиенты»): тот же журнал, работает и после удаления клиента. */
  getBriefExportsByRef(clientRef: string): Promise<BriefExports>;
  /** GET /api/admin/finance/clients (раздел «finance»): сводка и список со статусом и состоянием оплаты. */
  listPaymentClients(offset?: number): Promise<FinClientList>;
  /** GET /api/admin/finance/clients/{id}: карточка, история оплат, операции для привязки. */
  getPaymentClient(clientId: string): Promise<FinClientCard>;
  /** POST /api/admin/finance/clients/{id}/status. */
  setClientStatus(clientId: string, status: ClientStatus): Promise<void>;
  /** POST /api/admin/finance/clients/{id}/payments. Пересечение без подтверждения: 409 period_overlap. */
  addClientPayment(clientId: string, input: PaymentInput): Promise<ClientPayment>;
  /** POST /api/admin/finance/payments/{id}/void: аннулировать с причиной (удаления нет). */
  voidClientPayment(paymentId: string, reason: string): Promise<ClientPayment>;
  /** POST /api/admin/finance/payments/{id}/link: связать с операцией выписки. */
  linkClientPayment(paymentId: string, transactionId: string): Promise<ClientPayment>;
  /** GET /api/admin/finance/reconciliation: очереди сверки. */
  getReconciliation(): Promise<Reconciliation>;
  /** GET /api/admin/finance: счета, остатки на сегодня, ДДС текущего месяца, очередь «Разметить» (Issue #69). */
  getFinanceOverview(): Promise<FinOverview>;
  /** POST /api/admin/finance/accounts. */
  createFinAccount(input: FinAccountInput): Promise<FinAccount>;
  /** POST /api/admin/finance/accounts/{id}: имя, вид, активность, начальный остаток и его дата. */
  updateFinAccount(accountId: string, patch: FinAccountPatch): Promise<FinAccount>;
  /** POST /api/admin/finance/accounts/{id}/remove: убрать счет без номера и операций, которого в банке больше нет. */
  removeFinAccount(accountId: string): Promise<void>;
  /** GET /api/admin/finance/categories: статьи ДДС (и неактивные). */
  listFinCategories(): Promise<FinCategory[]>;
  createFinCategory(input: FinCategoryInput): Promise<FinCategory>;
  updateFinCategory(categoryId: string, patch: FinCategoryPatch): Promise<FinCategory>;
  /** POST /api/admin/finance/categories/seed: стартовый набор, только пока статей нет (409 categories_exist). */
  seedFinCategories(): Promise<FinCategory[]>;
  /** GET /api/admin/finance/transactions: операции по фильтру, итоги по фильтру. */
  listLedger(filters: LedgerFilters, offset?: number): Promise<LedgerPage>;
  /** POST /api/admin/finance/transactions/label: разметка одной или многих операций (все или ни одной). */
  labelLedger(ids: string[], input: LabelInput): Promise<number>;
  /** GET /api/admin/finance/transactions.csv: выгрузка по фильтру (факт выгрузки пишется в журнал). */
  exportLedgerCsv(filters: LedgerFilters): Promise<Blob>;
  /** GET /api/admin/finance/dds?period=2026-12 | 2026-Q4 | 2026 (без периода: текущий месяц). */
  getDds(period?: string): Promise<DdsReport>;
  /** GET /api/admin/finance/income?year=2026: приходы по клиентам. */
  getIncome(year?: number): Promise<IncomeReport>;
  /** GET /api/admin/finance/imports: история загрузок. */
  listFinImports(): Promise<FinImport[]>;
  /** POST /api/admin/finance/imports: файл CSV, ответ предпросмотр; в базу ничего не пишется до подтверждения. */
  uploadStatement(accountId: string, file: Blob, filename: string, period: { from: string; to: string } | null): Promise<FinImportPreview>;
  confirmFinImport(importId: string): Promise<FinImport>;
  rejectFinImport(importId: string): Promise<FinImport>;
  /** GET /api/admin/finance/template: шаблон CSV. */
  getStatementTemplate(): Promise<Blob>;
  /** GET /api/admin/admins (только super_admin). */
  listAdmins(): Promise<AdminTeam>;
  /** POST /api/admin/admins: выдать права или пригласить. */
  grantAdmin(login: string): Promise<AdminGrantResult>;
  /** PUT /api/admin/admins/{user_id}/sections: весь набор открытых разделов админа. Возвращает админа с новым набором. */
  setAdminSections(userId: string, sections: string[]): Promise<AdminUser>;
  /** DELETE /api/admin/admins/{user_id}: снять права админа. keep: сайты с экрана, которые ему оставляют;
   *  за человеком есть другие: 409 has_projects. */
  revokeAdmin(userId: string, keep: string[]): Promise<void>;
  /** POST /api/admin/admins/{user_id}/disable|enable: отключить или включить вход админа. */
  setAdminDisabled(userId: string, disabled: boolean): Promise<AdminUser>;
  /** DELETE /api/admin/admin-invites/{invite_id}. */
  cancelAdminInvite(inviteId: string): Promise<void>;
  /** Приглашения клиентов (раздел «Клиенты», миграция 0083). */
  listClientInvites(): Promise<ClientInviteList>;
  prepareClient(input: { email: string; company: string; plan_id: string; seen?: SeenTerms; price_minor?: number; months?: number; start_on: string }): Promise<PreparedClient>;
  createClientInvite(input: ClientInviteInput): Promise<ClientInvite>;
  resendClientInvite(inviteId: string): Promise<ClientInvite>;
  cancelClientInvite(inviteId: string): Promise<void>;
  /** POST /api/admin/admins/{user_id}/totp/reset: сбросить приложение админа, его сессии закрываются. */
  resetAdminTotp(userId: string): Promise<AdminUser>;
  /** GET /api/account/totp (только админ). */
  totpState(): Promise<TotpState>;
  /** POST /api/account/totp/setup: новый секрет и QR. */
  totpSetup(): Promise<TotpSetup>;
  /** POST /api/account/totp/confirm: код из нового приложения. Ответ: коды восстановления (один раз). */
  totpConfirm(code: string): Promise<string[]>;
  /** POST /api/account/totp/verify: код из приложения или код восстановления. */
  totpVerify(code: string): Promise<TotpVerifyResult>;
  /** POST /api/account/totp/recovery: новый набор кодов восстановления (свежий код). */
  totpRecovery(): Promise<string[]>;
  /** POST /api/account/totp/disable: отключить свое приложение, только верным кодом в этом запросе (решение 93). */
  totpDisable(code: string): Promise<void>;
  /** GET /api/admin/signup. */
  getSignup(): Promise<SignupSettings>;
  /** PUT /api/admin/signup. */
  setSignupMode(mode: SignupMode): Promise<SignupSettings>;
  /** POST /api/admin/signup/allowlist. */
  addSignupLogin(login: string): Promise<SignupAllowItem>;
  /** DELETE /api/admin/signup/allowlist/{id}. */
  removeSignupLogin(id: string): Promise<void>;
}

/** Дополнительные числа из тела ошибки: bad_code несет attempts_left, rate_limited несет retry_after (секунды). */
export interface ApiErrorData {
  /** Поступление: оплаты, с которыми пересекся период (Issue #1671). */
  overlaps?: ReceiptOverlap[];
  /** Вид непонятного ответа банка: имена полей без значений (Issue #1595). */
  shape?: string;
  /** client_exists: клиент, у которого этот сайт уже есть (Issue #1671). */
  client_id?: string;
  attempts_left?: number;
  retry_after?: number;
  /** Короткий код причины (site_error безопасной правки: auth, forbidden, network и т.п.). */
  reason?: string;
  /** Номер темы и поле при отказе загрузки набора тем стратегии (Issue #452). */
  index?: number;
  field?: string;
  /** Предел в знаках при отказе too_long и too_large брифа. */
  limit?: number;
  /** «О компании», 409 field_changed у подтверждения: значение поля в анкете и в черновике (решение 935, раздел 8.3). */
  brief_value?: string;
  draft_value?: string;
  /** «О компании», 409 version_conflict у подтверждения: элементы черновика новее показанной версии (их подсветить). */
  new_items?: string[];
  /** «О компании», 429 у /start и /refresh: время прошлой проверки сайта (раздел 8.3а, решение 967), от него считается предел 10 минут. */
  last_run_at?: string;
  /** Уточнение кода отказа (формат статьи репозитория сайта: {"error": "format", "code": "format_dir"}). */
  detail?: string;
}

/** Тариф справочника (Issue #601): статей в месяц и срок; цен нет. */
export interface ServicePlan {
  id: string;
  title: string;
  articles_per_month: number;
  term_months: number;
  /** Цена в месяц в копейках (решение 945); null: не задана. */
  price_minor: number | null;
  active: boolean;
}

/** Условия тарифа с экрана: сервер сверяет их со справочником. */
export type SeenTerms = Pick<ServicePlan, "articles_per_month" | "term_months" | "price_minor">;

export type PackageKind = "paid" | "trial" | "free";

/** Тело назначения тарифа (решение 945): вид, цена (не передана: из тарифа), срок месяцами или датой, условия. */
export interface AssignPackageBody {
  plan_id: string;
  started_on: string;
  carry_over: boolean;
  kind?: PackageKind;
  price_minor?: number | null;
  months?: number;
  ends_on?: string;
  note?: string;
}

/** Строка истории изменений тарифа клиента (решение 945). */
export interface PackageEvent {
  id: string;
  action: "assign" | "replace" | "extend" | "end" | "suspend" | "resume" | "close" | "internal_on" | "internal_off" | "start";
  at: string;
  detail: { title?: string; kind?: PackageKind; awaits_first_article?: boolean; started_on?: string; ends_on?: string; price_minor?: number | null; paused_days?: number | null };
  reason: string | null;
  actor: string | null;
}

/** Месяц пакета услуги. Счетчики null у месяца, который еще не начался: это «нет данных», не ноль. */
export interface PackageMonth {
  n: number;
  from: string;
  to: string;
  state: "past" | "current" | "future";
  paid: number;
  /** null у месяца, который еще не начался: перенос зависит от прошлых месяцев и пока не известен. */
  carried_in: number | null;
  due: number | null;
  prepared: number | null;
  approved: number | null;
  published: number | null;
  shortfall: number | null;
  carried_out: number | null;
}

export interface PackageInfo {
  /** Только в ответе админа. */
  id?: string;
  title: string;
  articles_per_month: number;
  term_months: number;
  started_on: string;
  opening_balance: number;
  closed: boolean;
  closed_reason: string | null;
  /** Только в ответе админа. */
  plan_id?: string | null;
  closed_at?: string;
  /** Последний день обслуживания и вид пакета (решение 945). */
  ends_on?: string;
  kind?: PackageKind;
  /** Срок начнет первая статья на сайте; даты до нее условные, на экране их нет. */
  awaits_first_article?: boolean;
  /** Только в ответе тому, кто назначает тарифы. */
  price_minor?: number | null;
  note?: string | null;
}

export type PackageReason =
  | "waiting_client_approval"
  | "waiting_site_merge"
  | "publication_problem"
  | "approved_in_queue"
  | "no_articles_prepared"
  | "publishing_paused"
  | "publishing_paused_client"
  | "revision_requested"
  | "no_publish_target"
  | "tilda_setup_pending";

/** Пакет услуги клиента с учетом по месяцам (Issue #601, B14.5). package null: тариф еще не назначен. */
export interface PackageView {
  package: PackageInfo | null;
  ends_on: string | null;
  months: PackageMonth[];
  totals: { paid: number; opening_balance: number; obligation: number; published: number | null; published_in_term: number | null; remaining: number | null;
    /** Только в ответе админа: дни выхода статей с начала пакета, ГГГГ-ММ-ДД, по одному на статью. */
    published_days?: string[] } | null;
  after_term: { from: string; remaining_at_end: number; published_after: number; remaining: number } | null;
  pipeline: { waiting_client: number; revision: number; awaiting_site_merge: number; publish_problem: number; queued: number } | null;
  reasons: PackageReason[];
  /** Только в ответе админа: статей на сайте еще не было, срок нового платного тарифа начнет первая из них. */
  starts_with_article?: boolean;
  /** Только в ответе админа: прежние назначения и справочник. */
  previous: PackageInfo[];
  plans: ServicePlan[];
  /** Только в ответе админа (решение 945): внутренний проект и статус обслуживания. */
  client?: { internal: boolean; status: string | null; status_changed_at: string | null };
  /** После «Возобновить»: сколько дней обслуживание стояло. */
  paused_days?: number | null;
  /** Только в ответе админа (решение 945, п. 7): тариф из приглашения с началом «после активации» ждет кнопки. */
  pending_activation?: PendingActivation | null;
}
export interface PendingActivation {
  invite_id: string;
  plan_title: string | null;
  plan_active: boolean;
  kind: PackageKind;
  term_months: number | null;
  trial_days: number | null;
  price_minor: number | null;
  registered_at: string | null;
}

export interface PackageHistoryItem {
  title: string;
  url: string | null;
  published_at: string;
  package: string | null;
  month: number | null;
  after_term: boolean;
}

/** Набор тем стратегии и потолок статей в админке (Issue #452, docs/STRATEGY.md). */
/** Популярный запрос Яндекс Вебмастера (Issue #679): null у показателя = нет данных, не ноль. */
export interface WebmasterQueryRow {
  query: string;
  shows: number;
  clicks: number | null;
  position: number | null;
}

/** Формат файла статьи в репозитории сайта (docs/SITE-REPO.md, раздел 3). Проверяет сервер. */
export interface AdminRepoFormat {
  generator: string;
  dir: string;
  file: string;
  url: string;
  fields: Record<string, string>;
  date_format: string;
  static: Record<string, string | number | boolean>;
  body: string;
}

export interface AdminRepoAccess {
  /** none: доступа нет; no_format: доступ есть, формат не подтвержден; active: статьи выходят; needs_action: доступ сломан */
  status: "none" | "no_format" | "active" | "needs_action";
  reason: string | null;
  repo: string | null;
  checked_at: string | null;
  format: AdminRepoFormat | null;
  /** Сохраненное предложение, в том числе составленное из кабинета клиента (Issue #1020). stale: старше 7 дней. */
  proposal: (AdminRepoFormatSuggestion & { proposed_at: string | null; stale: boolean }) | null;
}

export interface AdminRepoFormatSuggestion {
  repo: string;
  format: AdminRepoFormat | null;
  /** коды предупреждений (тексты в admin/repoFormatModel.ts) */
  warnings: string[];
  evidence: {
    branch: string | null;
    dir: string | null;
    dirs: { dir: string; count: number }[];
    files: Record<string, number>;
    samples: number | null;
    unfilled_keys: string[];
    /** Признаки кода продукта по путям дерева (docker, migrations, server_code, infra; слабый many_workflows), SITE-REPO-ISOLATION, раздел 5. */
    product_signs: string[];
    /** null: адрес не проверялся (формат не предложен раньше) */
    url_confirmed: boolean | null;
    deploy_workflows: string[];
    /** прочитано файлов workflow и всего их в репозитории (читаем не больше 10) */
    workflows_read: number | null;
    workflows_total: number | null;
    any_branch_workflows: string[];
    /** Файлы сборки, запуск которых сервер не разобрал (предупреждение workflow_filter_unparsed). */
    unparsed_workflows: string[];
  };
}

/** Кандидат темы из запросов Яндекса (Issue #679, решение 980): запрос с показами и позицией рядом с границей топ-3 или первой страницы. */
export interface WebmasterCandidate {
  query: string;
  /** top3: позиция 4-6; page1: позиция 11-20 (по округленной средней). */
  band: "top3" | "page1";
  shows: number;
  /** null: у части запросов группы клики неизвестны («нет данных», не ноль). */
  clicks: number | null;
  /** Сколько запросов Яндекса сложено в эту тему. */
  queries: number;
  position: number;
}

export interface WebmasterCandidates {
  /** ok: отбор сделан (items может быть пуст); no_data: свежего снимка нет, причина в reason_text. */
  status: "ok" | "no_data";
  reason: string | null;
  reason_text: string | null;
  fetched_at: string | null;
  min_shows: number;
  max_words: number;
  /** Сколько тем берется на полосу и сколько всего (параметры сервера). */
  per_band: number;
  total: number;
  bands: { band: "top3" | "page1"; from: number; to: number; text: string }[];
  items: WebmasterCandidate[];
}

/** GET /api/admin/clients/{id}/webmaster-queries: снимок популярных запросов Яндекса по сайту клиента (только просмотр). */
export interface AdminWebmasterQueries {
  /** ok, empty (Яндекс ответил без запросов), error (сбор не удался, строки прежнего снимка с их датой), no_data (снимка нет). */
  status: "ok" | "empty" | "error" | "no_data";
  reason: string | null;
  reason_text: string | null;
  period_from: string | null;
  period_to: string | null;
  fetched_at: string | null;
  stale: boolean;
  total: number | null;
  dropped_pii: number;
  enabled: boolean;
  rows: WebmasterQueryRow[];
  candidates: WebmasterCandidates;
  /** Сколько фраз подготовлено автору тем в последний раз. Только общие фразы без данных клиента. */
  sent: { count: number; at: string } | null;
}

export interface AdminStrategyTopics {
  site: string | null;
  topic_set: { source: string; generator: string | null; count: number; imported_at: string | null; brief_sha: string } | null;
  month_articles: number | null;
  /** Откуда потолок (PR #825, З3): исключение из тарифа, тариф клиента (пакет услуги, Issue #601) или нет данных (нет тарифа). */
  month_articles_source: "override" | "package" | "none";
  /** Тариф клиента (открытый пакет): показывается и тогда, когда его перекрывает исключение или пакет еще не начался. */
  month_tariff: { title: string; articles_per_month: number; started_on: string; started: boolean } | null;
  /** Исключение из тарифа: число и обязательная причина. legacy: перенесено миграцией («задано вручную до тарифов»), действует, пока нет начавшегося тарифа; superseded: тариф начался, число не действует. */
  month_override: { articles: number; reason: string; set_at: string | null; legacy: boolean; superseded: boolean } | null;
  /** Полный sha256 текущего облачного брифа: набор должен нести это значение. */
  brief_sha: string;
  /** Темы последней версии, где решает человек, и индекс страниц сайта (Issue #624). */
  review: AdminStrategyReview;
  /** Шаги подготовки стратегии (PR #833): считает сервер, по порядку tariff, brief, site, topics, review, plan, ymyl. */
  steps: AdminStrategyStep[];
  /** Ключ текущего шага (первый неготовый) или null, если готово все. */
  current: string | null;
  /** Темы согласованного плана для генерации и категория. ymyl_source различает значение по умолчанию и явную отметку. ymyl_prev оставлено для совместимости со старым сервером. */
  plan_topics: { key: string; query: string; ymyl: string | null; ymyl_prev?: string | null; ymyl_source?: "default" | "explicit"; client_note?: string | null }[];
}

export interface AdminStrategyStep {
  key: string;
  title: string;
  done: boolean;
  state: "done" | "current" | "pending";
  /** Кто действует, пока шаг не готов: админ, клиент или система. */
  who: "admin" | "client" | "system" | null;
  text: string;
  /** Единственное действие админа на шаге: форма исключения, экран брифа, вход набора тем, решения по темам, ymyl. */
  action: "month_override" | "open_brief" | "topics_input" | "review" | "ymyl" | null;
  at: string | null;
}

export interface AdminStrategyReviewTopic {
  key: string;
  query: string;
  cluster: string;
  decision: StrategyDecision;
  rule_decision: StrategyDecision;
  decision_reason: string;
  nearest: { url: string | null; title: string | null } | null;
  review: { decision: "new" | "refuse"; reason: string | null; at: string | null } | null;
}

export interface AdminStrategyReview {
  version: number | null;
  stale: string[];
  topics: AdminStrategyReviewTopic[];
  pages: StrategyPageIndex | null;
}

/** Выгрузка согласованного плана стратегии во вход генерации (Issue #514, docs/STRATEGY.md, раздел 6б). */
export interface GenerationInputPreview {
  slug: string;
  /** Случайный slug: читаемое имя из адреса сайта, под которым выйдет архив (решение 825); иначе null. */
  slug_auto?: string | null;
  /** Причина, по которой выгрузить нельзя (код и текст с сервера), или null. */
  blocked: { code: string; message: string } | null;
  /** Категория для выгрузки и ее источник. Без отметки используется «нет». */
  topics: { key: string; slug: string; primary_query: string; decision: string; closest: string; demand: string; ymyl?: string | null; ymyl_source?: "default" | "explicit" }[];
  skipped: { key: string; query: string; reason: string }[];
  /** sha256 согласованного плана из просмотра: уходит в POST, другой план: 409 stale. */
  plan_sha: string;
  ymyl_values: string[];
  brief: { ready: boolean; approved: boolean };
  /** Страниц сайта в site-pages.tsv. */
  pages: number;
}

/** Вход треда набора тем (Issue #516, docs/CONTENT-GENERATION.md, раздел 2б): облачный бриф и свои страницы сайта, до плана. */
export interface TopicsInputPreview {
  slug: string;
  /** Случайный slug: читаемое имя из адреса сайта, которое выгрузка назначит сама (решение 825); иначе null. */
  slug_auto?: string | null;
  /** Причина, по которой выгрузить нельзя (код и текст с сервера), или null. */
  blocked: { code: string; message: string } | null;
  /** Полный sha256 облачного брифа: уходит в POST, другой бриф: 409 brief_stale. */
  brief: { ready: boolean; approved: boolean; full_sha: string; deletion_pending: boolean };
  /** Страниц сайта в site-pages.tsv. */
  pages: number;
}

export class ApiRequestError extends Error {
  constructor(
    public code: string,
    public status: number,
    public data: ApiErrorData = {},
  ) {
    super(code);
  }
}

/** Этап анализа бизнеса и сайта (GET /api/analysis, решение 958, app/echo_api/client_analysis.py). */
export const ANALYSIS_KEYS = ["site", "company", "pages", "tech", "demand", "sources", "competitors", "directions"] as const;
export type AnalysisKey = (typeof ANALYSIS_KEYS)[number];
export const ANALYSIS_STATES = ["done", "partial", "running", "queued", "waiting", "action", "failed", "off"] as const;
export type AnalysisStageState = (typeof ANALYSIS_STATES)[number];
export interface AnalysisStage {
  key: AnalysisKey;
  state: AnalysisStageState;
  /** Код причины (client_analysis.REASONS) или null у готового этапа. Незнакомый код экран показывает общими словами. */
  reason: string | null;
  at: string | null;
  /** Счетчики без значений клиента: pages, items, high, queries, topics, brief, candidates и т. п. */
  detail: Record<string, unknown>;
}
export interface AnalysisState {
  stages: AnalysisStage[];
  /** Сайты, которые нейросети называют в ответах на вопросы клиента (кандидаты в конкуренты, не проверены). */
  candidates: { host: string; answers: number }[];
}
