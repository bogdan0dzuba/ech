// Контракт API кабинета. Источник: docs/CABINET.md, раздел 4 (PR 74) и docs/ADMIN.md.
// Строки, помеченные «ПРЕДЛОЖЕНИЕ», в CABINET.md не описаны: форма ответа выбрана здесь,
// ее нужно подтвердить в PR с серверной частью (см. web/docs/CONTRACT.md).

export type PlatformRole = "client" | "admin" | "super_admin";
export type MembershipRole = "owner" | "member";

/** Статус подключения: не подключено, подключено, нужно действие, ошибка, отозвано. */
export type ConnectionStatus = "not_connected" | "connected" | "action_required" | "error" | "revoked";

export interface Connection {
  provider: "yandex";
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
}

export type ConnectionReason = "scopes_missing" | "refresh_rejected" | "no_refresh_token" | "api_rejected";

export type Engine = "wordpress" | "tilda" | "bitrix" | "other" | "unknown";

export interface Site {
  url: string;
  engine: Engine;
  metrika_counter_id: string | null;
  webmaster_host_id: string | null;
}

/**
 * GET /api/me. Форма как в серверном PR 82 (app/echo_api/api_routes.py): роли на верхнем уровне, сайт отдельным полем.
 * Клиент (src/api/client.ts) принимает и форму из PR 77 (роли внутри user и client) и приводит ее к этой.
 */
export interface Me {
  /**
   * yandex_login: null у пользователя, который вошел по почте и не привязал Яндекс ID.
   * email: null у пользователя, который вошел через Яндекс и не привязал почту.
   * yandex_linked: к аккаунту привязан Яндекс ID для входа.
   * has_password: у аккаунта задан пароль для входа по почте (старый ответ без поля = false).
   */
  user: { id: string; display_name: string; yandex_login: string | null; email: string | null; yandex_linked: boolean; has_password: boolean };
  client: { id: string; name: string; slug: string };
  platform_role: PlatformRole;
  /** Роль в клиенте: подключение, отключение и сайт меняет только owner. */
  membership_role: MembershipRole;
  connections: Connection[];
  /** null = сайт еще не указан. */
  site: Site | null;
}

export interface MetrikaCounter {
  id: string;
  name: string;
  /** Адрес сайта, на который поставлен счетчик. */
  site: string;
  /** Сервер отметил: совпадает с сайтом клиента. Необязательное поле. */
  suggested?: boolean;
}
export interface WebmasterHost {
  id: string;
  url: string;
  verified: boolean;
  /** Сервер отметил: совпадает с сайтом клиента. Необязательное поле. */
  suggested?: boolean;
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

export interface SiteInput {
  url: string;
  engine: Engine;
  metrika_counter_id: string | null;
  webmaster_host_id: string | null;
}

/** Движок по пробе сайта. unknown: признаков нет или они спорят. null: проверить не удалось (нет данных). */
export type ProbeEngine = "wordpress" | "tilda" | "bitrix" | "unknown" | null;
/**
 * Что проба нашла в коде главной страницы (POST и GET /api/site/probe, docs/CABINET.md, раздел 4).
 * found: номера найдены. not_in_html: в коде главной нет, но скрипты и теги-менеджеры проба не читает: это не «счетчика нет».
 * not_determined: тег-менеджер или страница прочитана не полностью. no_data: сайт проверить не удалось.
 */
export interface ProbeCounters {
  status: "found" | "not_in_html" | "not_determined" | "no_data";
  ids: string[];
}
export interface SiteProbe {
  url: string;
  checked_at: string | null;
  /** no_data: сайт недоступен, закрыт проверкой от ботов или ответил ошибкой; reason: причина простыми словами. */
  status: "ok" | "no_data";
  reason: string | null;
  engine: ProbeEngine;
  counters: ProbeCounters;
}

/** Поля брифа по docs/ARCHITECTURE.md, «Бриф клиента». Сохранение частями. */
export const BRIEF_FIELDS = [
  "company",
  "services",
  "price_note",
  "audience",
  "regions",
  "competitors",
  "tone",
  "banned_words",
  "facts",
  "goal",
  "contact_name",
  "contact_phone",
  "contact_email",
] as const;
export type BriefField = (typeof BRIEF_FIELDS)[number];
export type BriefData = Partial<Record<BriefField, string>>;
export interface Brief {
  data: BriefData;
  updated_at: string | null;
}

/** Статусы статьи: docs/ARCHITECTURE.md. */
export type ArticleStatus =
  | "draft"
  | "in_review"
  | "approved"
  | "scheduled"
  | "published"
  | "revision_requested"
  | "rejected"
  | "failed";

/** ПРЕДЛОЖЕНИЕ: в CABINET.md раздела про статьи нет. GET /api/articles. */
export interface ArticleSummary {
  id: string;
  slug: string;
  title: string;
  status: ArticleStatus;
  /** Планируемая или фактическая дата публикации (ISO), если есть. */
  publish_at: string | null;
  updated_at: string;
}
/** ПРЕДЛОЖЕНИЕ. GET /api/articles/{id}. Текст в простом виде: абзацы и заголовки, без HTML. */
export interface ArticleDetail extends ArticleSummary {
  meta_description: string;
  /** Блоки: h2, h3, p, ul. Текст без разметки, экранируется при показе. */
  blocks: { type: "h2" | "h3" | "p" | "ul"; text: string | string[] }[];
  /** Комментарий клиента к последней просьбе о правках. */
  client_comment: string | null;
}
export type ArticleDecision =
  | { decision: "approve" }
  | { decision: "request_revision"; comment: string }
  | { decision: "reject"; comment: string };

export interface ApiError {
  error: string;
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

/** GET /auth/methods: какие способы входа включены на сервере. */
export interface AuthMethods {
  yandex: boolean;
  email: boolean;
  /** Вход по почте и паролю. false или нет поля в ответе: формы пароля нет. */
  password: boolean;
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
}
/** Приглашение админа: права появятся при первом входе. Действует до expires_at (7 дней). */
export interface AdminInvite {
  id: string;
  login: string;
  created_at: string;
  expires_at: string;
}
/** GET /api/admin/admins. fresh_until: до какого времени (ISO) можно менять без повторного входа; null = нужен повторный вход. */
export interface AdminTeam {
  items: AdminUser[];
  invites: AdminInvite[];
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
  mode: SignupMode;
  mode_source: "interface" | "server";
  /** Сколько логинов разрешено в настройках сервера (их здесь не видно). */
  server_allowlist_count: number;
  allowlist: SignupAllowItem[];
  fresh_until: string | null;
}

/** Интерфейс, который реализуют и боевой клиент (fetch), и демо (mock). Экраны знают только его. */
export interface Api {
  /** POST /auth/yandex/start с согласием: возвращает адрес Яндекса, на который кабинет переводит браузер. */
  startLogin(): Promise<string>;
  /** GET /auth/methods. Ошибка сети: только Яндекс (форма почты не показывается). */
  authMethods(): Promise<AuthMethods>;
  /**
   * POST /auth/email/start с согласием: сервер отправляет код на почту и ставит cookie потока. Ответ одинаковый для нового и существующего адреса.
   * С password это регистрация с паролем или восстановление пароля: пароль задается после верного кода (422 weak_password).
   */
  startEmailLogin(email: string, password?: string): Promise<EmailCodeSent>;
  /** POST /auth/email/verify: код из письма, тот же браузер. После успеха сервер ставит cookie сессии. password_set: пароль задан этим входом. */
  verifyEmailLogin(code: string): Promise<{ password_set: boolean }>;
  /** POST /auth/password/login с согласием: вход по почте и паролю, сервер ставит cookie сессии. 401 bad_credentials: неверная пара или пароля нет. */
  passwordLogin(email: string, password: string): Promise<void>;
  /** POST /api/account/password: задать или сменить пароль. Другие сеансы закрываются, текущий остается. current нужен, если пароль уже есть. */
  setPassword(newPassword: string, currentPassword?: string): Promise<void>;
  /** POST /api/account/email/start: код на новую почту вошедшего пользователя. */
  startAccountEmail(email: string): Promise<EmailCodeSent>;
  /** POST /api/account/email/verify: merged=true, если аккаунты объединены. */
  verifyAccountEmail(code: string): Promise<{ merged: boolean }>;
  /** POST /api/account/yandex/link: адрес Яндекса, на который переводим браузер для привязки Яндекс ID. */
  linkYandex(): Promise<string>;
  me(): Promise<Me | null>;
  logout(): Promise<void>;
  /** POST /api/connections/yandex/start (только владелец): адрес Яндекса для подключения Метрики и Вебмастера. */
  startConnect(): Promise<string>;
  discover(): Promise<DiscoverResponse>;
  saveSite(input: SiteInput): Promise<Site>;
  /** POST /api/site/probe (только владелец): проверить сайт без его участия. Не чаще раза в 30 секунд (429 rate_limited). */
  probeSite(url: string): Promise<SiteProbe>;
  /** GET /api/site/probe: последняя проба или null, если сайт еще не проверяли. */
  getProbe(): Promise<SiteProbe | null>;
  revokeYandex(): Promise<void>;
  getBrief(): Promise<Brief>;
  saveBrief(patch: BriefData): Promise<Brief>;
  listArticles(): Promise<ArticleSummary[]>;
  getArticle(id: string): Promise<ArticleDetail>;
  decideArticle(id: string, d: ArticleDecision): Promise<ArticleDetail>;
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
  /** GET /api/admin/admins (только super_admin). */
  listAdmins(): Promise<AdminTeam>;
  /** POST /api/admin/admins: выдать права или пригласить. */
  grantAdmin(login: string): Promise<AdminGrantResult>;
  /** DELETE /api/admin/admins/{user_id}: снять права админа. */
  revokeAdmin(userId: string): Promise<void>;
  /** DELETE /api/admin/admin-invites/{invite_id}. */
  cancelAdminInvite(inviteId: string): Promise<void>;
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
  attempts_left?: number;
  retry_after?: number;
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
