import {
  ledgerQuery,
  normalizeDds,
  normalizeFinAccount,
  normalizeFinCategory,
  normalizeFinImport,
  normalizeFinImportPreview,
  normalizeIncome,
  normalizeLedgerPage,
  normalizeOverview,
} from "./ledger";
import { here, noteError, refusalIn } from "../lastError";
import { normalizeAiPlaces } from "./aiInsights";
import { normalizeAiPanel, normalizeAiProbe } from "./aiProbe";
import { normalizeWebmasterDetails } from "./webmasterDetails";
import { itemIdList, normalizeAdminCompanyProfile, normalizeCompanyChanges, normalizeCompanyConfirm, normalizeCompanyProfile, normalizeCompanySource } from "./companyProfile";
import {
  ANALYSIS_KEYS,
  ANALYSIS_STATES,
  ApiRequestError,
  BRIEF_FIELDS,
  BRIEF_RECIPIENTS,
  type AccessLink,
  type AnalysisKey,
  type AnalysisStage,
  type AnalysisStageState,
  type AnalysisState,
  type ApiErrorData,
  type CompanyConfirmBody,
  type CompanyDraftOp,
  type FinAccountInput,
  type FreshNumbers,
  type FreshSource,
  type FreshStatus,
  type FinAccountPatch,
  type FinCategoryInput,
  type FinCategoryPatch,
  type LabelInput,
  type LedgerFilters,
  type AdminBaseline,
  type AdminClientBaseline,
  type BaselineItem,
  type BaselineListState,
  type BaselineSource,
  type AdminGrantResult,
  type AdminInvite,
  type AdminInviteMailStatus,
  type ClientInvite,
  type ClientLogin,
  type ClientInviteInput,
  type ClientInviteList,
  type ClientInviteMailStatus,
  type ClientInviteStatus,
  type InviteStartMode,
  type PackageKind,
  type PendingActivation,
  type AdminTeam,
  type BrowserAccount,
  type PlatformRole,
  type AdminSection,
  type HealthSource,
  type HealthStatus,
  type TrafficAi,
  type TrafficAiRow,
  type TrafficLeads,
  type LeadGoalsList,
  type SiteHealth,
  type IndexStop,
  type SiteGroup,
  type SiteOff,
  type SiteService,
  type SiteServiceState,
  type SiteReport,
  type SiteReportChat,
  type ReportGroupLink,
  type ReportGroupState,
  type SiteConnection,
  type SiteSummary,
  type AiAnswerFlags,
  type AiRunRow,
  type AiQuestionAnswers,
  type AiBots,
  type AiBotsState,
  type AiResults,
  type OldText,
  type OldTextBlock,
  type OldTextPair,
  type SiteEditField,
  type SiteEditItem,
  type SiteEditProposal,
  type SiteEditState,
  type SiteEditStatus,
  type GoogleSiteAdd,
  type SiteSetup,
  type SiteSetupChannel,
  type SiteSetupOp,
  type SiteSetupStatus,
  type SitePlanState,
  type AdminStrategyReview,
  type AdminStrategyStep,
  type AdminStrategyTopics,
  type AdminRepoAccess,
  type AdminRepoFormat,
  type AdminRepoFormatSuggestion,
  type AdminWebmasterQueries,
  type WebmasterCandidate,
  type WebmasterCandidates,
  type PackageHistoryItem,
  type PackageInfo,
  type PackageReason,
  type AssignPackageBody,
  type PackageEvent,
  type PackageView,
  type ServicePlan,
  type PlanChannel,
  type PlanChannelState,
  type PlanStage,
  type StrategyPageIndex,
  type StrategyPlanItem,
  type StrategyPlanView,
  type StrategyReview,
  type GenerationInputPreview,
  type TopicsInputPreview,
  type StrategyDecision,
  type StrategyPriority,
  type StrategyState,
  type StrategyTopic,
  type OptimizationPlan,
  type PlanItem,
  type PlanCoverage,
  type PlanSource,
  type PlanPriority,
  type PlanRole,
  type AdminUser,
  type Api,
  type ArticleDecision,
  type WebmasterMethod,
  type GithubAppChoice,
  type GithubAppChoices,
  type RepoAccess,
  type RepoAccessCheck,
  type RepoFormatProposal,
  type PublishConnection,
  type ReleaseStop,
  type PublishConnectionCheck,
  type PublishHandoff,
  type RepoAccessInput,
  type TelegramAccess,
  type TelegramConfirm,
  type TelegramPending,
  type DzenCheck,
  type DzenSetup,
  type DzenSteps,
  type DzenAccess,
  type DzenAvatar, DzenFeed,
  type ThreadsAccess,
  type ThreadsAppState,
  type AiProbeLaunch,
  type VkAccess,
  type VkConnect,
  type WordPressAccess,
  type WordPressInput,
  type WordPressSection,
  type WordPressSectionChoice,
  type WebmasterStatus,
  type AuditConsent,
  type BlogInput,
  type BlogRecord,
  type BlogState,
  type BlogView,
  type AuditEntry,
  type AuditLead,
  type SiteAudit,
  type SiteBotState,
  type AuditLeadCounts,
  type AuditLeadPage,
  type AuditPage,
  type LeadContact,
  type LeadContactKind,
  type LeadMail,
  type LeadErase,
  type LeadEraseInput,
  type LeadStatus,
  type AuditQuery,
  type AuditValue,
  type AdminClient,
  type AdminClientCard,
  type AdminClientPlan,
  type ClientFactsNeed,
  type ClientProgress,
  type ClientProgressState,
  type ClientProgressWho,
  type AdminClientOwner,
  type AdminClientDup,
  type ClientContacts,
  type OwnerState,
  type ClientLoginMethod,
  type ClientSourceKey,
  type ClientSourceDetail,
  type ClientSourceState,
  type ClientCommerce,
  type ClientStage,
  type AdminClientList,
  type AdminAttention,
  type AdminAttentionFormat,
  type AdminOldPrices,
  type AdminAttentionArticle,
  type AdminBlogFile,
  type BlogFileKind,
  type BlogFileOutcome,
  type AdminAttentionPublication,
  type AttentionAction,
  type AttentionChannel,
  type ManualMark,
  type AttentionOutcome,
  type AttentionPublicationStatus,
  type AdminDeletion,
  type AdminDeletionList,
  type HoldProcess,
  type DeletionHold,
  type DeletionState,
  type DeletionStatus,
  type ClientPayment,
  type ClientStatus,
  type FinClientCard,
  type FinClientList,
  type BusinessSummary,
  type FinCommerce,
  type FinCommerceSummary,
  type FinanceStatus,
  type FinTx,
  type PaymentInput,
  type PaymentState,
  type PaymentStateKind,
  type Reconciliation,
  type PublishingState,
  type AiKey,
  type AiKeyCheck,
  type AiKeyInput,
  type AiKeyList,
  type AiKeyPatch,
  type ArticleDetail,
  type ChannelSignatures,
  type DraftRewriteState,
  type ArticleSummary, AutoAccept,
  type ManualState,
  type ManualText,
  type ArticleCard,
  type ArticleReading,
  type PublishedList,
  type PostResults,
  type PublishedResults,
  type AuditClaim,
  type AuditClaimCheck,
  type AuditReportDetail,
  type AuditReportSummary,
  type Brief,
  type BriefData,
  type BriefField,
  type BriefExports,
  type BriefPublic,
  type BriefRecipient,
  type DiscoverResponse,
  type AccountSession,
  type AuthMethods,
  type EmailCodeSent,
  type EmailLoginResult,
  type LoginMethods,
  type Me,
  type NotifyBot,
  type VkKeyState,
  type EngineState,
  type ImportSource,
  type PublisherGuard,
  type NotifyBotWebhook,
  type BankCode,
  type BankIncome,
  type BankPick,
  type TeamAlertChat,
  type TeamAlertCode,
  type NotifyChat,
  type NotifyChatPatch,
  type NotifyCode,
  type NotifyFrequency,
  type NotifyKind,
  type NotifyOverview,
  type AdminClientStall,
  type ClientAsks,
  type GoogleCheck,
  type IndexGate,
  type ClientsView,
  type TestTag,
  type MailNotify,
  type NotifyPurpose,
  type Project,
  type ProjectInput,
  type ProjectList,
  type Ga4Property,
  type GoogleCapabilities,
  type GoogleDiscoverResponse,
  type GoogleSiteInput,
  type GoogleService,
  type GoogleSource,
  type GscSite,
  type BlogPlace,
  type Site,
  type SiteInput,
  type SiteProbe,
  type SignupAllowItem,
  type SignupMode,
  type SignupSettings,
  type TotpSetup,
  type TotpState,
  type TotpVerifyResult,
  type MetricChange,
  type MonthChange,
  type MonthAiSystem,
  type MonthlyReport,
  type MonthSearchUpdate,
  type MonthlyReports,
  type WeeklyReport,
  type WeeklyReports,
  type WeeklySignalItem,
  type SearchSplit,
  type SearchSplitPart,
  type MonthSource,
  type MonthTopArticle,
  type MonthTrafficLine,
  type MetricDaySource,
  type MetricPeriod,
  type Insights,
  type HomeResults,
  type HomeDone,
  type HomeStatus,
  type InsightAction,
  type InsightChange,
  type AnalyticsPeriod,
  type ChartMarker,
  type ChartMarkers,
  type DateRange,
  type MetricBaseline,
  type MetricScope,
  type MetricScopeInfo,
  type MetricDay,
  type MetricPeriods,
  type MetricPoint,
  type MetricSeries,
  type MetricWindow,
  type TrafficLine,
  type TrafficSources,
  type ArticleAiItem,
  type ArticlesAi,
  type ArticlesContribution,
  type ContributionBlock,
  type PageGroup,
  type PageNumbers,
  type SitePageGroupSum,
  type SitePageRow,
  type SitePages,
  type PageCycle,
  type PageTaskKind,
  type PageTaskStatus,
  type PageEditApi,
  type PageEditItem,
  type PageEditPage,
  type PageEditState,
  type PageImprove,
  type PageLift,
  type LiftedPage,
  type ImproveNumbers,
  type ImproveStatus,
  type PageEditStatus,
  type SiteReach,
  type PageMergeApi,
  type PageMergeBatch,
  type PageMergeItem,
  type PageMergeState,
  type PageMergeStatus,
  type PageLinkOptions,
  type PageLinkPlace,
  type PageWatch,
  type SearchProblem,
} from "./types";
import type { StaffName } from "../admin/clientAddTypes";
import { emitLeftUnsaved, emitProjectChanged, emitProjectLost, emitUnauthorized } from "./events";
import { ACCOUNT_HEADER, emitAccountChanged, expectedAccount } from "./account";
import { CLIENT_HEADER, PROJECT_HEADER, SUPPORT_HEADER, activeProject, leftView, setActiveProject, tabView, type TabView } from "./project";

/** Сколько ждать /api/me на первом экране: пока его нет, видно только «Проверяем вход». */
export const ME_WAIT_MS = 15_000;

/** Переходим только на https-адрес Яндекса: ответ сервера не должен уводить клиента на чужой сайт. */
export function isYandexUrl(u: string): boolean {
  try {
    const x = new URL(u);
    return x.protocol === "https:" && /(^|\.)(yandex\.(ru|com)|ya\.ru)$/.test(x.hostname);
  } catch {
    return false;
  }
}

/** Адрес согласия Google: только https и accounts.google.com, как Яндекс выше: ответ сервера не должен уводить на чужой сайт. */
export function isGoogleUrl(u: string): boolean {
  try {
    const x = new URL(u);
    return x.protocol === "https:" && x.hostname === "accounts.google.com";
  } catch {
    return false;
  }
}

/** Адрес установки или входа GitHub: только https и github.com, как у Яндекса и Google выше. */
export function isGithubUrl(u: string): boolean {
  try {
    const x = new URL(u);
    return x.protocol === "https:" && x.hostname === "github.com";
  } catch {
    return false;
  }
}

const testTag = (v: unknown): TestTag | null => (v === "training" || v === "not_client" ? v : null);

/** Приводит ответ /api/me к типу Me: принимает форму PR 82 (роли сверху) и PR 77 (роли внутри user и client). */
export function normalizeProject(raw: unknown): Project | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.id !== "string" || r.id === "" || typeof r.name !== "string") return null;
  return {
    id: r.id,
    name: r.name,
    slug: str(r.slug),
    role: r.role === "team_viewer" ? "team_viewer" : r.role === "owner" ? "owner" : "member",
    ...(r.team_shared === true ? { team_shared: true } : {}),
    ...(r.role === "team_viewer" && str(r.lead) ? { lead: str(r.lead) } : {}),
    ...(r.team_shared === true && str(r.owner_name) ? { owner_name: str(r.owner_name) } : {}),
    ...(r.test === true ? { test: true, ...(testTag(r.test_tag) ? { test_tag: testTag(r.test_tag)! } : {}) } : {}),
    ...(r.archived === true ? { archived: true } : {}),
    ...(r.hidden === true ? { hidden: true } : {}),
    ...(r.internal === true ? { internal: true } : {}),
    site_url: strOrNull(r.site_url),
    current: r.current === true,
    ...(r.role === "owner" && r.has_package === true ? { has_package: true } : {}),
    ...((r.role === "member" && r.current === true && r.promotion === "paused") ||
      ((r.role === "owner" || (r.role === "team_viewer" && r.current === true)) && typeof r.promotion === "string" &&
        ["enabled", "finishing", "completed", "scheduled", "setup", "awaiting_payment", "paused"].includes(r.promotion))
      ? { promotion: r.promotion as Project["promotion"] } : {}),
  };
}

function projectOrFail(raw: unknown): Project {
  const p = normalizeProject(raw);
  if (!p) throw new ApiRequestError("bad_response", 502);
  return p;
}

export function normalizeProjectList(raw: unknown): ProjectList {
  const r = asObj(raw);
  const list = (Array.isArray(r.projects) ? r.projects : []).map(normalizeProject).filter((p): p is Project => p !== null);
  return { projects: list, current: str(r.current), limit: typeof r.limit === "number" && r.limit > 0 ? Math.floor(r.limit) : 10 };
}

const SITE_GROUPS: SiteGroup[] = ["act", "wait", "run", "stopped"];
const DZEN_ASKS = ["dzen_tag", "dzen_ready", "dzen_down"] as const;
const CONNECTION_NOTES = ["no_visits", "stale", "silent", ...DZEN_ASKS] as const;
const SERVICE_STATES: SiteServiceState[] = ["on", "wait", "act", "off", "unknown"];

const INDEX_WHY: IndexStop["why"][] = ["share", "recent", "both", "low", "unchecked", "stale", "no_data"];

/** Почему держит Google (next.index). Незнакомая причина: поля нет, экран говорит общими словами. */
function indexStop(raw: unknown): IndexStop | null {
  const o = asObj(raw ?? {}), why = INDEX_WHY.find((w) => w === o.why);
  return why ? { why, checking: o.checking === true, needs_google: o.needs_google === true, starts_itself: o.starts_itself === true, next_check: str(o.next_check) || null, then_merge: o.then_merge === true } : null;
}

/** Сводка по сайтам. Незнакомое состояние сервиса это «нет данных», строка без известной группы не показывается. */
export function normalizeSites(raw: unknown): SiteSummary[] {
  const rows = asObj(raw).sites;
  if (!Array.isArray(rows)) throw new ApiRequestError("bad_response", 502);
  const count = (v: unknown) => (typeof v === "number" && v > 0 ? Math.floor(v) : 0);
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  return rows.flatMap((row) => {
    const r = asObj(row), next = asObj(r.next), services = asObj(r.services), articles = asObj(r.articles);
    const report = r.report ? asObj(r.report) : null;
    const plan = asObj(r.package ?? {}), visits = asObj(r.visits ?? {}), days = num(plan.days_left), seen = num(visits.count);
    const group = SITE_GROUPS.find((g) => g === r.group), index = indexStop(next.index);
    if (!group || !str(r.id)) return [];
    const state = (key: SiteService) => SERVICE_STATES.find((s) => s === services[key]) ?? "unknown";
    return [{
      id: str(r.id), group,
      next: { code: str(next.code), who: str(next.who), reason: str(next.reason) || null, count: count(next.count) || null, date: str(next.date) || null, ...(index ? { index } : {}) },
      package: str(plan.title) && str(plan.ends_on) && days !== null
        ? { title: str(plan.title), kind: plan.kind === "trial" || plan.kind === "free" ? plan.kind : "paid", started_on: str(plan.started_on), ends_on: str(plan.ends_on), days_left: days, renew: plan.renew === true, ...(plan.awaits_first_article === true ? { awaits_first_article: true } : {}) }
        : null,
      visits: seen !== null && str(visits.week_start) ? { week_start: str(visits.week_start), count: seen, before: num(visits.before), pct: num(visits.pct) } : null,
      services: { yandex: state("yandex"), google: state("google"), site: state("site"), telegram: state("telegram"), vk: state("vk"),
        threads: services.threads === undefined ? "off" : state("threads") },
      report: report && { auto: report.auto === true, sent_at: strOrNull(report.sent_at), problem: report.problem === "failed" || report.problem === "unknown" ? report.problem : null },
      articles: { published: count(articles.published), in_review: count(articles.in_review) },
      ...(Array.isArray(r.gaps) ? { gaps: r.gaps.map(asObj).filter((g) => str(g.code)).map((g) => ({ code: str(g.code), who: str(g.who), count: count(g.count) || null })) } : {}),
    }];
  });
}

const CONNECTION_KEYS: SiteConnection["key"][] = ["metrika", "webmaster", "gsc", "ga4", "site", "telegram", "vk", "threads", "dzen", "notify"];

export function normalizeSiteConnections(raw: unknown): SiteConnection[] {
  const rows = asObj(raw).items;
  if (!Array.isArray(rows)) throw new ApiRequestError("bad_response", 502);
  return rows.flatMap((row) => {
    const r = asObj(row), key = CONNECTION_KEYS.find((k) => k === r.key);
    return key ? [{
      key, state: SERVICE_STATES.find((s) => s === r.state) ?? "unknown", name: strOrNull(r.name), kind: strOrNull(r.kind),
      checked_at: strOrNull(r.checked_at), checked: r.checked === "data" || r.checked === "access" ? r.checked : null,
      note: CONNECTION_NOTES.find((n) => n === r.note) ?? null, optional: r.optional === true,
      url: httpUrl(r.url), autopost: typeof r.autopost === "boolean" ? r.autopost : null,
    }] : [];
  });
}

export function normalizeSiteReport(raw: unknown): SiteReport {
  const r = asObj(raw), week = strOrNull(r.week_start), next = r.expected ? asObj(r.expected) : {};
  const from = strOrNull(next.week_start), to = strOrNull(next.week_end), ready = strOrNull(next.ready_on);
  return {
    week_start: week, week_end: strOrNull(r.week_end), waiting: strOrNull(r.waiting),
    expected: from && to && ready ? { week_start: from, week_end: to, ready_on: ready, first: next.first === true } : null,
    bot: r.bot === true,
    lines: week ? stringList(r.lines) : [],
    chats: (Array.isArray(r.chats) ? r.chats : []).map((row) => {
      const c = asObj(row);
      return {
        id: reqId(c.id), title: strOrNull(c.title), weekly: c.weekly === true, monthly: c.monthly === true, thread_id: intOrNull(c.thread_id),
        url: typeof c.url === "string" && c.url.startsWith("https://t.me/c/") ? c.url : null, sent: strOrNull(c.sent),
        type: (CHAT_TYPES as readonly string[]).includes(c.type as string) ? (c.type as SiteReportChat["type"]) : "private",
        state: c.state === "active" || c.state === "paused" || c.state === "stopped" ? c.state : "blocked",
      };
    }),
  };
}

/** Ссылка ведет только в Telegram: другую не открываем. */
export function normalizeReportGroupLink(raw: unknown): ReportGroupLink {
  const r = asObj(raw), link = strOrNull(r.link), expires = strOrNull(r.expires_at);
  if (!link || !link.startsWith("https://t.me/") || !expires || Number.isNaN(Date.parse(expires))) throw new ApiRequestError("bad_response", 502);
  return { id: reqId(r.id), link, expires_at: expires };
}

export function normalizeReportGroupState(raw: unknown): ReportGroupState {
  const r = asObj(raw), c = r.chat ? asObj(r.chat) : null;
  return {
    state: r.state === "connected" || r.state === "refused" || r.state === "expired" ? r.state : "waiting",
    chat: c && { title: strOrNull(c.title), type: (CHAT_TYPES as readonly string[]).includes(c.type as string) ? (c.type as SiteReportChat["type"]) : "group" },
  };
}

/** Отметка «сайт отключен»: только объект с датой; иначе сайт считается работающим (решение 917). */
export function normalizeSiteOff(raw: unknown): SiteOff {
  const r = raw as { at?: unknown } | null | undefined;
  return r && typeof r === "object" && typeof r.at === "string" && r.at !== "" ? { at: r.at } : null;
}

export function normalizeMe(raw: unknown): Me {
  const r = raw as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  // Нет клиента: пространство не создано, выдумывать пустого клиента нельзя.
  if (!r || typeof r.client !== "object" || r.client === null) throw new ApiRequestError("no_client", 403);
  const { platform_role: userRole, ...rawUser } = (r.user ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  // Старый ответ без email и yandex_linked: вход был только через Яндекс.
  const yandexLogin = typeof rawUser.yandex_login === "string" && rawUser.yandex_login !== "" ? rawUser.yandex_login : null;
  const user = {
    ...rawUser,
    yandex_login: yandexLogin,
    email: typeof rawUser.email === "string" && rawUser.email !== "" ? rawUser.email : null,
    yandex_linked: typeof rawUser.yandex_linked === "boolean" ? rawUser.yandex_linked : yandexLogin !== null,
    yandex_email: typeof rawUser.yandex_email === "string" && rawUser.yandex_email.includes("@") ? rawUser.yandex_email : null,
  };
  const { role: clientRole, ...client } = (r.client ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  return {
    user: user as Me["user"],
    // site_off только у отключенного сайта: работающий сайт дает прежнюю форму клиента без поля
    client: (({ site_off: rawOff, ...rest }) => {
      const off = normalizeSiteOff(rawOff);
      return off ? { ...rest, site_off: off } : rest;
    })(client) as Me["client"],
    // Нет списка (старый сервер) или режим «поддержка»: один проект, переключатель не показывается.
    projects: (Array.isArray(r.projects) ? r.projects : []).map(normalizeProject).filter((p): p is Project => p !== null),
    platform_role: (r.platform_role ?? userRole ?? "client") as Me["platform_role"],
    // Нет данных о роли = не владелец: лишних кнопок не показываем, решает все равно сервер.
    membership_role: (r.membership_role ?? clientRole ?? "member") as Me["membership_role"],
    ...(typeof r.decides === "boolean" ? { decides: r.decides } : {}),
    connections: Array.isArray(r.connections) ? (r.connections as Me["connections"]) : [],
    site: (r.site ?? null) as Me["site"],
    // Только явное true: нет поля или иное значение = кнопку Google не показываем.
    google_available: r.google_available === true,
    google_site_add: r.google_site_add === true,
    // Нет поля или не список: оставляем undefined, экран считает «предлагаются оба» (старый сервер). Незнакомые названия отбрасываем.
    google_offered: Array.isArray(r.google_offered) ? r.google_offered.filter((x: unknown): x is GoogleService => x === "gsc" || x === "ga4") : undefined,
    // Нет объекта: undefined (это «нет данных», а не «ничего не выдано»). Поле есть: только явное true считаем правом.
    google_capabilities: normalizeGoogleCapabilities(r.google_capabilities),
    // Нет поля или не список = разделов нет. Для super_admin ничего не придумываем: меню решает роль.
    admin_sections: stringList(r.admin_sections),
    start_page: typeof r.start_page === "string" ? r.start_page : null,
    support: r.support && typeof r.support === "object" && typeof r.support.expires_at === "string" ? { expires_at: r.support.expires_at } : null,
    ...(r.view_only === true ? { view_only: true } : {}),
    // Незнакомое значение не превращаем в «ok»: экран спросит код, а решение все равно у сервера.
    admin_mfa: r.admin_mfa === "off" || r.admin_mfa === "verify" || r.admin_mfa === "ok" ? r.admin_mfa : r.admin_mfa == null ? null : "verify",
  };
}

function normalizeGoogleCapabilities(raw: unknown): GoogleCapabilities | undefined {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return undefined;
  const r = raw as Record<string, unknown>;
  return { gsc_read: r.gsc_read === true, ga4_read: r.ga4_read === true, gsc_write: r.gsc_write === true, site_verify: r.site_verify === true, ga4_edit: r.ga4_edit === true };
}

/** Один сервис в ответе Google: неизвестный статус или не список = сбой ответа (код bad_response), а не «нет данных». */
function normalizeGoogleSource<T>(raw: unknown, item: (x: unknown) => T | null): GoogleSource<T> {
  const r: Record<string, unknown> = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  if (r.status === "not_granted") return { status: "not_granted", items: [] };
  if (r.status === "not_offered") return { status: "not_offered", items: [] };
  if (r.status === "error") return { status: "error", error: typeof r.error === "string" && r.error !== "" ? r.error : "unavailable", items: [] };
  if ((r.status === "ok" || r.status === "none") && Array.isArray(r.items)) {
    const items = r.items.map(item).filter((x): x is T => x !== null);
    // Пришли записи, но ни одну не разобрали: это сбой ответа, а не «ничего нет».
    if (items.length === 0 && r.items.length > 0) return { status: "error", error: "bad_response", items: [] };
    return items.length > 0 ? { status: "ok", items } : { status: "none", items: [] };
  }
  return { status: "error", error: "bad_response", items: [] };
}
const optBool = (v: unknown): boolean | undefined => (typeof v === "boolean" ? v : undefined);
/** `fits` GA4: true, false или null («проверить не удалось»); нет поля или мусор: undefined (ответ старого сервера). */
const optFits = (v: unknown): boolean | null | undefined => (v === null ? null : optBool(v));
/** Проект этого же аккаунта, где ресурс уже подключен: только название, без остального. Нет поля: undefined, нет проекта: null. */
function otherProject(v: unknown): { name: string } | null | undefined {
  if (v === undefined) return undefined;
  if (!v || typeof v !== "object") return null;
  const name = (v as Record<string, unknown>).name;
  return typeof name === "string" && name !== "" ? { name } : null;
}
function gscSite(raw: unknown): GscSite | null {
  const r = asObj(raw);
  if (typeof r.site_url !== "string" || r.site_url === "") return null;
  return { site_url: r.site_url, permission: strOrNull(r.permission), verified: r.verified === true, suggested: optBool(r.suggested), fits: optBool(r.fits), part: optBool(r.part), selected: optBool(r.selected) };
}
function ga4Property(raw: unknown): Ga4Property | null {
  const r = asObj(raw);
  // Номер ресурса GA4 в JSON бывает и числом.
  const pid = typeof r.property_id === "number" && Number.isSafeInteger(r.property_id) ? String(r.property_id) : r.property_id;
  if (typeof pid !== "string" || pid === "") return null;
  const streams = Array.isArray(r.streams)
    ? r.streams.map((x) => asObj(x)).map((x) => ({ measurement_id: strOrNull(x.measurement_id), uri: typeof x.uri === "string" ? x.uri : "" }))
    : null;
  return { property_id: pid, name: typeof r.name === "string" ? r.name : "", account: typeof r.account === "string" ? r.account : "", streams, suggested: optBool(r.suggested), fits: optFits(r.fits), on_site: optFits(r.on_site), in_other_project: otherProject(r.in_other_project), selected: optBool(r.selected) };
}
/** POST /api/connections/google/discover к типу экрана: каждый сервис отвечает отдельно, сбой одного не прячет другой. */
export function normalizeGoogleDiscover(raw: unknown): GoogleDiscoverResponse {
  const r = asObj(raw);
  return { search_console: normalizeGoogleSource(r.search_console, gscSite), analytics: normalizeGoogleSource(r.analytics, ga4Property) };
}

export function normalizeTotpState(raw: unknown): TotpState {
  const r = asObj(raw);
  const left = typeof r.recovery_left === "number" && Number.isFinite(r.recovery_left) && r.recovery_left >= 0 ? Math.floor(r.recovery_left) : 0;
  return {
    enrolled: r.enrolled === true,
    session_verified: r.session_verified === true,
    fresh_until: strOrNull(r.fresh_until),
    setup_allowed: r.setup_allowed === true,
    confirmed_at: strOrNull(r.confirmed_at),
    recovery_left: left,
    locked_until: strOrNull(r.locked_until),
    blocked: r.blocked === true,
  };
}
/** Секрет показывается человеку для ручного ввода, QR рисуется картинкой (img: скрипты внутри SVG не выполняются). */
export function normalizeTotpSetup(raw: unknown): TotpSetup {
  const r = asObj(raw);
  if (typeof r.secret !== "string" || !/^[A-Z2-7]{16,64}$/.test(r.secret)) throw new ApiRequestError("bad_response", 502);
  if (typeof r.otpauth_uri !== "string" || !r.otpauth_uri.startsWith("otpauth://totp/")) throw new ApiRequestError("bad_response", 502);
  const svg = typeof r.qr_svg === "string" && r.qr_svg.startsWith("<svg") ? r.qr_svg : "";
  return { secret: r.secret, otpauth_uri: r.otpauth_uri, qr_svg: svg, expires_in: posInt(r.expires_in, 900) };
}
export function normalizeRecoveryCodes(raw: unknown): string[] {
  const r = asObj(raw);
  const codes = stringList(r.recovery_codes);
  if (!codes.length) throw new ApiRequestError("bad_response", 502);
  return codes;
}
export function normalizeTotpVerify(raw: unknown): TotpVerifyResult {
  const r = asObj(raw);
  const left = typeof r.recovery_left === "number" && Number.isFinite(r.recovery_left) && r.recovery_left >= 0 ? Math.floor(r.recovery_left) : 0;
  return { method: r.method === "recovery" ? "recovery" : "totp", fresh_until: strOrNull(r.fresh_until), recovery_left: left };
}

const str = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);
const strOrNull = (v: unknown): string | null => (typeof v === "string" ? v : null);
const stringList = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/**
 * Приводит запись ключа ИИ к типу AiKey. Копирует только известные поля: даже если сервер по ошибке пришлет
 * сам ключ, до экрана он не дойдет. Нет данных = null, не ноль.
 */
export function normalizeAiKey(raw: unknown): AiKey {
  const r = raw as Record<string, unknown> | null;
  if (!r || typeof r !== "object" || (typeof r.id !== "string" && typeof r.id !== "number")) throw new ApiRequestError("bad_response", 502);
  const status = r.status === "ok" || r.status === "failed" || r.status === "unverified" ? r.status : "unchecked";
  const count = typeof r.models_count === "number" && Number.isFinite(r.models_count) && r.models_count >= 0 ? r.models_count : null;
  return {
    id: String(r.id),
    name: str(r.name),
    base_url: str(r.base_url),
    model: str(r.model),
    key_hint: str(r.key_hint),
    is_primary: r.is_primary === true,
    status,
    check_error: strOrNull(r.check_error),
    checked_at: strOrNull(r.checked_at),
    models_count: count,
    model_found: typeof r.model_found === "boolean" ? r.model_found : null,
    updated_at: str(r.updated_at),
    updated_by: strOrNull(r.updated_by),
  };
}

export function normalizeAiKeyList(raw: unknown): AiKeyList {
  const r = raw as Record<string, unknown> | null;
  if (!r || typeof r !== "object" || !Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return { items: r.items.map(normalizeAiKey), fresh_until: strOrNull(r.fresh_until) };
}

export function normalizeAiKeyCheck(raw: unknown): AiKeyCheck {
  const r = raw as Record<string, unknown> | null;
  if (!r || typeof r !== "object") throw new ApiRequestError("bad_response", 502);
  const models = Array.isArray(r.models) ? r.models.filter((m): m is string => typeof m === "string" && m !== "").slice(0, 300) : [];
  return { item: normalizeAiKey(r.item), models };
}

const posInt = (v: unknown, fallback: number): number => (typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : fallback);
const strOrNullField = (v: unknown): string | null => (typeof v === "string" ? v : null);
function normalizeLoginMethods(raw: unknown): LoginMethods {
  const r = asObj(raw);
  const o = (v: unknown) => (v && typeof v === "object" ? (v as Record<string, unknown>) : {});
  const ya = o(r.yandex), em = o(r.email), pw = o(r.password), av = o(r.available), un = o(r.can_unlink);
  return {
    yandex: { linked: ya.linked === true, login: strOrNullField(ya.login) },
    email: { address: strOrNullField(em.address) },
    password: { set: pw.set === true, set_at: strOrNullField(pw.set_at) },
    available: { email: av.email === true, password: av.password === true },
    password_needs_totp: r.password_needs_totp === true,
    fresh_until: strOrNullField(r.fresh_until),
    can_unlink: { yandex: un.yandex === true, email: un.email === true },
  };
}
function normalizeSessions(raw: unknown): AccountSession[] {
  const list = asObj(raw).sessions;
  if (!Array.isArray(list)) throw new ApiRequestError("bad_response", 502);
  return list
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && typeof (x as Record<string, unknown>).id === "string")
    .map((x) => ({
      id: x.id as string,
      current: x.current === true,
      method: strOrNullField(x.method),
      device: strOrNullField(x.device),
      created_at: strOrNullField(x.created_at),
      last_seen_at: strOrNullField(x.last_seen_at),
    }));
}
const endedCount = (raw: unknown) => ({ sessions_ended: posInt((raw as Record<string, unknown> | null)?.sessions_ended, 0) });

function normalizeCodeSent(raw: unknown): EmailCodeSent {
  const r = (raw ?? {}) as Record<string, unknown>;
  return { resend_after: posInt(r.resend_after, 60), expires_in: posInt(r.expires_in, 900) };
}
const asObj = (raw: unknown): Record<string, unknown> => {
  if (!raw || typeof raw !== "object") throw new ApiRequestError("bad_response", 502);
  return raw as Record<string, unknown>;
};
const reqId = (v: unknown): string => {
  if (typeof v !== "string" && typeof v !== "number") throw new ApiRequestError("bad_response", 502);
  return String(v);
};

export function normalizeBriefPublic(raw: unknown): BriefPublic {
  const r = asObj(raw);
  if (typeof r.text !== "string" || typeof r.sha !== "string" || typeof r.full_sha !== "string") throw new ApiRequestError("bad_response", 502);
  const known = (v: unknown): v is BriefField => typeof v === "string" && (BRIEF_FIELDS as readonly string[]).includes(v);
  return {
    text: r.text,
    sha: r.sha,
    full_sha: r.full_sha,
    findings: Array.isArray(r.findings)
      ? r.findings.flatMap((f) => {
          const o = f && typeof f === "object" ? (f as Record<string, unknown>) : {};
          return known(o.field) ? [{ field: o.field, kind: str(o.kind) }] : [];
        })
      : [],
    missing: Array.isArray(r.missing) ? r.missing.filter(known) : [],
    ready: r.ready === true,
    approved: r.approved === true,
    approved_at: strOrNull(r.approved_at),
    exported_sha: strOrNull(r.exported_sha),
    exported_at: strOrNull(r.exported_at),
    deletion_pending: r.deletion_pending === true, // только строгое true; нет данных не открывает выгрузку, сервер все равно ответит 409
    schema_version: typeof r.schema_version === "number" ? r.schema_version : null,
    path: typeof r.path === "string" && /^content\/[a-z0-9][a-z0-9-]*\/brief-public\.md$/.test(r.path) ? r.path : null,
  };
}

const isRecipient = (v: unknown): v is BriefRecipient => typeof v === "string" && (BRIEF_RECIPIENTS as readonly string[]).includes(v);

export function normalizeBriefExports(raw: unknown): BriefExports {
  const r = asObj(raw);
  const known = (v: unknown): v is BriefField => typeof v === "string" && (BRIEF_FIELDS as readonly string[]).includes(v);
  return {
    can_mark: r.can_mark === true,
    schema_version: countOr0(r.schema_version),
    recipients: Array.isArray(r.recipients)
      ? r.recipients.flatMap((x) => {
          const o = asObj(x);
          return isRecipient(o.id) ? [{ id: o.id, label: str(o.label) }] : [];
        })
      : [],
    outstanding: countOr0(r.outstanding),
    items: Array.isArray(r.items)
      ? r.items.flatMap((x) => {
          const o = asObj(x);
          if (!isRecipient(o.recipient) || typeof o.id !== "string") return [];
          return [{
            id: o.id,
            sha: str(o.sha),
            schema_version: countOr0(o.schema_version),
            fields: Array.isArray(o.fields) ? o.fields.filter(known) : [],
            recipient: o.recipient,
            recipient_label: str(o.recipient_label),
            path: str(o.path),
            approved_at: strOrNull(o.approved_at),
            exported_at: str(o.exported_at),
            copy_deleted_at: strOrNull(o.copy_deleted_at),
          }];
        })
      : [],
  };
}

export function normalizeAdminUser(raw: unknown): AdminUser {
  const r = asObj(raw);
  return {
    id: reqId(r.id),
    login: str(r.login),
    display_name: str(r.display_name),
    platform_role: r.platform_role === "super_admin" ? "super_admin" : "admin",
    last_login_at: strOrNull(r.last_login_at),
    is_me: r.is_me === true,
    disabled: r.disabled === true,
    totp: r.totp === true,
    sections: stringList(r.sections),
    projects: Array.isArray(r.projects) ? r.projects.map((x) => { const p = asObj(x); return { id: reqId(p.id), name: str(p.name), url: str(p.url) }; }) : [],
  };
}
export function normalizeAdminSection(raw: unknown): AdminSection | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.key !== "string" || !r.key) return null;
  return { key: r.key, label: str(r.label, r.key), hint: str(r.hint), default_for_admin: r.default_for_admin === true, grantable: r.grantable === true };
}
export function normalizeAdminInvite(raw: unknown): AdminInvite {
  const r = asObj(raw);
  const known: AdminInviteMailStatus[] = ["accepted", "unknown", "rejected", "disabled", "rate_limited", "no_email", "inactive", "not_recorded"];
  const status = known.find((x) => x === r.mail_status) ?? "not_recorded";
  return { id: reqId(r.id), login: str(r.login), created_at: str(r.created_at), expires_at: str(r.expires_at), mail_status: status };
}
const CLIENT_INVITE_STATUSES: ClientInviteStatus[] = ["invited", "expired", "registered"];
const INVITE_START_MODES: InviteStartMode[] = ["signup", "admin", "date"];
const CLIENT_INVITE_MAIL: ClientInviteMailStatus[] = ["accepted", "unknown", "rejected", "disabled", "rate_limited", "inactive"];
export function normalizeClientInvite(raw: unknown): ClientInvite {
  const r = asObj(raw);
  const status = CLIENT_INVITE_STATUSES.find((x) => x === r.status);
  if (!status || typeof r.email !== "string") throw new ApiRequestError("bad_response", 502);
  const count = typeof r.mail_count === "number" && Number.isFinite(r.mail_count) && r.mail_count > 0 ? Math.floor(r.mail_count) : 0;
  return {
    id: reqId(r.id),
    email: r.email,
    company: strOrNull(r.company),
    site_url: strOrNull(r.site_url),
    plan_title: strOrNull(r.plan_title),
    contact_name: strOrNull(r.contact_name),
    contact_phone: strOrNull(r.contact_phone),
    note: strOrNull(r.note),
    kind: PACKAGE_KINDS.find((k) => k === r.kind) ?? null,
    ...("price_minor" in r ? { price_minor: posIntOrNull(r.price_minor) } : {}),
    term_months: posIntOrNull(r.term_months),
    trial_days: posIntOrNull(r.trial_days),
    start_mode: INVITE_START_MODES.find((m) => m === r.start_mode) ?? null,
    start_on: strOrNull(r.start_on),
    package_applied_at: strOrNull(r.package_applied_at),
    status,
    created_at: str(r.created_at),
    created_by: strOrNull(r.created_by),
    expires_at: str(r.expires_at),
    registered_at: strOrNull(r.registered_at),
    client_id: strOrNull(r.client_id),
    client_name: strOrNull(r.client_name),
    stage: r.stage === "ready" ? "ready" : CLIENT_STAGES.find((x) => x === r.stage) ?? null,
    mail_status: CLIENT_INVITE_MAIL.find((x) => x === r.mail_status) ?? null,
    mail_sent_at: strOrNull(r.mail_sent_at),
    mail_count: count,
    can_resend: r.can_resend === true,
    ...(r.needs_payment_link === true ? { needs_payment_link: true } : {}),
    resend_after: strOrNull(r.resend_after),
  };
}
function preparedClient(raw: unknown) {
  const r = asObj(raw);
  return { id: reqId(r.id), name: str(r.name), slug: str(r.slug) };
}
export function normalizeClientInviteList(raw: unknown): ClientInviteList {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  const plans = Array.isArray(r.plans)
    ? r.plans.flatMap((x) => {
        const p = asObj(x);
        if (typeof p.id !== "string" || typeof p.title !== "string") return [];
        return [{ id: p.id, title: p.title, articles_per_month: typeof p.articles_per_month === "number" ? p.articles_per_month : 0, term_months: typeof p.term_months === "number" ? p.term_months : 0, price_minor: posIntOrNull(p.price_minor) }];
      })
    : [];
  return {
    items: r.items.map(normalizeClientInvite),
    can_set_plan: r.can_set_plan === true,
    plans,
    ttl_days: typeof r.ttl_days === "number" && r.ttl_days > 0 ? Math.floor(r.ttl_days) : 14,
    fresh_until: strOrNull(r.fresh_until),
    signup_closed: r.signup_closed === true,
    ...(r.paid_only === true ? { paid_only: true, prepared: Array.isArray(r.prepared) ? r.prepared.map(preparedClient) : [] } : {}),
  };
}
export function normalizeAdminTeam(raw: unknown): AdminTeam {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return {
    items: r.items.map(normalizeAdminUser),
    invites: Array.isArray(r.invites) ? r.invites.map(normalizeAdminInvite) : [],
    catalog: Array.isArray(r.catalog) ? r.catalog.map(normalizeAdminSection).filter((x): x is AdminSection => x !== null) : [],
    fresh_until: strOrNull(r.fresh_until),
  };
}
export function normalizeAdminGrant(raw: unknown): AdminGrantResult {
  const r = asObj(raw);
  if (r.result === "granted") return { result: "granted", item: normalizeAdminUser(r.item) };
  if (r.result === "invited") return { result: "invited", invite: normalizeAdminInvite(r.invite) };
  throw new ApiRequestError("bad_response", 502);
}
export function normalizeSignupItem(raw: unknown): SignupAllowItem {
  const r = asObj(raw);
  return { id: reqId(r.id), login: str(r.login), created_at: str(r.created_at), used_at: strOrNull(r.used_at) };
}
export function normalizeSignup(raw: unknown): SignupSettings {
  const r = asObj(raw);
  if (r.mode !== "closed" && r.mode !== "allowlist" && r.mode !== "open") throw new ApiRequestError("bad_response", 502);
  const count = typeof r.server_allowlist_count === "number" && Number.isFinite(r.server_allowlist_count) && r.server_allowlist_count > 0 ? Math.floor(r.server_allowlist_count) : 0;
  return {
    mode: r.mode as SignupMode,
    ...(r.paid_only === true ? { paid_only: true } : {}),
    mode_source: r.mode_source === "server" ? "server" : "interface",
    server_allowlist_count: count,
    allowlist: Array.isArray(r.allowlist) ? r.allowlist.map(normalizeSignupItem) : [],
    fresh_until: strOrNull(r.fresh_until),
  };
}

const WM_STATES = ["not_started", "checking", "verified", "failed", "yandex_error"] as const;
export function normalizeWebmaster(raw: unknown): WebmasterStatus {
  const r = asObj(raw);
  const ins = r.instructions && typeof r.instructions === "object" ? (r.instructions as Record<string, Record<string, unknown>>) : null;
  const pick = (o: Record<string, unknown> | undefined, keys: string[]) => (o ? Object.fromEntries(keys.map((k) => [k, str(o[k])])) : undefined);
  return {
    site: strOrNull(r.site),
    host_id: strOrNull(r.host_id),
    host_url: strOrNull(r.host_url),
    host_mismatch: r.host_mismatch === true,
    unproven: r.unproven === true,
    state: (WM_STATES as readonly unknown[]).includes(r.state) ? (r.state as WebmasterStatus["state"]) : null,
    method: strOrNull(r.method),
    fail_reason: strOrNull(r.fail_reason),
    fail_text: strOrNull(r.fail_text),
    checked_at: strOrNull(r.checked_at),
    read: r.read === "ok" || r.read === "refused" || r.read === "pending" || r.read === "unknown" ? r.read : null,
    instructions: ins
      ? ({
          META_TAG: pick(ins.META_TAG, ["where", "code"]),
          HTML_FILE: pick(ins.HTML_FILE, ["where", "file_name", "url", "content"]),
          DNS: pick(ins.DNS, ["where", "record_type", "value"]),
        } as WebmasterStatus["instructions"])
      : null,
  };
}

const BLOG_STATES = ["not_configured", "disabled", "unverified", "blocked", "ready"] as const;
const blogRecord = (raw: unknown): BlogRecord => {
  const r = asObj(raw);
  return { type: str(r.type), name: str(r.name), value: str(r.value) };
};
/** Ответ /api/blog: незнакомое состояние = «не подключен», неизвестный статус DNS = null (нет данных), не «в порядке». */
export function normalizeBlog(raw: unknown): BlogView {
  const r = asObj(raw);
  const sub = (v: unknown): Record<string, unknown> => (v && typeof v === "object" ? (v as Record<string, unknown>) : {});
  const rec = r.records && typeof r.records === "object" ? sub(r.records) : null;
  const own = sub(r.ownership);
  const dns = sub(r.dns);
  return {
    configured: r.configured === true,
    state: (BLOG_STATES as readonly unknown[]).includes(r.state) ? (r.state as BlogState) : "not_configured",
    version: strOrNull(r.version),
    site_url: strOrNull(r.site_url),
    suggested_host: strOrNull(r.suggested_host),
    enabled: r.enabled === true,
    host: strOrNull(r.host),
    description: str(r.description),
    metrika_id: strOrNull(r.metrika_id),
    indexable: r.indexable !== false,
    records: rec ? { ...(rec.cname ? { cname: blogRecord(rec.cname) } : {}), a: blogRecord(rec.a), txt: blogRecord(rec.txt) } : null,
    primary_records: r.primary_records === "cname" && rec?.cname ? "cname" : "a_txt",
    ownership: { verified: own.verified === true, verified_at: strOrNull(own.verified_at), method: own.method === "txt" || own.method === "cname" ? own.method : null },
    dns: {
      status: dns.status === "ok" || dns.status === "problem" ? dns.status : null,
      problems: Array.isArray(dns.problems) ? dns.problems.filter((x): x is string => typeof x === "string") : [],
      checked_at: strOrNull(dns.checked_at),
    },
    issues: Array.isArray(r.issues) ? r.issues.filter((x): x is string => typeof x === "string") : [],
    record_overdue: r.record_overdue === true,
    opens_https: r.opens_https === true,
  };
}

const auditValue = (v: unknown): AuditValue => (typeof v === "string" || typeof v === "number" || typeof v === "boolean" ? v : null);
export function normalizeAuditEntry(raw: unknown): AuditEntry {
  const r = asObj(raw);
  const detail: AuditEntry["detail"] = {};
  if (r.detail && typeof r.detail === "object") {
    for (const [k, v] of Object.entries(r.detail as Record<string, unknown>)) detail[k] = Array.isArray(v) ? v.map(auditValue) : auditValue(v);
  }
  return { id: reqId(r.id), at: str(r.at), actor_role: str(r.actor_role), actor_name: strOrNull(r.actor_name), action: str(r.action), object_id: str(r.object_id), detail };
}
export function normalizeAuditPage(raw: unknown): AuditPage {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return { items: r.items.map(normalizeAuditEntry), next_before: strOrNull(r.next_before) };
}

const countOr0 = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0);

const SITE_AUDIT_STATUSES = ["queued", "running", "done", "failed"];
export function normalizeSiteAudits(raw: unknown): SiteAudit[] {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return r.items.map((item): SiteAudit => {
    const a = asObj(item);
    return {
      id: reqId(a.id),
      domain: str(a.domain),
      // незнакомое состояние не выдаем за идущее: иначе экран опрашивал бы сервер бесконечно
      status: SITE_AUDIT_STATUSES.includes(a.status as string) ? (a.status as SiteAudit["status"]) : "failed",
      site_status: strOrNull(a.site_status),
      by: strOrNull(a.by),
      created_at: strOrNull(a.created_at),
      checked_at: strOrNull(a.checked_at),
      pages_checked: countOrNull(a.pages_checked),
      pages_total: countOrNull(a.pages_total),
      error: strOrNull(a.error),
      pdf: a.pdf === true,
    };
  });
}

const LEAD_STATUSES = ["new", "in_work", "done"];
export function normalizeAuditLead(raw: unknown): AuditLead {
  const r = asObj(raw);
  return {
    id: reqId(r.id),
    domain: str(r.domain),
    lead_at: strOrNull(r.lead_at),
    expires_at: strOrNull(r.expires_at),
    status: LEAD_STATUSES.includes(r.status as string) ? (r.status as LeadStatus) : null,
    contact_kind: r.contact_kind === "telegram" || r.contact_kind === "phone" ? r.contact_kind : null,
    contact_masked: strOrNull(r.contact_masked),
    contact_readable: typeof r.contact_readable === "boolean" ? r.contact_readable : null,
    consent_version: strOrNull(r.consent_version),
    report_status: str(r.report_status),
    site_status: strOrNull(r.site_status),
    can_recheck: r.can_recheck === true,
    checked_at: strOrNull(r.checked_at),
    claimed: r.claimed === true,
    page: strOrNull(r.page),
    test: r.test === true,
    mail: normalizeLeadMail(r.mail),
  };
}
const MAIL_REPORT = ["sent", "failed", "limited"];
const MAIL_NEWS = ["waiting", "on", "off"];
/** Незнакомое состояние согласия читаем как «согласия нет»: лишнее письмо хуже пропущенного. */
function normalizeLeadMail(raw: unknown): LeadMail | null {
  if (raw === null || typeof raw !== "object") return null;
  const r = asObj(raw);
  return {
    masked: strOrNull(r.masked),
    report: MAIL_REPORT.includes(r.report as string) ? (r.report as LeadMail["report"]) : "unknown",
    news: MAIL_NEWS.includes(r.news as string) ? (r.news as LeadMail["news"]) : "none",
  };
}
function completeCounts(raw: unknown, keys: string[]) {
  const values = asObj(raw);
  return keys.every((key) => {
    const n = values[key];
    return typeof n === "number" && Number.isSafeInteger(n) && n >= 0;
  });
}
export function normalizeLeadCounts(raw: unknown): AuditLeadCounts {
  const r = asObj(raw);
  return { new: countOr0(r.new), in_work: countOr0(r.in_work), done: countOr0(r.done), total: countOr0(r.total) };
}
export function normalizeAuditLeadPage(raw: unknown): AuditLeadPage {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return {
    items: r.items.map(normalizeAuditLead),
    next_before: strOrNull(r.next_before),
    counts: normalizeLeadCounts(r.counts),
    ...(!completeCounts(r.counts, ["new", "in_work", "done", "total"]) ? { counts_incomplete: true as const } : {}),
    retention_days: countOr0(r.retention_days) || 365,
    revoke_working_days: countOr0(r.revoke_working_days) || 10,
  };
}
export function normalizeLeadContact(raw: unknown): LeadContact {
  const r = asObj(raw);
  if (typeof r.value !== "string") throw new ApiRequestError("bad_response", 502);
  return { id: reqId(r.id), kind: str(r.kind), value: r.value, email: strOrNull(r.email) };
}
export function normalizeLeadErase(raw: unknown): LeadErase {
  const r = asObj(raw);
  return { erased: countOr0(r.erased), unreadable: countOr0(r.unreadable), incomplete: r.incomplete === true, working_days: countOr0(r.working_days), overdue: r.overdue === true };
}
export function normalizeAuditConsent(raw: unknown): AuditConsent {
  const r = asObj(raw);
  return {
    enabled: r.enabled === true,
    version: strOrNull(r.version),
    source: r.source === "setting" ? "setting" : "none",
    env_ignored: r.env_ignored === true,
    key_ready: r.key_ready === true,
    retention_days: countOr0(r.retention_days) || 365,
    retention_last_run: strOrNull(r.retention_last_run),
    retention_fresh: r.retention_fresh === true,
    checklist: Array.isArray(r.checklist) ? r.checklist.map((x) => ({ key: str(asObj(x).key), text: str(asObj(x).text) })) : [],
    counts: normalizeLeadCounts(r.counts ?? {}),
    fresh_until: strOrNull(r.fresh_until),
    can_edit: r.can_edit === true,
  };
}
const BASELINE_LIST_STATES: BaselineListState[] = ["no_site", "late", "none", "draft", "sealed"];
/** Неизвестное или пустое состояние среза читается как «нет данных» (unknown), а не как «не нужен»: стоп держит сервер. */
export function normalizeClientBaseline(raw: unknown): AdminClientBaseline {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const state = BASELINE_LIST_STATES.includes(o.state as BaselineListState) ? (o.state as BaselineListState) : "unknown";
  return { state, waiting: countOr0(o.waiting) };
}

const BASELINE_SOURCES: BaselineSource[] = ["indexing", "search", "goals", "speed"];
const strMap = (v: unknown): Record<string, string> => {
  const out: Record<string, string> = {};
  if (v && typeof v === "object") for (const [k, x] of Object.entries(v)) if (typeof x === "string") out[k] = x;
  return out;
};

export function normalizeAdminBaseline(raw: unknown): AdminBaseline {
  const r = asObj(raw);
  if (r.state !== "none" && r.state !== "draft" && r.state !== "sealed") throw new ApiRequestError("bad_response", 502);
  const hints: AdminBaseline["hints"] = {};
  const rh = r.hints && typeof r.hints === "object" ? (r.hints as Record<string, unknown>) : {};
  for (const s of BASELINE_SOURCES) {
    if (!rh[s] || typeof rh[s] !== "object") continue;
    const h = rh[s] as Record<string, unknown>;
    hints[s] = { title: str(h.title, s), origin: str(h.origin), origin_title: str(h.origin_title), subject: strOrNull(h.subject), record_subject: str(h.record_subject), suggest: strOrNull(h.suggest), metrics: strMap(h.metrics) };
  }
  const control = r.control && typeof r.control === "object" ? (r.control as Record<string, unknown>) : {};
  const items = Array.isArray(r.items) ? r.items : [];
  return {
    state: r.state,
    site_url_now: strOrNull(r.site_url_now),
    changed: r.changed === true,
    gate: strOrNull(r.gate),
    missing: (Array.isArray(r.missing) ? r.missing : []).filter((x): x is BaselineSource => BASELINE_SOURCES.includes(x as BaselineSource)),
    all_unavailable: r.all_unavailable === true,
    late: r.late === true,
    sealed_at: strOrNull(r.sealed_at),
    created_at: strOrNull(r.created_at),
    control: { url: strOrNull(control.url), reason: strOrNull(control.reason) },
    other_site_baselines: countOr0(r.other_site_baselines),
    waiting: countOr0(r.waiting),
    items: items
      .map((x) => asObj(x))
      .filter((o) => BASELINE_SOURCES.includes(o.source as BaselineSource))
      .map((o): BaselineItem => {
        const data: Record<string, number | null> = {};
        if (o.data && typeof o.data === "object") {
          for (const [k, v] of Object.entries(o.data)) data[k] = typeof v === "number" && Number.isFinite(v) ? v : null;
        }
        return {
          id: str(o.id),
          source: o.source as BaselineSource,
          origin: str(o.origin),
          status: o.status === "ok" ? "ok" : "unavailable",
          reason: strOrNull(o.reason),
          subject: str(o.subject),
          region: strOrNull(o.region),
          query: strOrNull(o.query),
          device: strOrNull(o.device),
          method: str(o.method),
          target_version: strOrNull(o.target_version),
          data: o.data && typeof o.data === "object" ? data : null,
          period_from: strOrNull(o.period_from),
          period_to: strOrNull(o.period_to),
          captured_at: str(o.captured_at),
          recorded_at: str(o.recorded_at),
        };
      }),
    hints,
    reasons: strMap(r.reasons),
    control_reasons: strMap(r.control_reasons),
    result: r.result,
  };
}

const CLIENT_STAGES: ClientStage[] = ["registered", "site_added", "connecting", "analytics_connected"];
const CLIENT_SOURCE_KEYS: ClientSourceKey[] = ["metrika", "webmaster", "gsc", "ga4"];
const CLIENT_SOURCE_STATES: ClientSourceState[] = ["ok", "stale", "waiting", "no_visits", "todo", "reauth", "problem", "error", "off", "paused"];
/** Подробности значка: неизвестное или пустое = «нет данных» (null), а не выдумка. */
function sourceDetail(raw: unknown, metrika: boolean): ClientSourceDetail {
  const o = raw && typeof raw === "object" ? asObj(raw) : {};
  const out: ClientSourceDetail = { reason: strOrNull(o.reason), checked_at: strOrNull(o.checked_at), checked: o.checked === "data" || o.checked === "access" ? o.checked : null };
  if (o.grace === true) out.grace = true;
  if (metrika) out.fresh_visits = typeof o.fresh_visits === "boolean" ? o.fresh_visits : null;
  return out;
}
const LOGIN_METHODS: ClientLoginMethod[] = ["yandex", "email", "password"];

/** Неизвестное состояние источника это «не подключено», а не «данные идут»: ничего хорошего не выдумываем. */
const sourceState = (v: unknown): ClientSourceState => (CLIENT_SOURCE_STATES.includes(v as ClientSourceState) ? (v as ClientSourceState) : "off");
const clientStage = (v: unknown): ClientStage => (CLIENT_STAGES.includes(v as ClientStage) ? (v as ClientStage) : "registered");

const OWNER_STATES: OwnerState[] = ["absent", "no_email", "pending", "yandex_only", "verified"];
const addr = (v: unknown): string | null => (typeof v === "string" && v.includes("@") ? v : null);

/** Состояние почты владельца. Старый ответ без поля: по самой почте (есть или нет), «ожидает» не выдумываем. */
function emailState(v: unknown, email: string | null): Exclude<OwnerState, "absent"> {
  if (OWNER_STATES.includes(v as OwnerState) && v !== "absent") return v as Exclude<OwnerState, "absent">;
  return email ? "verified" : "no_email";
}

function normalizeClientOwner(raw: unknown): AdminClientOwner | null {
  if (!raw || typeof raw !== "object") return null;
  const o = asObj(raw);
  // пустая строка не адрес: «нет почты» одно значение null
  const email = typeof o.email === "string" && o.email.trim() ? o.email : null;
  return {
    name: typeof o.name === "string" && o.name.trim() ? o.name : null,
    email,
    email_state: emailState(o.email_state, email),
    yandex_email: addr(o.yandex_email),
    login_methods: Array.isArray(o.login_methods) ? o.login_methods.filter((m): m is ClientLoginMethod => LOGIN_METHODS.includes(m as ClientLoginMethod)) : [],
    is_staff: o.is_staff === true,
    members: countOr0(o.members) || 1,
    registered_at: strOrNull(o.registered_at),
    last_login_at: strOrNull(o.last_login_at),
  };
}

const STALL_WHO: AdminClientStall["who"][] = ["client", "team", "system"];
const CLIENT_VIEWS: ClientsView[] = ["all", "stalls", "wait", "mine", "tests", "archive"];

function normalizeStalls(raw: unknown): AdminClientStall[] {
  return (Array.isArray(raw) ? raw : []).flatMap((x) => {
    const r = asObj(x), who = STALL_WHO.find((w) => w === r.who);
    return str(r.step) && str(r.title) && who ? [{ step: str(r.step), title: str(r.title), text: str(r.text), who, hours: countOr0(r.hours) }] : [];
  });
}

/** Ссылки открываются в новой вкладке: берем только адреса Search Console и только обе сразу. */
export function normalizeGoogleCheck(raw: unknown): GoogleCheck {
  const r = asObj(raw), links = asObj(r.links ?? {}), last = asObj(r.last ?? {});
  const report = (v: unknown) => (typeof v === "string" && v.startsWith("https://search.google.com/search-console/") ? v : null);
  const actions = report(links.actions), security = report(links.security), at = str(last.at);
  return {
    links: actions && security ? { actions, security } : null,
    last: at && (last.result === "clean" || last.result === "found") ? { at, result: last.result, note: str(last.note) } : null,
  };
}

/** Без порогов и пределов форму не построить: такой ответ это сбой, а не «все по умолчанию». */
export function normalizeIndexGate(raw: unknown): IndexGate {
  const r = asObj(raw), custom = asObj(r.custom), defaults = asObj(r.defaults), limits = asObj(r.limits);
  const need = (v: unknown): number => {
    if (typeof v !== "number" || !Number.isFinite(v)) throw new ApiRequestError("bad_response", 502);
    return v;
  };
  const range = (v: unknown): [number, number] => (Array.isArray(v) ? [need(v[0]), need(v[1])] : [need(null), 0]);
  if (typeof r.enabled !== "boolean") throw new ApiRequestError("bad_response", 502);
  return {
    enabled: r.enabled, min_share: need(r.min_share), min_pages: need(r.min_pages),
    custom: { min_share: finiteOrNull(custom.min_share), min_pages: finiteOrNull(custom.min_pages) },
    defaults: { min_share: need(defaults.min_share), min_pages: need(defaults.min_pages) },
    limits: { min_share: range(limits.min_share), min_pages: range(limits.min_pages) },
    min_age_days: need(r.min_age_days), fresh_days: need(r.fresh_days), reopen_margin: need(r.reopen_margin),
    state: r.state === "open" || r.state === "closed" || r.state === "insufficient" ? r.state : null,
    reason: strOrNull(r.reason), sample: finiteOrNull(r.sample), in_search: finiteOrNull(r.in_search), no_data: finiteOrNull(r.no_data), share: finiteOrNull(r.share),
    evaluated_at: strOrNull(r.evaluated_at), closed_since: strOrNull(r.closed_since), publishing_paused: r.publishing_paused === true, pause_reason: str(r.pause_reason), silent: r.silent === true,
  };
}

export function normalizeClientAsks(raw: unknown): ClientAsks {
  const o = asObj(raw);
  return {
    head: str(o.head), intro: str(o.intro), outro: str(o.outro), version: str(o.version), can_send: o.can_send === true, bot: o.bot === true,
    items: (Array.isArray(o.items) ? o.items : []).map(asObj).filter((a) => str(a.code) && str(a.title)).map((a) => ({
      code: str(a.code), title: str(a.title), why: str(a.why), steps: stringList(a.steps), forward: strOrNull(a.forward), sent_at: strOrNull(a.sent_at), confirmed: a.confirmed === true, recent: a.recent === true,
    })),
    nothing: o.nothing === "ok" || o.nothing === "held" ? o.nothing : "no_data",
    groups: (Array.isArray(o.groups) ? o.groups : []).map(asObj).map((g) => ({
      id: reqId(g.id), title: strOrNull(g.title), state: g.state === "active" || g.state === "paused" || g.state === "stopped" ? g.state : "blocked",
    })),
  };
}

function normalizeAdminClient(x: unknown): AdminClient {
  const o = asObj(x);
  const YA = ["connected", "action_required", "revoked"];
  const src = o.sources && typeof o.sources === "object" ? asObj(o.sources) : {};
  const det = o.source_details && typeof o.source_details === "object" ? asObj(o.source_details) : {};
  return {
    id: reqId(o.id),
    name: str(o.name),
    slug: str(o.slug),
    slug_locked: strOrNull(o.slug_locked),
    site_url: strOrNull(o.site_url),
    created_at: str(o.created_at),
    last_login_at: strOrNull(o.last_login_at),
    yandex: YA.includes(o.yandex as string) ? (o.yandex as AdminClient["yandex"]) : null,
    baseline: normalizeClientBaseline(o.baseline),
    owner: normalizeClientOwner(o.owner),
    last_activity_at: strOrNull(o.last_activity_at),
    plan: normalizeClientPlan(o.plan),
    internal: o.internal === true,
    test: o.test === true,
    test_tag: testTag(o.test_tag),
    archived: o.archived === true,
    ...(o.hidden === true ? { hidden: true } : {}),
    ...(o.domain_move === "pending" || o.domain_move === "cancelled" ? { domain_move: o.domain_move } : {}),
    ...(o.domain_move === "pending" && typeof o.domain_move_source_id === "string" ? {
      domain_move_source_id: o.domain_move_source_id, domain_move_source_deleted: o.domain_move_source_deleted === true,
    } : {}),
    ...(["registered", "trial", "active", "suspended", "ended", "internal"].includes(o.commerce as string) ? { commerce: o.commerce as ClientCommerce } : {}),
    stage: clientStage(o.stage),
    sources: Object.fromEntries(CLIENT_SOURCE_KEYS.map((k) => [k, sourceState(src[k])])) as Record<ClientSourceKey, ClientSourceState>,
    source_details: Object.fromEntries(CLIENT_SOURCE_KEYS.map((k) => [k, sourceDetail(det[k], k === "metrika")])) as Record<ClientSourceKey, ClientSourceDetail>,
    publish: strOrNull(o.publish),
    ready: o.ready === true,
    problem: o.problem === true,
    owner_state: OWNER_STATES.includes(o.owner_state as OwnerState) ? (o.owner_state as OwnerState) : o.owner ? emailState(asObj(o.owner).email_state, addr(asObj(o.owner).email)) : "absent",
    duplicates: Array.isArray(o.duplicates) ? o.duplicates.filter((d): d is string => typeof d === "string" && d !== "") : [],
    summary: o.summary ? normalizeSites({ sites: [o.summary] })[0] ?? null : null,
    stalls: normalizeStalls(o.stalls),
    asks: Array.isArray(o.asks) ? o.asks.map(asObj).filter((a) => str(a.code) && str(a.title)).map((a) => ({ code: str(a.code), title: str(a.title) })) : o.asks === null ? null : [],
    site_off: normalizeSiteOff(o.site_off),
    publishing_paused: o.publishing_paused
      ? {
          at: str(asObj(o.publishing_paused).at),
          reason: str(asObj(o.publishing_paused).reason),
          by: asObj(o.publishing_paused).by === "client" || asObj(o.publishing_paused).by === "admin" ? (asObj(o.publishing_paused).by as "client" | "admin") : null,
        }
      : null,
  };
}

export function normalizeAdminClients(raw: unknown): AdminClientList {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  const counts = r.counts && typeof r.counts === "object" ? asObj(r.counts) : {};
  return {
    total: countOr0(r.total),
    new: countOr0(r.new),
    with_site: countOr0(r.with_site),
    yandex_connected: countOr0(r.yandex_connected),
    matched: typeof r.matched === "number" ? countOr0(r.matched) : r.items.length,
    counts: {
      ...(Object.fromEntries(CLIENT_STAGES.map((k) => [k, countOr0(counts[k])])) as Record<ClientStage, number>),
      problem: countOr0(counts.problem),
      no_email: countOr0(counts.no_email),
      dup: countOr0(counts.dup),
      views: Object.fromEntries(CLIENT_VIEWS.map((k) => [k, countOr0(asObj(counts.views ?? {})[k])])) as Record<ClientsView, number>,
    },
    can_rename_slug: r.can_rename_slug === true,
    items: r.items.map(normalizeAdminClient),
  };
}

/** Незнакомый ответ это null («нет данных»), а не «входа нет»: иначе карточка звала бы пригласить второй раз. */
export function normalizeClientLogin(raw: unknown): ClientLogin | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (r.status === "own") return { status: "own" };
  if (r.status === "none") return { status: "none", can_invite: r.can_invite === true, signup_closed: r.signup_closed === true };
  if (r.status === "joined" && typeof r.user_id === "string")
    return { status: "joined", user_id: r.user_id, login: strOrNull(r.login), disabled: r.disabled === true, last_activity_at: strOrNull(r.last_activity_at) };
  if ((r.status === "invited" || r.status === "expired") && typeof r.invite_id === "string")
    return { status: r.status, invite_id: r.invite_id, login: strOrNull(r.login), expires_at: str(r.expires_at), mail_status: CLIENT_INVITE_MAIL.find((x) => x === r.mail_status) ?? null,
      can_resend: r.can_resend === true, resend_after: strOrNull(r.resend_after), signup_closed: r.signup_closed === true };
  return null;
}
function clientLogin(raw: unknown): ClientLogin {
  const login = normalizeClientLogin(raw);
  if (!login) throw new ApiRequestError("bad_response", 502);
  return login;
}
export function normalizeClientCard(raw: unknown): AdminClientCard {
  const r = asObj(raw);
  if (!Array.isArray(r.sources)) throw new ApiRequestError("bad_response", 502);
  const owner = normalizeClientOwner(r.owner);
  // клиент без людей: owner null, карточка все равно открывается («владельца нет»), а не «сбой ответа»
  const ro = r.owner && typeof r.owner === "object" ? asObj(r.owner) : {};
  const plan = r.plan && typeof r.plan === "object" ? asObj(r.plan) : null;
  const site = r.site && typeof r.site === "object" ? asObj(r.site) : null;
  const pub = r.publish && typeof r.publish === "object" ? asObj(r.publish) : null;
  const next = asObj(r.next_action);
  const nextPub = asObj(r.next_publish);
  const who = (v: unknown) => (v === "client" || v === "team" ? v : "none");
  return {
    id: reqId(r.id),
    name: str(r.name),
    slug: str(r.slug),
    created_at: str(r.created_at),
    site: site ? { url: str(site.url), engine: str(site.engine, "unknown"), blog_place: strOrNull(site.blog_place) } : null,
    owner: owner && { ...owner, yandex_login: strOrNull(ro.yandex_login), disabled: ro.disabled === true, last_login_at: strOrNull(ro.last_login_at), last_activity_at: strOrNull(ro.last_activity_at) },
    plan: plan && typeof plan.title === "string" ? { title: plan.title, articles_per_month: countOr0(plan.articles_per_month), term_months: countOr0(plan.term_months), started_on: str(plan.started_on) } : null,
    stage: clientStage(r.stage),
    sources: r.sources
      .map((x) => asObj(x))
      .filter((o) => CLIENT_SOURCE_KEYS.includes(o.key as ClientSourceKey))
      .map((o) => ({
        key: o.key as ClientSourceKey,
        state: sourceState(o.state),
        ...sourceDetail(o, o.key === "metrika"),
        parts: (Array.isArray(o.parts) ? o.parts : []).map((p) => {
          const q = asObj(p);
          return { key: str(q.key), title: str(q.title), status: str(q.status), reason: strOrNull(q.reason), observed_at: strOrNull(q.observed_at), have: countOr0(q.have), total: countOr0(q.total) };
        }),
      })),
    ready: r.ready === true,
    publish: pub ? { state: strOrNull(pub.state), kind: strOrNull(pub.kind), reason: strOrNull(pub.reason), fix: strOrNull(pub.fix), handoff: strOrNull(pub.handoff), blog_place: strOrNull(pub.blog_place) } : null,
    problems: (Array.isArray(r.problems) ? r.problems : []).map((p) => ({ where: str(asObj(p).where), reason: strOrNull(asObj(p).reason), state: CLIENT_SOURCE_STATES.includes(asObj(p).state as ClientSourceState) ? (asObj(p).state as ClientSourceState) : undefined })),
    next_action: { code: str(next.code, "none"), who: who(next.who), reason: strOrNull(next.reason) },
    // старый ответ без next_publish: «нет данных», а не «все в порядке»
    next_publish: { code: str(nextPub.code, "publish_unknown"), who: r.next_publish ? who(nextPub.who) : "team", reason: strOrNull(nextPub.reason) },
    row: normalizeAdminClient(r.row),
    can_rename_slug: r.can_rename_slug === true,
    login: normalizeClientLogin(r.login),
    owner_state: OWNER_STATES.includes(r.owner_state as OwnerState) ? (r.owner_state as OwnerState) : owner ? owner.email_state : "absent",
    referred_by: staffName(r.referred_by),
    contacts: normalizeContacts(r.contacts),
    duplicates: (Array.isArray(r.duplicates) ? r.duplicates : []).map(normalizeClientDup),
    progress: normalizeClientProgress(r.progress),
    facts: normalizeFactsNeed(r.facts),
    outlook_behind: intOrNull(r.outlook_behind),
  };
}

const PROGRESS_STATES: ClientProgressState[] = ["done", "blocked", "wait"];
const PROGRESS_WHO: ClientProgressWho[] = ["client", "team", "system"];

/** Фактов не хватит на оплаченные статьи. Хватает, нет поля или сбой расчета: null, строки в карточке нет. */
function normalizeFactsNeed(raw: unknown): ClientFactsNeed | null {
  if (!raw || typeof raw !== "object") return null;
  const f = asObj(raw);
  if (countOr0(f.need) === 0 || !Array.isArray(f.questions)) return null;
  return { enough: countOr0(f.enough), need: countOr0(f.need), wait: f.wait === "finds" || f.wait === "site" ? f.wait : null,
    questions: f.questions.filter((q): q is string => typeof q === "string"), asked_at: strOrNull(f.asked_at) };
}

/** Ход работы клиента. Нет поля (старый ответ) или сбой расчета: null, экран пишет «нет данных». */
export function normalizeClientProgress(raw: unknown): ClientProgress | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (!Array.isArray(r.steps)) return null;
  const counts = (v: unknown): Record<string, number> => {
    const o = v && typeof v === "object" ? asObj(v) : {};
    return Object.fromEntries(Object.entries(o).filter(([, n]) => typeof n === "number" && n > 0).map(([k, n]) => [k, n as number]));
  };
  const steps = r.steps.map((x) => {
    const o = asObj(x);
    const state = PROGRESS_STATES.includes(o.state as ClientProgressState) ? (o.state as ClientProgressState) : "wait";
    return {
      key: str(o.key),
      title: str(o.title),
      done: state === "done",
      state,
      who: PROGRESS_WHO.includes(o.who as ClientProgressWho) ? (o.who as ClientProgressWho) : null,
      text: str(o.text),
      code: str(o.code),
      at: strOrNull(o.at),
      after: Array.isArray(o.after) ? o.after.filter((a): a is string => typeof a === "string") : [],
      since: state === "blocked" ? strOrNull(o.since) : null,
    };
  });
  return {
    steps,
    blockers: steps.filter((s) => s.state === "blocked").map((s) => s.key),
    done: steps.filter((s) => s.done).length,
    total: steps.length,
    articles: counts(r.articles),
    pubs: counts(r.pubs),
  };
}

/** Кто привел клиента. Без номера человека выбирать не из чего: null. */
function staffName(raw: unknown): StaffName | null {
  const o = raw && typeof raw === "object" ? asObj(raw) : {};
  return typeof o.id === "string" && o.id ? { id: o.id, name: strOrNull(o.name) ?? "без имени" } : null;
}

export function normalizeContacts(raw: unknown): ClientContacts | null {
  if (!raw || typeof raw !== "object") return null;
  const o = asObj(raw);
  const text = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : null);
  const c = { name: text(o.name), email: addr(o.email), phone: text(o.phone), updated_at: strOrNull(o.updated_at) };
  return c.name || c.email || c.phone ? c : null;
}

function normalizeClientDup(raw: unknown): AdminClientDup {
  const o = asObj(raw);
  const src = o.sources && typeof o.sources === "object" ? asObj(o.sources) : {};
  const ow = o.owner && typeof o.owner === "object" ? asObj(o.owner) : null;
  const plan = o.plan && typeof o.plan === "object" ? asObj(o.plan) : null;
  return {
    id: reqId(o.id),
    name: str(o.name),
    slug: str(o.slug),
    created_at: str(o.created_at),
    owner: ow && {
      login_methods: Array.isArray(ow.login_methods) ? ow.login_methods.filter((m): m is ClientLoginMethod => LOGIN_METHODS.includes(m as ClientLoginMethod)) : [],
      is_staff: ow.is_staff === true,
      email_state: emailState(ow.email_state, null),
      members: countOr0(ow.members) || 1,
      last_activity_at: strOrNull(ow.last_activity_at),
    },
    stage: clientStage(o.stage),
    sources: Object.fromEntries(CLIENT_SOURCE_KEYS.map((k) => [k, sourceState(src[k])])) as Record<ClientSourceKey, ClientSourceState>,
    publish: strOrNull(o.publish),
    plan: plan && typeof plan.title === "string" && plan.title ? { title: plan.title } : null,
    history_days: countOr0(o.history_days),
    articles: countOr0(o.articles),
    published: countOr0(o.published),
    brief: o.brief === true,
    site_off: o.site_off === true,
  };
}

/** Деньги из ответа: только целое число копеек. Иное это сбой ответа, а не ноль (сумму не выдумываем). */
const minor = (v: unknown): number => {
  if (typeof v !== "number" || !Number.isSafeInteger(v)) throw new ApiRequestError("bad_response", 502);
  return v;
};
const intOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isSafeInteger(v) ? v : null);
const CLIENT_STATUSES: ClientStatus[] = ["trial", "active", "suspended", "closed", "deleted"];
const PAY_STATES: PaymentStateKind[] = ["paid", "expiring", "upcoming", "expired", "no_data"];
const LINKS: ClientPayment["link"][] = ["none", "ok", "mismatch", "deleted"];

function normalizePaymentState(raw: unknown): PaymentState {
  const o = asObj(raw);
  const last = o.last ? asObj(o.last) : null;
  return {
    // неизвестное состояние показываем как «нет данных», а не «оплачен»
    state: PAY_STATES.includes(o.state as PaymentStateKind) ? (o.state as PaymentStateKind) : "no_data",
    period_from: strOrNull(o.period_from),
    period_to: strOrNull(o.period_to),
    days_left: intOrNull(o.days_left),
    days_overdue: intOrNull(o.days_overdue),
    next_from: strOrNull(o.next_from),
    next_to: strOrNull(o.next_to),
    last: last ? { amount_minor: minor(last.amount_minor), currency: str(last.currency), paid_on: str(last.paid_on) } : null,
  };
}
const clientStatus = (v: unknown): ClientStatus | null => (CLIENT_STATUSES.includes(v as ClientStatus) ? (v as ClientStatus) : null);

export function normalizeFinTx(raw: unknown): FinTx {
  const o = asObj(raw);
  return { id: reqId(o.id), occurred_on: str(o.occurred_on), amount_minor: minor(o.amount_minor), currency: str(o.currency), deleted: o.deleted === true };
}

export function normalizeClientPayment(raw: unknown): ClientPayment {
  const o = asObj(raw);
  return {
    id: reqId(o.id),
    client_id: str(o.client_id),
    amount_minor: minor(o.amount_minor),
    currency: str(o.currency),
    paid_on: str(o.paid_on),
    period_from: str(o.period_from),
    period_to: str(o.period_to),
    product_label: strOrNull(o.product_label),
    note: str(o.note),
    created_at: str(o.created_at),
    voided_at: strOrNull(o.voided_at),
    void_reason: strOrNull(o.void_reason),
    monthly: Array.isArray(o.monthly) ? o.monthly.map((m) => ({ from: str(asObj(m).from), to: str(asObj(m).to), amount_minor: minor(asObj(m).amount_minor) })) : [],
    link: LINKS.includes(o.link as ClientPayment["link"]) ? (o.link as ClientPayment["link"]) : "none",
    transaction: o.transaction ? normalizeFinTx(o.transaction) : null,
    ...(typeof o.client_name === "string" ? { client_name: o.client_name } : {}),
  };
}

/** Открытый тариф клиента в списках «Клиенты» и «Финансы». Нет названия: тарифа нет. */
function normalizeClientPlan(raw: unknown): AdminClientPlan | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const plan = raw as Record<string, unknown>;
  if (typeof plan.title !== "string" || !plan.title) return null;
  return {
    title: plan.title,
    ...(plan.kind === "paid" || plan.kind === "trial" || plan.kind === "free" ? { kind: plan.kind } : {}),
    ...(typeof plan.started_on === "string" ? { started_on: plan.started_on } : {}),
    ...(typeof plan.ends_on === "string" ? { ends_on: plan.ends_on } : {}),
    ...(typeof plan.days_left === "number" && Number.isInteger(plan.days_left) ? { days_left: plan.days_left } : {}),
    ...(plan.awaits_first_article === true ? { awaits_first_article: true } : {}),
  };
}

function normalizeFinClientBase(o: Record<string, unknown>) {
  return {
    id: reqId(o.id),
    name: str(o.name),
    site_url: strOrNull(o.site_url),
    status: clientStatus(o.status),
    status_changed_at: strOrNull(o.status_changed_at),
    created_at: str(o.created_at),
    last_login_at: strOrNull(o.last_login_at),
    payment: normalizePaymentState(o.payment),
    commerce: normalizeFinCommerce(o.commerce),
    ...("plan" in o ? { plan: normalizeClientPlan(o.plan) } : {}),
    test: o.test === true,
    test_tag: testTag(o.test_tag),
    internal: o.internal === true,
  };
}

const FINANCE_STATUSES: FinanceStatus[] = ["unissued", "no_tariff", "awaiting_payment", "paid", "expiring", "overdue", "free", "ended"];

export function normalizeFinCommerce(raw: unknown): FinCommerce | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as Record<string, unknown>;
  const st = FINANCE_STATUSES.find((s) => s === o.finance_status);
  if (!st) return null; // незнакомый статус: «нет данных», а не догадка
  return {
    finance_status: st,
    ...(o.domain_move === "pending" || o.domain_move === "cancelled" ? { domain_move: o.domain_move } : {}),
    price_minor: intOrNull(o.price_minor),
    paid_until: strOrNull(o.paid_until),
    days_paid_left: intOrNull(o.days_paid_left),
    next_payment_on: strOrNull(o.next_payment_on),
    last_paid_on: strOrNull(o.last_paid_on),
    paid_beyond_term_until: strOrNull(o.paid_beyond_term_until),
    ...(o.awaits_first_article === true ? { awaits_first_article: true } : {}),
    ...normalizeUpgrade(o.upgrade),
  };
}

function normalizeUpgrade(raw: unknown): Pick<FinCommerce, "upgrade"> {
  const o = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const was = intOrNull(o.articles_per_month), now = intOrNull(o.new_articles_per_month);
  if (typeof o.title !== "string" || typeof o.changed_on !== "string" || was === null || now === null) return {};
  return { upgrade: { title: o.title, price_minor: intOrNull(o.price_minor), articles_per_month: was, new_articles_per_month: now, changed_on: o.changed_on } };
}

/** Проверяем даты, порядок и совпадение суммы со сводкой. Старые ответы без ряда допустимы. */
export function normalizeStatementDaily(raw: unknown, total: number | null, today?: string): BusinessSummary["statement_daily"] {
  if (!Array.isArray(raw) || total === null || total < 0 || !Number.isSafeInteger(total)) return null;
  let sum = 0;
  let previous = "";
  const rows: { date: string; amount_minor: number }[] = [];
  for (const item of raw) {
    const row = asObj(item);
    const day = row.date;
    const amount = intOrNull(row.amount_minor);
    if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day) ||
        !Number.isFinite(Date.parse(day + "T00:00:00Z")) ||
        new Date(day + "T00:00:00Z").toISOString().slice(0, 10) !== day ||
        day <= previous || (previous && day.slice(0, 7) !== previous.slice(0, 7)) ||
        (today !== undefined && (day.slice(0, 7) !== today.slice(0, 7) || day > today)) ||
        amount === null || amount < 0 || !Number.isSafeInteger(sum + amount)) return null;
    sum += amount;
    previous = day;
    rows.push({ date: day, amount_minor: amount });
  }
  return sum === total ? rows : null;
}

function normalizeBusiness(raw: unknown): BusinessSummary | null {
  if (!raw || typeof raw !== "object") return null;
  const b = asObj(raw);
  const covered = intOrNull(b.covered_today);
  const due = intOrNull(b.expected_missing);
  const missing = intOrNull(b.estimate_missing);
  const count = intOrNull(b.marked_count);
  if (covered === null || covered < 0 || due === null || due < 0 || missing === null || missing < 0 ||
      count === null || count < 0 || typeof b.statement_complete !== "boolean") return null;
  return {
    covered_today: covered,
    history_missing: intOrNull(b.history_missing),
    pause_missing: intOrNull(b.pause_missing),
    paid_organizations: intOrNull(b.paid_organizations),
    covered_without_organization: intOrNull(b.covered_without_organization),
    expected_missing: due,
    annual_minor: intOrNull(b.annual_minor),
    estimated_month_minor: intOrNull(b.estimated_month_minor),
    estimated_debt_minor: intOrNull(b.estimated_debt_minor),
    estimate_missing: missing,
    marked_minor: intOrNull(b.marked_minor),
    marked_count: count,
    statement_minor: intOrNull(b.statement_minor),
    statement_complete: b.statement_complete,
    statement_daily: b.statement_complete && intOrNull(b.unassigned_minor) === 0
      ? normalizeStatementDaily(b.statement_daily, intOrNull(b.statement_minor)) : null,
    unassigned_minor: intOrNull(b.unassigned_minor),
    difference_minor: intOrNull(b.difference_minor),
  };
}

export function normalizeFinCommerceSummary(raw: unknown): FinCommerceSummary | null {
  if (!raw || typeof raw !== "object") return null;
  const o = asObj(raw);
  const paying = intOrNull(o.paying);
  const monthly = intOrNull(o.mrr_minor);
  const expected = intOrNull(o.expected_30d_minor);
  const missing = intOrNull(o.price_missing);
  const internal = intOrNull(o.internal);
  if (paying === null || paying < 0 || monthly === null || monthly < 0 || expected === null || expected < 0 ||
      missing === null || missing < 0 || missing > paying || internal === null || internal < 0) return null;
  return {
    paying, mrr_minor: monthly, avg_minor: intOrNull(o.avg_minor),
    expected_30d_minor: expected, price_missing: missing, internal,
    business: normalizeBusiness(o.business),
  };
}

export function normalizeFinClients(raw: unknown): FinClientList {
  const r = asObj(raw);
  if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  return {
    total: countOr0(r.total),
    active: countOr0(r.active),
    status_unset: countOr0(r.status_unset),
    paid_now: countOr0(r.paid_now),
    expiring: countOr0(r.expiring),
    expired: countOr0(r.expired),
    upcoming: countOr0(r.upcoming),
    no_data: countOr0(r.no_data),
    today: str(r.today),
    commerce: normalizeFinCommerceSummary(r.commerce),
    items: r.items.map((x) => normalizeFinClientBase(asObj(x))),
  };
}

export function normalizeFinClientCard(raw: unknown): FinClientCard {
  const r = asObj(raw);
  if (!Array.isArray(r.payments)) throw new ApiRequestError("bad_response", 502);
  return {
    ...normalizeFinClientBase(r),
    payments: r.payments.map(normalizeClientPayment),
    candidates: Array.isArray(r.candidates) ? r.candidates.map(normalizeFinTx) : [],
    today: str(r.today),
  };
}

export function normalizeReconciliation(raw: unknown): Reconciliation {
  const r = asObj(raw);
  const part = (v: unknown) => {
    const o = asObj(v);
    return { total: countOr0(o.total), items: Array.isArray(o.items) ? o.items : [] };
  };
  const waiting = part(r.waiting);
  const noPeriod = part(r.no_period);
  const mismatch = part(r.mismatch);
  return {
    waiting: { total: waiting.total, items: waiting.items.map(normalizeClientPayment) },
    no_period: {
      total: noPeriod.total,
      items: noPeriod.items.map((x) => ({ ...normalizeFinTx(x), client_id: str(asObj(x).client_id), client_name: str(asObj(x).client_name) })),
    },
    mismatch: { total: mismatch.total, items: mismatch.items.map(normalizeClientPayment) },
  };
}

const WP_STATUSES = ["not_connected", "connected", "action_required", "revoked"] as const;

/** Подключение Telegram в работе. Незнакомое состояние: подключения в работе нет, владелец получит новый код. */
function telegramPending(raw: unknown): TelegramPending | null {
  if (!raw) return null;
  const r = asObj(raw);
  if (typeof r.expires_at !== "string") return null;
  if (r.state === "waiting") return { state: "waiting", expires_at: r.expires_at };
  if (r.state !== "found" || typeof r.found_at !== "string") return null;
  return { state: "found", expires_at: r.expires_at, found_at: r.found_at, channel: strOrNull(r.channel), channel_title: strOrNull(r.channel_title), site: strOrNull(r.site) };
}

/** Версия подключения (types.ts, Connection.version). Старый сервер ее не присылает: поля нет. */
const versionOf = (r: Record<string, unknown>): { version?: string } => (typeof r.version === "string" ? { version: r.version } : {});
/** Отключить то подключение, которое показано. Версия неизвестна (старый сервер): без сверки. */
const ifShown = (path: string, expected?: string | null): string => (expected ? `${path}?expected=${encodeURIComponent(expected)}` : path);

/** Сообщество ВКонтакте: только известные поля, адрес сообщества уходит в href. */
export function normalizeVk(raw: unknown): VkAccess {
  const r = asObj(raw);
  if (r.status !== "none" && r.status !== "active" && r.status !== "needs_action") {
    throw new ApiRequestError("unexpected", 502);
  }
  return {
    ...versionOf(r), status: r.status, reason: strOrNull(r.reason), group: strOrNull(r.group),
    group_url: typeof r.group_url === "string" && r.group_url.startsWith("https://vk.com/") ? r.group_url : null,
    checked_at: strOrNull(r.checked_at), autopost: r.autopost === true, available: r.available === true,
    consent_version: typeof r.consent_version === "string" ? r.consent_version : "",
    problem: strOrNull(r.problem),
  };
}

/** Профиль Threads: только известные поля, адрес профиля уходит в href. */
export function normalizeThreads(raw: unknown): ThreadsAccess {
  const r = asObj(raw);
  if (r.status !== "none" && r.status !== "active" && r.status !== "needs_action") {
    throw new ApiRequestError("unexpected", 502);
  }
  return {
    ...versionOf(r), status: r.status, reason: strOrNull(r.reason), profile: strOrNull(r.profile),
    profile_url: typeof r.profile_url === "string" && r.profile_url.startsWith("https://www.threads.com/@") ? r.profile_url : null,
    checked_at: strOrNull(r.checked_at), autopost: r.autopost === true, available: r.available === true, ready: r.ready === true,
    consent_version: typeof r.consent_version === "string" ? r.consent_version : "",
    problem: strOrNull(r.problem),
  };
}

/** Адрес входа: туда уходит человек, поэтому только сам Threads. */
function threadsUrl(raw: unknown): { url: string } {
  const url = asObj(raw).url;
  if (typeof url !== "string" || !url.startsWith("https://threads.com/")) throw new ApiRequestError("unexpected", 502);
  return { url };
}

/** Принимаем только известные поля. Неизвестный статус не считаем отсутствием подключения. */
export function normalizeTelegram(raw: unknown): TelegramAccess {
  const r = asObj(raw);
  if (r.status !== "none" && r.status !== "active" && r.status !== "needs_action") {
    throw new ApiRequestError("unexpected", 502);
  }
  return {
    ...versionOf(r), status: r.status, reason: strOrNull(r.reason), bot: strOrNull(r.bot),
    // адрес уходит в href: только Telegram, что бы ни прислал сервер
    add_url: typeof r.add_url === "string" && r.add_url.startsWith("https://t.me/") ? r.add_url : null,
    channel: strOrNull(r.channel), channel_title: strOrNull(r.channel_title), checked_at: strOrNull(r.checked_at),
    pending: telegramPending(r.pending), autopost: r.autopost === true,
    autopost_version: strOrNull(r.autopost_version), site: strOrNull(r.site),
    consent_version: typeof r.consent_version === "string" ? r.consent_version : "",
    problem: strOrNull(r.problem),
  };
}

const isId = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v > 0;

function wpSection(raw: unknown): WordPressSectionChoice | null {
  if (!raw || typeof raw !== "object") return null;
  const s = raw as Record<string, unknown>;
  return { source: s.source === "auto" || s.source === "manual" ? s.source : null, id: isId(s.id) ? s.id : null, name: strOrNull(s.name) };
}

function wpSections(raw: unknown): WordPressSection[] | null {
  if (!Array.isArray(raw)) return null;
  return raw.filter((s): s is Record<string, unknown> => Boolean(s) && typeof s === "object").filter((s) => isId(s.id) && typeof s.name === "string")
    .map((s) => ({ id: s.id as number, name: s.name as string, count: typeof s.count === "number" ? s.count : 0 }));
}

/** Ответ доступа к WordPress: копируем только известные поля, пароль до экрана не дойдет, даже если сервер его по ошибке пришлет. Неизвестный статус = not_connected. */
export function normalizeWordPress(raw: unknown): WordPressAccess {
  const r = asObj(raw);
  const status = (WP_STATUSES as readonly unknown[]).includes(r.status) ? (r.status as WordPressAccess["status"]) : "not_connected";
  return {
    ...versionOf(r),
    status,
    site_url: strOrNull(r.site_url),
    username: strOrNull(r.username),
    can_reconcile: r.can_reconcile === true,
    can_retire: r.can_retire === true,
    app_password_confirmed: r.app_password_confirmed === true,
    reason: strOrNull(r.reason),
    checked_at: strOrNull(r.checked_at),
    updated_at: strOrNull(r.updated_at),
    section: wpSection(r.section),
    sections: wpSections(r.sections),
    ...(strOrNull(r.problem) ? { problem: strOrNull(r.problem) } : {}),
  };
}

const REPO_STATUSES = ["none", "no_format", "active", "needs_action"] as const;

/** Ответ доступа к репозиторию сайта: копируем только известные поля, токен до экрана не дойдет, даже если сервер его по ошибке пришлет. Неизвестный статус = none. */
export function normalizeRepoAccess(raw: unknown): RepoAccess {
  const r = asObj(raw);
  const status = (REPO_STATUSES as readonly unknown[]).includes(r.status) ? (r.status as RepoAccess["status"]) : "none";
  const f = r.format && typeof r.format === "object" ? (r.format as Record<string, unknown>) : null;
  return {
    status,
    reason: strOrNull(r.reason),
    ...versionOf(r),
    repo: status === "none" ? null : strOrNull(r.repo),
    token_mask: status === "none" ? null : strOrNull(r.token_mask),
    expires_at: strOrNull(r.expires_at),
    checked_at: strOrNull(r.checked_at),
    format: f ? { dir: strOrNull(f.dir), url: strOrNull(f.url) } : null,
    format_source: r.format_source === "contract" || r.format_source === "detect" || r.format_source === "admin" ? r.format_source : null,
    proposal: status === "none" ? null : normalizeRepoProposal(r.proposal),
    consent_version: typeof r.consent_version === "string" ? r.consent_version : "",
    // нет поля: считаем подтвержденным (старый сервер), иначе кабинет просил бы подтвердить то, чего сервер не знает
    consent_current: status === "none" ? true : r.consent_current !== false,
    auto_merge: status !== "none" && r.auto_merge === true,
    auto_merge_outdated: status !== "none" && r.auto_merge_outdated === true,
    auto_merge_unenforced: status !== "none" && r.auto_merge_unenforced === true,
    auto_merge_version: typeof r.auto_merge_version === "string" ? r.auto_merge_version : "",
    method: status === "none" ? null : r.method === "app" || r.method === "token" ? r.method : null,
    app_available: r.app_available === true,
    app_consent_version: typeof r.app_consent_version === "string" ? r.app_consent_version : "",
    app_page: normalizeAppPage(r.app_page),
  };
}

/** Предложение формата: строгий разбор, неизвестное значение = null, без хэша и времени предложения нет. */
export function normalizeRepoProposal(raw: unknown): RepoFormatProposal | null {
  if (!raw || typeof raw !== "object") return null;
  const p = raw as Record<string, unknown>;
  const hash = strOrNull(p.hash);
  const proposed = strOrNull(p.proposed_at);
  if (!hash || !proposed) return null;
  const confidence = p.confidence === "high" || p.confidence === "team" ? p.confidence : "team"; // неизвестная уверенность: подтверждать нельзя
  const sample = strOrNull(p.sample_url);
  return {
    proposed_at: proposed,
    hash,
    source: p.source === "contract" || p.source === "detect" ? p.source : null,
    confidence,
    reasons: Array.isArray(p.reasons) ? p.reasons.filter((x): x is string => typeof x === "string").slice(0, 20).map((x) => x.slice(0, 40)) : [],
    product_code: p.product_code === true,
    dir: strOrNull(p.dir),
    file: strOrNull(p.file),
    url: strOrNull(p.url),
    body: p.body === "html" || p.body === "markdown" ? p.body : null,
    sample_url: sample && sample.length <= 500 && /^https:\/\/[^\s<>"']+$/.test(sample) ? sample : null,
    needs_article: p.needs_article === true, // нет поля (старый сервер): как раньше, разбирает команда
    stale: p.stale === true,
  };
}

/** Страница приложения: только https://github.com/apps/<имя> с именем GitHub (до 34 знаков). Иное не показываем ссылкой. */
export function normalizeAppPage(v: unknown): string | null {
  return typeof v === "string" && /^https:\/\/github\.com\/apps\/[a-z0-9-]{1,34}$/.test(v) ? v : null;
}

export function normalizeGithubChoices(raw: unknown): GithubAppChoices {
  const r = asObj(raw);
  return { items: normalizeGithubChoiceItems(r.items), more: r.more === true, wholeAccount: r.whole_account === true, hidden: r.hidden === true };
}

function normalizeGithubChoiceItems(items: unknown): GithubAppChoice[] {
  if (!Array.isArray(items)) return [];
  const out: GithubAppChoice[] = [];
  for (const x of items) {
    const o = asObj(x);
    const repo = strOrNull(o.repo);
    if (!Number.isSafeInteger(o.installation_id) || !Number.isSafeInteger(o.repository_id) || !repo || !/^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/.test(repo)) continue;
    out.push({ installation_id: o.installation_id as number, repository_id: o.repository_id as number, repo, account: strOrNull(o.account) ?? repo.split("/")[0], ...(o.names_site === true ? { names_site: true } : {}) });
  }
  return out;
}

export function normalizePublishing(raw: unknown): PublishingState {
  const r = asObj(raw);
  const lim = asObj(r.limits);
  const site = r.site ? asObj(r.site) : null;
  const paused = r.paused ? asObj(r.paused) : null;
  return {
    site: site ? { url: str(site.url), engine: str(site.engine) } : null,
    paused: paused
      ? { at: str(paused.at), reason: str(paused.reason), by: paused.by === "client" || paused.by === "admin" ? paused.by : null }
      : null,
    limits: { site_per_day: countOr0(lim.site_per_day), channel_per_day: countOr0(lim.channel_per_day) },
    channels: Array.isArray(r.channels)
      ? r.channels.map((x) => {
          const o = asObj(x);
          const counts: Record<string, number> = {};
          for (const [k, v] of Object.entries(asObj(o.counts))) counts[k] = countOr0(v);
          return { channel: str(o.channel), counts };
        })
      : [],
  };
}

const DELETION_STATUSES: DeletionStatus[] = ["new", "approved", "done", "declined", "withdrawn"];
const delStatus = (v: unknown): DeletionStatus => {
  if (DELETION_STATUSES.includes(v as DeletionStatus)) return v as DeletionStatus;
  throw new ApiRequestError("bad_response", 502);
};

export function normalizeDeletionState(raw: unknown): DeletionState {
  const r = asObj(raw);
  const q = r.request ? asObj(r.request) : null;
  return {
    request: q
      ? {
          status: delStatus(q.status),
          created_at: str(q.created_at),
          due_on: str(q.due_on),
          decided_at: strOrNull(q.decided_at),
          note: strOrNull(q.note),
          can_withdraw: q.can_withdraw === true,
        }
      : null,
    response_working_days: countOr0(r.response_working_days),
    backup_retention_days: countOr0(r.backup_retention_days),
  };
}

export function normalizeAdminDeletion(raw: unknown): AdminDeletion {
  const r = asObj(raw);
  return {
    id: reqId(r.id),
    number: str(r.number),
    client_id: strOrNull(r.client_id),
    client_name: strOrNull(r.client_name),
    status: delStatus(r.status),
    created_at: str(r.created_at),
    due_on: str(r.due_on),
    overdue: r.overdue === true,
    decided_at: strOrNull(r.decided_at),
    note: strOrNull(r.note),
    client_ref: strOrNull(r.client_ref),
    brief_copies: countOr0(r.brief_copies),
    overdue_from: strOrNull(r.overdue_from),
    decision_due_on: strOrNull(r.decision_due_on),
    delete_by: strOrNull(r.delete_by),
    delete_near: r.delete_near === true,
    hold: normalizeHold(r.hold),
  };
}

const HOLD_PROCESSES: readonly HoldProcess[] = ["publisher", "site_edit", "indexnow", "generation", "import", "metrika", "webmaster", "google", "article_results", "token_health", "notify", "reports"];
const holdProcesses = (v: unknown): HoldProcess[] => (Array.isArray(v) ? v.filter((x): x is HoldProcess => HOLD_PROCESSES.includes(x as HoldProcess)) : []);

/** Блок остановки у действующей заявки. Неизвестные коды процессов отбрасываются: на экран идут только подписи из закрытого списка. */
export function normalizeHold(raw: unknown): DeletionHold | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  return {
    reason: strOrNull(r.reason),
    level: r.level === "light" || r.level === "full" ? r.level : null,
    stopped: holdProcesses(r.stopped),
    running: holdProcesses(r.running),
  };
}

export function normalizeAdminDeletionList(raw: unknown): AdminDeletionList {
  const r = asObj(raw);
  const c = asObj(r.counts);
  return {
    counts: { new: countOr0(c.new), approved: countOr0(c.approved), done: countOr0(c.done), declined: countOr0(c.declined), withdrawn: countOr0(c.withdrawn) },
    response_working_days: countOr0(r.response_working_days),
    can_decide: r.can_decide === true,
    items: Array.isArray(r.items) ? r.items.map(normalizeAdminDeletion) : [],
  };
}

const ATTENTION_CHANNELS: readonly AttentionChannel[] = ["site", "tg", "max", "vk", "ok", "dzen", "threads"];
const ATTENTION_STATUSES: readonly AttentionPublicationStatus[] = ["unknown", "failed", "awaiting"];
const ATTENTION_ACTIONS: readonly AttentionAction[] = ["published", "not_published", "failed", "retry", "retry_confirmed"];

/** Строка «Ждет решения»: неизвестный канал или статус отбрасывает всю строку, неизвестные действия по одному. */
export function normalizeManualMarks(raw: unknown): ManualMark[] {
  const rows = asObj(raw).items;
  return (Array.isArray(rows) ? rows : []).flatMap((x) => {
    const r = x && typeof x === "object" ? asObj(x) : {};
    const channel = ATTENTION_CHANNELS.find((ch) => ch === r.channel);
    return channel && str(r.id) ? [{ id: str(r.id), title: str(r.title), channel, url: strOrNull(r.url), published_at: strOrNull(r.published_at) }] : [];
  });
}

function normalizeAttentionPublication(raw: unknown): AdminAttentionPublication | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (typeof r.id !== "string" || !r.id || typeof r.client_id !== "string" || !r.client_id) return null;
  if (!ATTENTION_CHANNELS.includes(r.channel as AttentionChannel) || !ATTENTION_STATUSES.includes(r.status as AttentionPublicationStatus)) return null;
  return {
    id: r.id,
    client_id: r.client_id,
    client_name: str(r.client_name),
    client_slug: str(r.client_slug),
    site_url: strOrNull(r.site_url),
    article_id: str(r.article_id),
    article_slug: str(r.article_slug),
    title: str(r.title),
    channel: r.channel as AttentionChannel,
    status: r.status as AttentionPublicationStatus,
    reason: str(r.reason),
    needs_human: r.needs_human === true,
    maybe_posted: r.maybe_posted === true,
    attempts: countOr0(r.attempts),
    attempt_started_at: strOrNull(r.attempt_started_at),
    updated_at: str(r.updated_at),
    url: strOrNull(r.url),
    actions: Array.isArray(r.actions) ? r.actions.filter((a): a is AttentionAction => ATTENTION_ACTIONS.includes(a as AttentionAction)) : [],
  };
}

function normalizeAttentionArticle(raw: unknown): AdminAttentionArticle | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (typeof r.id !== "string" || !r.id || typeof r.client_id !== "string" || !r.client_id) return null;
  if (r.status !== "revision_requested" && r.status !== "rejected") return null;
  return {
    id: r.id,
    client_id: r.client_id,
    client_name: str(r.client_name),
    client_slug: str(r.client_slug),
    slug: str(r.slug),
    title: str(r.title),
    status: r.status,
    comment: str(r.comment),
    comment_pii: Array.isArray(r.comment_pii) ? r.comment_pii.filter((x): x is string => typeof x === "string") : [],
    content_sha256: str(r.content_sha256),
    updated_at: str(r.updated_at),
  };
}

const BLOG_FILE_KINDS: BlogFileKind[] = ["new", "edit", "delete"];

function normalizeBlogFile(raw: unknown): AdminBlogFile | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (typeof r.id !== "string" || !r.id || typeof r.client_id !== "string" || !r.client_id) return null;
  if (!BLOG_FILE_KINDS.includes(r.kind as BlogFileKind)) return null;
  return {
    id: r.id,
    client_id: r.client_id,
    client_name: str(r.client_name),
    client_slug: str(r.client_slug),
    repo: str(r.repo),
    path: str(r.path),
    kind: r.kind as BlogFileKind,
    base_sha: str(r.base_sha),
    blob_sha: str(r.blob_sha),
    first_seen_at: str(r.first_seen_at),
    last_seen_at: str(r.last_seen_at),
    history_url: str(r.history_url),
  };
}

function normalizeAttentionFormat(raw: unknown): AdminAttentionFormat | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  if (!str(r.client_id) || !Array.isArray(r.reasons)) return null;
  return {
    client_id: str(r.client_id),
    client_name: str(r.client_name),
    site_url: strOrNull(r.site_url),
    reasons: r.reasons.filter((x): x is string => typeof x === "string"),
    has_format: r.has_format === true,
    since: str(r.since),
  };
}

function normalizeOldPrices(raw: unknown): AdminOldPrices | null {
  if (!raw || typeof raw !== "object") return null;
  const r = asObj(raw);
  // отпечаток цен уходит обратно с решением: без него строку не решить
  if (!str(r.id) || !str(r.client_id) || typeof r.prices !== "string") return null;
  const texts = (x: unknown) => (Array.isArray(x) ? x.filter((t): t is string => typeof t === "string") : []);
  return {
    id: str(r.id),
    client_id: str(r.client_id),
    client_name: str(r.client_name),
    site_url: strOrNull(r.site_url),
    title: str(r.title),
    url: strOrNull(r.url),
    since: strOrNull(r.since),
    places: texts(r.places),
    brief_prices: texts(r.brief_prices),
    prices: r.prices,
  };
}

export function normalizeMailNotify(raw: unknown): MailNotify {
  const r = asObj(raw);
  return { available: r.available === true, address: str(r.address) || null, on: r.on === true, reports: r.reports === true, reports_on: r.reports_on === true, asked: r.asked !== false };
}

export function normalizeAdminAttention(raw: unknown): AdminAttention {
  const r = asObj(raw);
  const c = asObj(r.counts);
  const nonNull = <T,>(x: T | null): x is T => x !== null;
  const exhausted = Array.isArray(r.exhausted) ? r.exhausted.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const row = asObj(item);
    if (!str(row.client_id) || !str(row.slug) || !str(row.title)) return [];
    return [{ client_id: str(row.client_id), client_name: str(row.client_name), slug: str(row.slug), title: str(row.title) }];
  }) : [];
  const nonNullRows = <T,>(rows: unknown, one: (row: unknown) => T | null) => (Array.isArray(rows) ? rows.map(one).filter(nonNull) : []);
  const publications = nonNullRows(r.publications, normalizeAttentionPublication);
  const articles = nonNullRows(r.articles, normalizeAttentionArticle);
  const files = nonNullRows(r.files, normalizeBlogFile);
  const formats = nonNullRows(r.formats, normalizeAttentionFormat);
  const old_prices = nonNullRows(r.old_prices, normalizeOldPrices);
  const dropped = [[r.publications, publications], [r.articles, articles], [r.files, files], [r.formats, formats], [r.old_prices, old_prices]]
    .some(([from, to]) => from !== undefined && (!Array.isArray(from) || from.length !== (to as unknown[]).length));
  return {
    ...(dropped || !completeCounts(c, ["unknown", "unknown_needs_human", "failed", "awaiting_needs_human", "revision_requested", "rejected", "blog_files", "formats"])
      || !Array.isArray(r.exhausted) || exhausted.length !== r.exhausted.length ? { counts_incomplete: true as const } : {}),
    publications,
    articles,
    exhausted,
    old_prices,
    files,
    formats,
    counts: {
      unknown: countOr0(c.unknown),
      unknown_needs_human: countOr0(c.unknown_needs_human),
      failed: countOr0(c.failed),
      awaiting_needs_human: countOr0(c.awaiting_needs_human),
      revision_requested: countOr0(c.revision_requested),
      rejected: countOr0(c.rejected),
      blog_files: countOr0(c.blog_files),
      formats: countOr0(c.formats),
    },
    limit: countOr0(r.limit),
  };
}

const FREQS: NotifyFrequency[] = ["daily1", "daily2", "daily3", "weekly"];
const KINDS: NotifyKind[] = ["published", "awaiting", "connections", "weekly_report", "monthly_report", "positions"];
const CHAT_TYPES = ["private", "group", "supergroup", "channel"] as const;
const CHAT_STATUSES = ["active", "stopped", "blocked", "unlinked"] as const;
const boolOrNull = (v: unknown): boolean | null => (typeof v === "boolean" ? v : null);
const countOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : null);

/** Чат оповещений команды: только известные поля. */
export function normalizeTeamAlertChat(raw: unknown): TeamAlertChat {
  const r = asObj(raw);
  const type = r.chat_type === "private" || r.chat_type === "group" || r.chat_type === "supergroup" ? r.chat_type : null;
  const linked = r.linked === true && type !== null;
  return {
    linked,
    chat_type: linked ? type : null,
    topic: linked ? countOrNull(r.topic) : null,
    chat_title: linked ? strOrNull(r.chat_title) : null,
    topic_name: linked ? strOrNull(r.topic_name) : null,
    topic_url: linked && /^https:\/\/t\.me\/c\/\d+\/\d+$/.test(str(r.topic_url)) ? str(r.topic_url) : null,
    linked_at: linked ? strOrNull(r.linked_at) : null,
    code_pending: r.code_pending === true,
    code_expires_at: r.code_pending === true ? strOrNull(r.code_expires_at) : null,
    env_fallback: r.env_fallback === true,
  };
}

/** Ссылки привязки: только адреса Telegram (t.me), любой другой адрес считается ошибкой ответа. */
export function normalizeBankIncome(raw: unknown): BankIncome {
  const r = asObj(raw);
  const checked = r.checked ? asObj(r.checked) : null; // есть только в ответе на сохранение токена
  if (typeof r.configured !== "boolean") throw new ApiRequestError("bad_response", 502);
  return {
    server_ip: strOrNull(r.server_ip) ?? "",
    configured: r.configured,
    key_hint: strOrNull(r.key_hint) ?? "",
    linked: r.linked === true,
    group: r.group === true,
    topic: countOrNull(r.topic),
    code_pending: r.code_pending === true,
    show_payer: r.show_payer === true,
    error: strOrNull(r.error),
    ok_at: strOrNull(r.ok_at),
    missed_since: strOrNull(r.missed_since),
    accounts: (Array.isArray(r.accounts) ? r.accounts : []).map((x) => {
      const a = asObj(x);
      return { key: strOrNull(a.key) ?? "", name: strOrNull(a.name) ?? "Счет", last4: strOrNull(a.last4) ?? "", error: strOrNull(a.error), picked: a.picked !== false, shown: (a.shown ?? a.picked) !== false, notify: (a.notify ?? a.picked) !== false };
    }),
    ...(checked ? { checked: { incomes: Number(checked.incomes) || 0, unclear: Number(checked.unclear) || 0, shape: strOrNull(checked.shape) ?? "" } } : {}),
    ...(r.chat_dropped === true ? { chat_dropped: true } : {}),
  };
}

/** Ссылка привязки личного чата. prefix: для чего код. */
function normalizeStartCode(raw: unknown, prefix: string): { link: string; expires_at: string } {
  const r = asObj(raw);
  const expires = strOrNull(r.expires_at);
  const m = typeof r.link === "string" ? /^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=([a-z]+-)[A-Za-z0-9_-]+$/.exec(r.link) : null;
  if (!m || m[1] !== prefix || !expires) throw new ApiRequestError("bad_response", 502);
  return { link: m[0], expires_at: expires };
}

export function normalizeBankCode(raw: unknown): BankCode {
  const code = normalizeStartCode(raw, "bank-");
  const group_link = code.link.replace("?start=", "?startgroup=");
  if (asObj(raw).group_link !== group_link) throw new ApiRequestError("bad_response", 502);
  return { ...code, group_link };
}
export const normalizeSiteBotCode = (raw: unknown) => normalizeStartCode(raw, "site-");

export function normalizeSiteBot(raw: unknown): SiteBotState {
  const r = asObj(raw);
  if (typeof r.linked !== "boolean") throw new ApiRequestError("bad_response", 502);
  const bot = typeof r.bot === "string" && /^[A-Za-z0-9_]+$/.test(r.bot) ? r.bot : null;
  return { linked: r.linked, code_pending: r.code_pending === true, bot };
}

export function normalizeTeamAlertCode(raw: unknown): TeamAlertCode {
  const r = asObj(raw);
  const ok = (v: unknown) => typeof v === "string" && /^https:\/\/t\.me\/[A-Za-z0-9_]+\?(start|startgroup)=[A-Za-z0-9_-]+$/.test(v);
  const expires = strOrNull(r.expires_at);
  if (!ok(r.link) || !ok(r.group_link) || !expires) throw new ApiRequestError("bad_response", 502);
  return { link: r.link as string, group_link: r.group_link as string, expires_at: expires };
}

/** Канал в Дзене: адрес уходит в href, поэтому только https://dzen.ru/. */
export function normalizeDzen(raw: unknown): DzenAccess {
  const r = asObj(raw);
  return { url: typeof r.url === "string" && r.url.startsWith("https://dzen.ru/") ? r.url : null, telegram: strOrNull(r.telegram), setup: normalizeDzenSetup(r.setup ?? {}), ...(r.check ? { check: normalizeDzenCheck(r.check) } : {}) };
}

function normalizeDzenSetup(raw: unknown): DzenSetup {
  const r = asObj(raw);
  return {
    site: strOrNull(r.site), via: r.via === "blog" || r.via === "plugin" || r.via === "manual" ? r.via : null,
    tag: strOrNull(r.tag), tag_seen_at: strOrNull(r.tag_seen_at), site_confirmed: r.site_confirmed === true,
    subscribers: typeof r.subscribers === "number" ? r.subscribers : null,
    status: r.status === "sent" || r.status === "accepted" || r.status === "rejected" ? r.status : null, status_at: strOrNull(r.status_at),
    ask: DZEN_ASKS.find((a) => a === r.ask) ?? null,
  };
}

function normalizeDzenCheck(raw: unknown): DzenCheck {
  const r = asObj(raw);
  return {
    found: r.found === "seen" || r.found === "absent" ? r.found : "no_data",
    problem: r.problem === "no_plugin" || r.problem === "no_access" || r.problem === "paused" || r.problem === "forbidden" || r.problem === "failed" || r.problem === "busy" ? r.problem : null,
  };
}

const FEED_STATES: DzenFeed["state"][] = ["ok", "blog_wait", "not_found", "broken", "no_data", "no_site", "cyrillic"];
/** Лента для Дзена. Незнакомое состояние это «нет данных»: на нем заявку не предлагаем. Адрес уходит в href. */
export function normalizeDzenFeed(raw: unknown): DzenFeed {
  const r = asObj(raw), need = asObj(r.need);
  const n = (v: unknown, other: number) => (typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : other);
  const state = FEED_STATES.find((s) => s === r.state) ?? "no_data";
  const feed = typeof r.feed === "string" && r.feed.startsWith("https://") && URL.canParse(r.feed) ? r.feed : null;
  return {
    feed, managed: r.managed === true, plugin: r.plugin === true, state, items: n(r.items, 0), recent: n(r.recent, 0), bad: n(r.bad, 0),
    ready: r.ready === true && state === "ok" && feed !== null,
    need: { items: n(need.items, 10), recent: n(need.recent, 3), subscribers: n(need.subscribers, 10) },
  };
}

/** Чужой адрес вместо картинки на экран не пускаем. */
export function normalizeDzenAvatar(raw: unknown): DzenAvatar {
  const r = asObj(raw);
  if (typeof r.image !== "string" || !r.image.startsWith("data:image/png;base64,")) throw new ApiRequestError("bad_response", 200);
  return { image: r.image, source: r.source === "site" ? "site" : "letters" };
}

export function normalizeThreadsApp(raw: unknown): ThreadsAppState {
  const r = asObj(raw);
  return { configured: r.configured === true, app_id: strOrNull(r.app_id), updated_at: strOrNull(r.updated_at), redirect_uri: str(r.redirect_uri) };
}

/** Непонятный ответ это сбой, а не «запрета нет»: иначе блок молча пропал бы с экрана. */
export function normalizePublisherGuard(raw: unknown): PublisherGuard {
  const r = asObj(raw);
  if (typeof r.held !== "boolean" || !Array.isArray(r.missing_imports)) throw new ApiRequestError("bad_response", 502);
  const marks = asObj(r.imports);
  const mark = (source: ImportSource) => {
    const m = marks[source];
    return isRec(m) ? { started_at: str(m.started_at), missing: finiteOrNull(m.missing) ?? 0 } : null;
  };
  return {
    held: r.held, hold_since: strOrNull(r.hold_since), hold_reason: str(r.hold_reason), window_from: strOrNull(r.window_from),
    imports: { release: mark("release"), ext: mark("ext") },
    missing_imports: (["release", "ext"] as const).filter((x) => (r.missing_imports as unknown[]).includes(x)),
    restore_check: Object.values(asObj(r.restore_check)).reduce<number>((sum, n) => sum + (finiteOrNull(n) ?? 0), 0),
    unknown_needs_human: finiteOrNull(r.unknown_needs_human) ?? 0,
  };
}

export function normalizeVkKey(raw: unknown): VkKeyState {
  const r = asObj(raw);
  return { configured: r.configured === true, key_hint: str(r.key_hint), updated_at: strOrNull(r.updated_at) };
}

/** Ответ админки бота. Копирует только известные поля: даже если сервер по ошибке пришлет токен, до экрана он не дойдет. */
export function normalizeNotifyBot(raw: unknown): NotifyBot {
  const r = asObj(raw);
  if (r.configured !== true) return { configured: false, bot: null, key_hint: "", status: "unchecked", check_error: null, updated_at: null, webhook: null };
  let webhook: NotifyBotWebhook | null = null;
  if (r.webhook && typeof r.webhook === "object") {
    const w = r.webhook as Record<string, unknown>;
    const state = w.state === "ok" || w.state === "unavailable" || w.state === "key_unreadable" || w.state === "set" || w.state === "failed" ? w.state : "unavailable";
    webhook = {
      state,
      url_ours: boolOrNull(w.url_ours),
      pending_update_count: countOrNull(w.pending_update_count),
      last_error_at: strOrNull(w.last_error_at),
      last_error_message: strOrNull(w.last_error_message),
    };
  }
  const bot = str(r.bot);
  return {
    configured: true,
    bot: bot === "" ? null : bot,
    key_hint: str(r.key_hint),
    status: r.status === "ok" || r.status === "failed" ? r.status : "unchecked",
    check_error: strOrNull(r.check_error),
    updated_at: strOrNull(r.updated_at),
    webhook,
  };
}

export function normalizeNotifyChat(raw: unknown): NotifyChat {
  const r = asObj(raw);
  const status = (CHAT_STATUSES as readonly string[]).includes(r.status as string) ? (r.status as NotifyChat["status"]) : "blocked";
  return {
    id: reqId(r.id),
    chat_type: (CHAT_TYPES as readonly string[]).includes(r.chat_type as string) ? (r.chat_type as NotifyChat["chat_type"]) : "private",
    title: strOrNull(r.title),
    status,
    status_reason: strOrNull(r.status_reason),
    needs_relink: r.needs_relink === true || status === "blocked" || status === "stopped",
    frequency: FREQS.includes(r.frequency as NotifyFrequency) ? (r.frequency as NotifyFrequency) : "daily1",
    kinds: stringList(r.kinds).filter((k): k is NotifyKind => KINDS.includes(k as NotifyKind)),
    consent_at: strOrNull(r.consent_at),
    paused: r.paused === true,
    linked_at: str(r.linked_at),
    last_sent_at: strOrNull(r.last_sent_at),
  };
}

/** Ответ списка целей: битая цель пропускается, число не число = предел по умолчанию (ничего не придумываем). */
export function normalizeLeadGoals(raw: unknown): LeadGoalsList {
  const r = asObj(raw);
  if (!Array.isArray(r.goals)) throw new ApiRequestError("bad_response", 502);
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  return {
    counter_id: str(r.counter_id),
    goals: r.goals.filter(isObj).filter((g) => typeof g.id === "string" && g.id !== "").map((g) => ({ id: str(g.id), name: str(g.name), type: str(g.type), chosen: g.chosen === true })),
    missing: stringList(r.missing),
    auto: r.auto === true,
    max: typeof r.max === "number" && Number.isFinite(r.max) && r.max > 0 ? r.max : 19,
  };
}

const HEALTH_STATUSES: HealthStatus[] = ["ok", "pending", "stale", "no_data", "error", "action_required", "not_connected"];
const finiteOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** Ответ здоровья сайта. Неизвестный статус = no_data (ничего не придумываем), число не число = null, не ноль. */
export function normalizeSiteHealth(raw: unknown): SiteHealth {
  const r = asObj(raw);
  if (!Array.isArray(r.sources)) throw new ApiRequestError("bad_response", 502);
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  // Битый элемент пропускается, а не роняет всю страницу: остальные источники остаются.
  const sources: HealthSource[] = r.sources.filter(isObj).map((o) => {
    const period = isObj(o.period) ? o.period : null;
    const known = HEALTH_STATUSES.includes(o.status as HealthStatus);
    return {
      key: str(o.key),
      title: str(o.title),
      origin: str(o.origin),
      status: known ? (o.status as HealthStatus) : "no_data",
      reason: strOrNull(o.reason),
      note: strOrNull(o.note),
      observed_at: known ? strOrNull(o.observed_at) : null,
      period: known && period && typeof period.from === "string" && typeof period.to === "string" ? { from: period.from, to: period.to } : null,
      // неизвестный статус: числа не показываем рядом с «Нет данных»
      items:
        known && Array.isArray(o.items)
          ? o.items.filter(isObj).map((it) => ({ key: str(it.key), label: str(it.label), value: finiteOrNull(it.value), text: strOrNull(it.text), unit: str(it.unit) }))
          : [],
    };
  });
  return { generated_at: str(r.generated_at), site: strOrNull(r.site), sources };
}

const isRec = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
/** Числа точки или окна: число не число = null («нет данных»), а не ноль. */
function numMap(v: unknown): Record<string, number | null> {
  if (!isRec(v)) return {};
  const out: Record<string, number | null> = {};
  for (const [k, x] of Object.entries(v)) out[k] = finiteOrNull(x);
  return out;
}
const metricList = (v: unknown) =>
  (Array.isArray(v) ? v.filter(isRec) : []).filter((m) => typeof m.key === "string" && m.key !== "").map((m) => ({ key: str(m.key), label: str(m.label), unit: str(m.unit) }));
const change = (v: unknown): MetricChange => (isRec(v) ? { delta: finiteOrNull(v.delta), pct: finiteOrNull(v.pct) } : { delta: null, pct: null });
const dateRange = (v: unknown): { from: string; to: string } | null => (isRec(v) && typeof v.from === "string" && typeof v.to === "string" ? { from: v.from, to: v.to } : null);
function metricWindow(v: unknown): MetricWindow | null {
  const range = dateRange(v);
  if (!isRec(v) || !range) return null;
  const opt = (k: string) => (typeof v[k] === "number" && Number.isInteger(v[k]) && (v[k] as number) >= 0 ? { [k]: v[k] as number } : {});
  return { ...range, days: intOr0(v.days), values: numMap(v.values), ...opt("days_missing"), ...opt("days_empty"), ...opt("days_backfilled"), ...(v.scale === "month" ? { scale: "month" as const } : {}) };
}
const knownStatus = (v: unknown): HealthStatus => (HEALTH_STATUSES.includes(v as HealthStatus) ? (v as HealthStatus) : "no_data");

/** Числа за период. Неизвестный статус = no_data без чисел: рядом с «нет данных» числа не показываем. */
export function normalizeMetricPeriods(raw: unknown, period: AnalyticsPeriod): MetricPeriods {
  const r = asObj(raw);
  if (typeof r.source !== "string") throw new ApiRequestError("bad_response", 502);
  const status = knownStatus(r.status);
  const ok = status === "ok";
  const changes = ok && isRec(r.changes) ? Object.fromEntries(Object.entries(r.changes).map(([k, v]) => [k, change(v)])) : null;
  return {
    source: str(r.source),
    title: str(r.title),
    origin: str(r.origin),
    period: r.period === "28" || r.period === "90" || r.period === "start" || r.period === "custom" ? r.period : period,
    status,
    reason: strOrNull(r.reason),
    metrics: metricList(r.metrics),
    current: ok ? metricWindow(r.current) : null,
    previous: ok ? metricWindow(r.previous) : null,
    changes,
    compare_reason: strOrNull(r.compare_reason),
    no_control: r.no_control === true ? true : r.no_control === false ? false : null,
    ...(typeof r.data_from === "string" && /^\d{4}-\d{2}-\d{2}$/.test(r.data_from) ? { data_from: r.data_from } : {}),
    days: HEALTH_STATUSES.includes(r.status as HealthStatus) ? metricDays(r.days) : [],
    previous_days: HEALTH_STATUSES.includes(r.status as HealthStatus) ? metricDays(r.previous_days) : [],
    ...(isRec(r.scope) ? { scope: scopeInfo(r.scope) } : {}),
    ...(isRec(r.baseline) ? { baseline: baseline(r.baseline) } : {}),
  };
}

/** Строка запроса периода «Аналитики»: даты только у custom, scope только не all (решение 879). */
function periodQuery(base: Record<string, string>, period: AnalyticsPeriod, range?: DateRange, scope?: MetricScope): string {
  const q = new URLSearchParams({ ...base, period });
  if (period === "custom" && range) { q.set("from", range.from); q.set("to", range.to); }
  if (scope && scope !== "all") q.set("scope", scope);
  return q.toString();
}

const SCOPES: MetricScope[] = ["all", "echo", "rest"];
/** Фильтр групп: незнакомое значение = группа не поддерживается (чисел все равно нет), а не «весь сайт». */
function scopeInfo(v: Record<string, unknown>): MetricScopeInfo {
  const um = Array.isArray(v.unsupported_metrics) ? v.unsupported_metrics.filter(isRec) : [];
  return {
    key: SCOPES.includes(v.key as MetricScope) ? (v.key as MetricScope) : "all",
    supported: v.supported !== false,
    reason: strOrNull(v.reason),
    text: strOrNull(v.text),
    basis: strOrNull(v.basis),
    unsupported_metrics: um.filter((m) => typeof m.key === "string").map((m) => ({ key: str(m.key), reason: str(m.reason) })),
    ...(typeof v.leads_reason === "string" ? { leads_reason: v.leads_reason } : {}),
    ...(v.articles !== undefined ? { articles: nonNegOrNull(v.articles) } : {}),
    ...(v.not_covered !== undefined ? { not_covered: nonNegOrNull(v.not_covered) } : {}),
    ...(v.data_from !== undefined ? { data_from: isoDay(v.data_from) } : {}),
    ...(v.data_to !== undefined ? { data_to: isoDay(v.data_to) } : {}),
  };
}

/** Исходный срез: числа только у ok; незнакомый статус = нет данных. */
function baseline(v: Record<string, unknown>): MetricBaseline {
  const ok = v.status === "ok" && isRec(v.values) && isRec(v.current);
  return {
    status: ok ? "ok" : "no_data",
    reason: strOrNull(v.reason),
    from: isoDay(v.from),
    to: isoDay(v.to),
    values: ok ? numMap(v.values) : null,
    current: ok ? numMap(v.current) : null,
    changes: ok && isRec(v.changes) ? Object.fromEntries(Object.entries(v.changes).map(([k, x]) => [k, change(x)])) : null,
  };
}

/** Отметки графика: без дня или статьи отбрасываются; незнакомый вид отбрасывается (не выдумываем подпись). */
export function normalizeChartMarkers(raw: unknown): ChartMarkers {
  const r = asObj(raw);
  const list = Array.isArray(r.markers) ? r.markers.filter(isRec) : [];
  return {
    status: r.status === "ok" ? "ok" : "no_data",
    reason: strOrNull(r.reason),
    from: isoDay(r.from),
    to: isoDay(r.to),
    truncated: r.truncated === true,
    markers: list
      .filter((m) => (m.kind === "publication" || m.kind === "optimization") && isoDay(m.day) !== null && typeof m.article_id === "string" && m.article_id !== "")
      .map((m) => ({
        kind: m.kind as ChartMarker["kind"],
        day: isoDay(m.day)!,
        title: strOrNull(m.title),
        url: strOrNull(m.url),
        article_id: str(m.article_id),
        field: m.kind === "optimization" && (m.field === "title" || m.field === "excerpt") ? m.field : null,
      })),
  };
}

const finite = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const system = (v: unknown): "yandex" | "google" => (v === "google" ? "google" : "yandex");
const TRENDS = ["up", "down", "flat", "small_base"] as const;
const CHANGE_CODES = ["volume", "leads", "position", "indexing"] as const;

/** Выводы за период. Пункт без текста или без чисел отбрасывается: показывать нечего, «нет данных» не подменяем нулем. */
export function normalizeInsights(raw: unknown, period: AnalyticsPeriod): Insights {
  const r = asObj(raw);
  if (!Array.isArray(r.changes) || !Array.isArray(r.actions)) throw new ApiRequestError("bad_response", 502);
  const changes: InsightChange[] = r.changes.filter(isRec).flatMap((c) => {
    const now = finite(c.now);
    const before = finite(c.before);
    const delta = finite(c.delta);
    const trend = TRENDS.find((t) => t === c.trend);
    const code = CHANGE_CODES.find((k) => k === c.code);
    if (now === null || before === null || delta === null || !trend || !code || typeof c.text !== "string") return [];
    return [{ code, source: str(c.source), system: system(c.system), metric: str(c.metric), label: str(c.label), now, before, delta,
      pct: finite(c.pct), trend, text: c.text, from: strOrNull(c.from), to: strOrNull(c.to) }];
  });
  const actions: InsightAction[] = r.actions.filter(isRec).flatMap((a) =>
    typeof a.text === "string" && (a.kind === "client" || a.kind === "check")
      ? [{ code: str(a.code), kind: a.kind, system: system(a.system), text: a.text, link: strOrNull(a.link), link_text: strOrNull(a.link_text) }]
      : []);
  const ctx = isRec(r.context) ? { articles_published: finite(r.context.articles_published) ?? 0, text: strOrNull(r.context.text) } : null;
  return {
    period: r.period === "28" || r.period === "90" || r.period === "start" || r.period === "custom" ? r.period : period,
    ...(isRec(r.range) && isoDay(r.range.from) && isoDay(r.range.to) ? { range: { from: isoDay(r.range.from)!, to: isoDay(r.range.to)! } } : {}),
    caption: str(r.caption),
    status: r.status === "ok" ? "ok" : "no_data",
    changes,
    not_compared: (Array.isArray(r.not_compared) ? r.not_compared : []).filter(isRec).flatMap((m) =>
      typeof m.text === "string" ? [{ source: str(m.source), system: system(m.system), title: str(m.title), reason: str(m.reason), status: m.status === "error" ? "error" as const : "no_data" as const, text: m.text }] : []),
    context: ctx,
    actions,
    google_hidden: r.google_hidden === true,
    nothing_to_do: r.nothing_to_do === true,
  };
}

const homeStatus = (v: unknown): HomeStatus => (v === "ok" || v === "partial" ? v : "no_data");
const nonNeg = (v: unknown): number | null => {
  const n = finite(v);
  return n === null || n < 0 ? null : n;
};

const RELEASE_STOPS: ReleaseStop[] = ["held", "paused", "place", "setup", "index", "publisher", "merge"];
const QUEUE_STATES = ["scheduled", "awaiting_merge", "in_progress"] as const;

/** Сводка Главной (решение 880). Неизвестное или битое поле это null («нет данных»), а не ноль. */
export function normalizeHomeResults(raw: unknown, period: MetricPeriod): HomeResults {
  const r = asObj(raw);
  if (!isRec(r.work) || !isRec(r.results)) throw new ApiRequestError("bad_response", 502);
  const w = r.work;
  const pub = asObj(w.published);
  const ins = asObj(w.in_search);
  const ya = asObj(ins.yandex);
  const g = asObj(ins.google);
  const imp = asObj(w.improved);
  const res = r.results;
  const yr = asObj(res.yandex);
  const pl = asObj(r.planned);
  const month = isRec(pl.month) && typeof pl.month.from === "string" && typeof pl.month.to === "string"
    ? { from: pl.month.from, to: pl.month.to, due: nonNeg(pl.month.due), published: nonNeg(pl.month.published), remaining: nonNeg(pl.month.remaining) }
    : null;
  const done: HomeDone[] = (Array.isArray(r.done) ? r.done : []).filter(isRec).flatMap((d): HomeDone[] => {
    if (typeof d.day !== "string") return [];
    if (d.kind === "published" && typeof d.title === "string") return [{ kind: "published", day: d.day, title: d.title, url: strOrNull(d.url), channels: stringList(d.channels) }];
    if (d.kind === "improved") return [{ kind: "improved", day: d.day, title: strOrNull(d.title), field: str(d.field) }];
    if (d.kind === "plan_approved" && finite(d.version) !== null) return [{ kind: "plan_approved", day: d.day, version: finite(d.version) as number }];
    return [];
  });
  return {
    period: r.period === "28" || r.period === "90" || r.period === "start" ? r.period : period,
    from: strOrNull(r.from), to: strOrNull(r.to), reason: strOrNull(r.reason), started_on: strOrNull(r.started_on), today: str(r.today),
    work: {
      published: { period: nonNeg(pub.period), site: nonNeg(pub.site), total: nonNeg(pub.total) ?? 0 },
      in_search: {
        yandex: { status: homeStatus(ya.status), reason: strOrNull(ya.reason), in_search: nonNeg(ya.in_search), checked: nonNeg(ya.checked), total: nonNeg(ya.total) ?? 0, checked_at: strOrNull(ya.checked_at), source: str(ya.source, "Яндекс Вебмастер") },
        google: { status: homeStatus(g.status), reason: strOrNull(g.reason), shown: nonNeg(g.shown), checked: nonNeg(g.checked), total: nonNeg(g.total) ?? 0, source: str(g.source, "Google Search Console") },
      },
      improved: { status: homeStatus(imp.status), reason: strOrNull(imp.reason), period: nonNeg(imp.period), total: nonNeg(imp.total) },
    },
    results: {
      articles: normalizeArticlesContribution(res.articles, period),
      yandex: { status: homeStatus(yr.status), reason: strOrNull(yr.reason), impressions: nonNeg(yr.impressions), clicks: nonNeg(yr.clicks), days: nonNeg(yr.days), days_total: nonNeg(yr.days_total), from: strOrNull(yr.from), to: strOrNull(yr.to), source: str(yr.source, "Яндекс Вебмастер") },
    },
    history: (Array.isArray(r.history) ? r.history : []).filter(isRec).flatMap((m) =>
      typeof m.month === "string" && nonNeg(m.published) !== null && nonNeg(m.cumulative) !== null
        ? [{ month: m.month, published: nonNeg(m.published) as number, cumulative: nonNeg(m.cumulative) as number, before: nonNeg(m.before) }]
        : []),
    done,
    done_total: nonNeg(r.done_total) ?? done.length,
    planned: {
      month,
      package: pl.package === true,
      queue: (Array.isArray(pl.queue) ? pl.queue : []).filter(isRec).flatMap((q) =>
        typeof q.title === "string" ? [{ title: q.title, state: QUEUE_STATES.find((s) => s === q.state) ?? "in_progress", after: strOrNull(q.after), ...(q.waits_numbers === true ? { waits_numbers: true } : {}), ...(RELEASE_STOPS.includes(q.stopped as ReleaseStop) ? { stopped: q.stopped as ReleaseStop } : {}) }] : []),
      queue_total: nonNeg(pl.queue_total) ?? 0,
      revising: nonNeg(pl.revising) ?? 0,
      edits_waiting: nonNeg(pl.edits_waiting) ?? 0,
    },
    google_hidden: r.google_hidden === true,
    outlook: strOrNull(r.outlook),
  };
}

/**
 * Дни ряда графика (Issue #808). День без даты отбрасывается; неизвестное состояние или день без чисел это пропуск
 * (values null, state missing), а не ноль. Дни по порядку, без повторов.
 */
function metricDays(v: unknown): MetricDay[] {
  if (!Array.isArray(v)) return [];
  const seen = new Set<string>();
  const out: MetricDay[] = [];
  for (const d of v) {
    if (!isRec(d) || typeof d.day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(d.day) || seen.has(d.day)) continue;
    seen.add(d.day);
    const values = d.state === "ok" && isRec(d.values) ? numMap(d.values) : null;
    const has = values !== null && Object.values(values).some((x) => x !== null);
    out.push({ day: d.day, state: has ? "ok" : d.state === "empty" ? "empty" : "missing", values: has ? values : null });
  }
  return out.sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0));
}

const FRESH_STATUSES: FreshStatus[] = [...HEALTH_STATUSES, "not_supported"];
function freshDay(v: unknown): MetricDay | null {
  const [d] = metricDays([v]);
  return d ?? null;
}

/** Оперативные числа (решение 937). Неизвестный статус = no_data, битое число = null (не ноль), чисел у закрытого нет. */
export function normalizeFreshNumbers(raw: unknown): FreshNumbers {
  const r = asObj(raw);
  if (!Array.isArray(r.sources)) throw new ApiRequestError("bad_response", 502);
  const sources: FreshSource[] = r.sources.filter(isRec).filter((o) => typeof o.source === "string").map((o) => {
    const known = FRESH_STATUSES.includes(o.status as FreshStatus);
    const status: FreshStatus = known ? (o.status as FreshStatus) : "no_data";
    // числа только у ok и no_data (дни без строк); незнакомый статус: чисел рядом с «нет данных» не показываем
    const shows = known && (status === "ok" || status === "no_data");
    const w = isRec(o.week) ? o.week : null;
    const lag = typeof o.lag_days === "number" && Number.isInteger(o.lag_days) && o.lag_days >= 0 ? o.lag_days : 0;
    return {
      source: str(o.source),
      title: str(o.title),
      origin: str(o.origin),
      status,
      reason: strOrNull(o.reason),
      preliminary: o.preliminary !== false,
      fetched_at: shows ? strOrNull(o.fetched_at) : null,
      lag_days: lag,
      settled_through: isoDay(o.settled_through),
      latest_settled_day: isoDay(o.latest_settled_day),
      metrics: metricList(o.metrics),
      today: shows ? freshDay(o.today) : null,
      yesterday: shows ? freshDay(o.yesterday) : null,
      week: shows && w ? { values: numMap(w.values), days: intOr0(w.days), days_with_data: intOr0(w.days_with_data), from_day: isoDay(w.from_day) } : null,
      days: shows ? metricDays(o.days) : [],
      last_error: strOrNull(o.last_error),
    };
  });
  return { today: str(r.today), generated_at: str(r.generated_at), refreshing: r.refreshing === true, sources };
}

/** Ряд по дням. Точка без чисел или с битыми числами = пропуск (values null), а не ноль. */
export function normalizeMetricSeries(raw: unknown): MetricSeries {
  const r = asObj(raw);
  if (typeof r.source !== "string" || !Array.isArray(r.points)) throw new ApiRequestError("bad_response", 502);
  const status = knownStatus(r.status);
  const points: MetricPoint[] = r.points.filter(isRec).filter((p) => typeof p.day === "string").map((p) => {
    const values = status === "ok" && isRec(p.values) ? numMap(p.values) : null;
    return {
      day: str(p.day),
      values: values && Object.values(values).some((x) => x !== null) ? values : null,
      period: dateRange(p.period),
      fetched_at: strOrNull(p.fetched_at),
      origin: p.origin === "observed" || p.origin === "backfilled" ? p.origin : null,
    };
  });
  return {
    source: str(r.source),
    title: str(r.title),
    origin: str(r.origin),
    status,
    reason: strOrNull(r.reason),
    kind: r.kind === "snapshot" ? "snapshot" : "window",
    weeks: intOr0(r.weeks),
    from: strOrNull(r.from),
    to: strOrNull(r.to),
    metrics: metricList(r.metrics),
    points,
  };
}

function trafficLine(v: unknown): TrafficLine | null {
  if (!isRec(v) || typeof v.key !== "string") return null;
  const prev = isRec(v.previous) ? { visits: finiteOrNull(v.previous.visits), leads: finiteOrNull(v.previous.leads) } : null;
  const ch = isRec(v.change) ? { visits: change(v.change.visits), leads: change(v.change.leads) } : null;
  return { key: str(v.key), label: str(v.label), visits: finiteOrNull(v.visits), leads: finiteOrNull(v.leads), previous: prev, change: ch };
}

const monthChange = (v: unknown): MonthChange =>
  isRec(v)
    ? { now: finiteOrNull(v.now), before: finiteOrNull(v.before), delta: finiteOrNull(v.delta), pct: finiteOrNull(v.pct), reason: strOrNull(v.reason) }
    : { now: null, before: null, delta: null, pct: null, reason: null };

function monthTrafficLine(v: unknown): MonthTrafficLine | null {
  if (!isRec(v) || typeof v.key !== "string") return null;
  const change = isRec(v.change) ? { visits: monthChange(v.change.visits), leads: monthChange(v.change.leads) } : null;
  return { key: v.key, label: str(v.label), visits: finiteOrNull(v.visits), leads: finiteOrNull(v.leads), change };
}

const partBody = (parts: Record<string, unknown>, name: string): Record<string, unknown> => {
  const p = parts[name];
  return isRec(p) && isRec(p.body) ? p.body : {};
};
const recs = (v: unknown) => (Array.isArray(v) ? v.filter(isRec) : []);

function monthSources(body: Record<string, unknown>): MonthSource[] {
  return recs(body.sources).filter((s) => typeof s.key === "string").map((s) => ({
    key: str(s.key),
    title: str(s.title),
    origin: str(s.origin),
    status: s.status === "partial" ? "partial" : knownStatus(s.status),
    reason: strOrNull(s.reason),
    values: isRec(s.current) ? numMap(s.current.values) : null,
    changes: isRec(s.changes) ? Object.fromEntries(Object.entries(s.changes).map(([k, c]) => [k, monthChange(c)])) : {},
  }));
}

/** Список отчетов по месяцам. Битая строка пропускается; незнакомое состояние следующего отчета = его не показываем. */
export function normalizeMonthlyReports(raw: unknown): MonthlyReports {
  const r = asObj(raw);
  if (!Array.isArray(r.months)) throw new ApiRequestError("bad_response", 502);
  const n = r.next;
  const states = ["later", "collecting", "delayed", "no_data", "held"] as const;
  const state = isRec(n) ? states.find((x) => x === n.state) : undefined;
  return {
    months: recs(r.months).filter((m) => isMonth(m.month)).map((m) => ({ month: str(m.month), built_at: str(m.built_at), late: m.late === true })),
    next: isRec(n) && state && isMonth(n.month) ? { month: str(n.month), state, from: str(n.from), to: str(n.to) } : null,
  };
}
const isMonth = (v: unknown): v is string => typeof v === "string" && /^20\d\d-(0[1-9]|1[0-2])$/.test(v);

function searchSplitPart(v: unknown): SearchSplitPart | null {
  if (!isRec(v) || (v.status !== "ok" && v.status !== "no_data")) return null;
  return {
    status: v.status,
    reason: strOrNull(v.reason),
    period: dateRange(v),
    brand_clicks: finiteOrNull(v.brand_clicks),
    other_clicks: finiteOrNull(v.other_clicks),
    total_clicks: finiteOrNull(v.total_clicks),
    brand_growth_only: v.brand_growth_only === true,
    partial: v.partial === true,
  };
}
export function normalizeSearchSplit(raw: unknown): SearchSplit {
  const r = isRec(raw) ? raw : {};
  return { yandex: searchSplitPart(r.yandex), google: searchSplitPart(r.google) };
}
/** Блок вклада статей из части отчета; части нет или она скрыта от поддержки: null. */
function monthArticles(parts: Record<string, unknown>, name: string): ContributionBlock | null {
  const p = parts[name];
  return isRec(p) && isRec(p.body) ? contributionBlock({ ...p.body, status: p.status }) : null;
}
const monthTop = (v: unknown): MonthTopArticle[] =>
  recs(v).filter((a) => typeof a.url === "string" && /^https?:\/\//i.test(a.url)).map((a) => {
    const n = nonNegMap({ visits: a.visits, leads: a.leads, clicks: a.clicks });
    return { title: strOrNull(a.title), url: str(a.url), published_on: isoDay(a.published_on), visits: n.visits ?? null, leads: n.leads ?? null, clicks: n.clicks ?? null };
  });
const monthAi = (v: unknown): MonthAiSystem[] =>
  recs(v).filter((s) => typeof s.system === "string" && isoDay(s.measured_on) !== null).map((s) => ({
    system: str(s.system), kind: aiKind(s.kind), measured_on: str(s.measured_on), named: nonNegOrNull(s.named), answered: intOr0(s.answered), total: intOr0(s.total), note: AI_NOTES.find((n) => n === s.note) ?? null,
  }));

/** Отчет месяца (Issue #1315). Нет числа = null, не ноль; адреса материалов только http(s). */
export function normalizeMonthlyReport(raw: unknown): MonthlyReport {
  const r = asObj(raw);
  if (!isMonth(r.month) || !isRec(r.parts)) throw new ApiRequestError("bad_response", 502);
  const parts = r.parts;
  const head = partBody(parts, "header");
  const mat = partBody(parts, "materials");
  const tr = partBody(parts, "traffic");
  const notes = partBody(parts, "notes");
  const pkg = mat.package, research = mat.research;
  const google = parts.summary_google;
  const metrikaArticles = monthArticles(parts, "articles"), googleArticles = monthArticles(parts, "articles_google");
  const aiEnabled = partBody(parts, "ai_answers").enabled;
  return {
    month: r.month,
    built_at: str(r.built_at),
    late: r.late === true,
    period: dateRange(head.month),
    previous: dateRange(head.previous_month),
    site: strOrNull(head.site),
    outlook: strOrNull(head.outlook),
    materials: {
      items: recs(mat.items).filter((m) => typeof m.day === "string").map((m) => ({
        channel: str(m.channel), title: str(m.title), day: str(m.day), url: typeof m.url === "string" && /^https?:\/\//i.test(m.url) ? m.url : null,
      })),
      site_total: intOr0(mat.site_total),
      date_unknown: intOr0(mat.date_unknown),
      package: isRec(pkg) ? { started_on: str(pkg.started_on), ends_on: str(pkg.ends_on), articles: intOr0(pkg.articles), published: intOr0(pkg.published) } : null,
      research: isRec(research) ? { materials: intOr0(research.materials), topics: (Array.isArray(research.topics) ? research.topics : []).map((t) => str(t)).filter(Boolean) } : null,
    },
    yandex: monthSources(partBody(parts, "summary_yandex")),
    google: monthSources(partBody(parts, "summary_google")),
    google_hidden: isRec(google) && google.reason === "support_hidden",
    traffic: trafficPart(tr),
    articles: metrikaArticles && {
      metrika: metrikaArticles,
      google: googleArticles,
      top: monthTop(partBody(parts, googleArticles?.status === "ok" ? "articles_google" : "articles").top),
    },
    ai_answers: isRec(parts.ai_answers) && isRec(parts.ai_answers.body) ? monthAi(partBody(parts, "ai_answers").systems) : null,
    ai_enabled: typeof aiEnabled === "boolean" ? aiEnabled : null,
    notes: [...recs(notes.notes), ...recs(partBody(parts, "notes_google").notes)].map((n) => str(n.text)).filter(Boolean),
    updates: searchUpdates(isRec(notes.updates) ? notes.updates.events : null),
    search_split: normalizeSearchSplit(r.search_split),
  };
}

const searchUpdates = (v: unknown): MonthSearchUpdate[] =>
  recs(v).filter((e) => typeof e.id === "string").map((e) => ({
    id: str(e.id), platform: str(e.platform), title: str(e.title), event_date: str(e.event_date), end_date: strOrNull(e.end_date),
    link: typeof e.link === "string" && /^\/obnovleniya\//.test(e.link) ? e.link : "/obnovleniya/",
  }));
function trafficPart(tr: Record<string, unknown>): MonthlyReport["traffic"] {
  const leads = tr.leads;
  return {
    status: knownStatus(tr.status),
    reason: strOrNull(tr.reason),
    lines: recs(tr.lines).map(monthTrafficLine).filter((l): l is MonthTrafficLine => l !== null),
    ai: recs(tr.ai).map(monthTrafficLine).filter((l): l is MonthTrafficLine => l !== null),
    total: monthTrafficLine(tr.total),
    data_from: strOrNull(tr.data_from),
    leads: leads === "ok" || leads === "not_chosen" || leads === "no_data" ? leads : null,
    previous_reason: strOrNull(tr.previous_reason),
  };
}

const shiftDay = (iso: string, days: number) => new Date(Date.parse(iso) + days * 86400_000).toISOString().slice(0, 10);

/** Список недельных отчетов (Issue #723). Битая строка пропускается. */
export function normalizeWeeklyReports(raw: unknown): WeeklyReports {
  const r = asObj(raw);
  if (!Array.isArray(r.weeks)) throw new ApiRequestError("bad_response", 502);
  const p = isRec(r.pending) ? r.pending : {};
  const week = isoDay(p.week_start);
  return {
    project_id: strOrNull(r.project_id),
    weeks: recs(r.weeks).filter((w) => isoDay(w.week_start) !== null).map((w) => ({
      week_start: str(w.week_start), status: w.status === "ok" || w.status === "skipped" ? w.status : "no_data",
      late: w.late === true, built_at: str(w.built_at), signals_new: nonNegOrNull(w.signals_new),
    })),
    pending: week && (p.state === "waiting" || p.state === "error") ? { week_start: week, state: p.state, reason: strOrNull(p.reason) } : null,
  };
}

function weeklySignals(v: unknown): WeeklyReport["signals"] {
  const s = isRec(v) ? v : {};
  const built = s.status === "ok" || s.status === "partial" || s.status === "no_data";
  const items: WeeklySignalItem[] = recs(s.items).filter((i) => typeof i.rule === "string").map((i) => ({
    rule: str(i.rule), system: str(i.system), audience: i.audience === "team" ? "team" : "client",
    subject_kind: str(i.subject_kind), subject: str(i.subject), numbers: isRec(i.numbers) ? i.numbers : {}, is_new: i.is_new === true,
    query: isRec(i.query) ? strOrNull(i.query.text) : null,
    article: isRec(i.label) && typeof i.label.title === "string" ? { title: i.label.title, url: httpUrl(i.label.url) } : null,
  }));
  const rules = recs(s.rules);
  const google_counts = recs(s.google_counts).flatMap((g) => { const count = intOr0(g.count); return typeof g.rule === "string" && count ? [{ rule: g.rule, count }] : []; });
  return {
    built,
    items,
    google_counts,
    // team_review: у правила есть находки только для команды, клиенту нельзя говорить «ничего не заметили»
    complete: built && rules.length > 0 && !google_counts.length && rules.every((r) => r.status === "counted" && r.reason !== "team_review"),
    not_counted: rules.filter((r) => r.status === "not_counted").map((r) => ({ rule: str(r.rule), system: str(r.system), text: str(r.reason_text) })),
  };
}

/** Отчет недели (Issue #723). Нет числа = null, не ноль; адреса только http(s). */
export function normalizeWeeklyReport(raw: unknown): WeeklyReport {
  const r = asObj(raw);
  const week = isoDay(r.week_start);
  if (!week || !isRec(r.parts)) throw new ApiRequestError("bad_response", 502);
  const parts = r.parts;
  const head = partBody(parts, "header");
  const hidden = (name: string) => { const p = parts[name]; return isRec(p) && p.reason === "support_hidden"; };
  const sources = (name: string) => monthSources({ sources: recs(partBody(parts, name).sources).map((s) => ({ ...s, current: s.week })) });
  const art = partBody(parts, "articles");
  const contrib = isRec(art.contribution) ? art.contribution : null;
  const ya = isRec(art.yandex) ? art.yandex : {};
  const pkg = art.package;
  const review = partBody(parts, "article_review");
  const gcontrib = partBody(parts, "article_review_google").contribution;
  const idx = partBody(parts, "indexing");
  const point = isRec(idx.point) ? idx.point : {};
  const before = isRec(idx.previous_point) ? idx.previous_point : {};
  const ai = partBody(parts, "ai");
  const citation = isRec(ai.citation) ? ai.citation : null;
  const robots = isRec(ai.robots) && ai.robots.status === "ok" ? ai.robots : null;
  const notes = partBody(parts, "notes");
  const counts = isRec(review.counts) ? review.counts : {};
  const statusText = new Map(recs(review.items).map((i) => [str(i.status), str(i.status_text)]));
  return {
    week_start: week,
    skipped: r.status === "skipped",
    late: r.late === true,
    built_at: str(r.built_at),
    site: strOrNull(head.site),
    previous_week: { from: shiftDay(week, -7), to: shiftDay(week, -1) },
    yandex: sources("summary_yandex"),
    google: sources("summary_google"),
    google_hidden: hidden("summary_google"),
    traffic: isRec(parts.traffic) && isRec(parts.traffic.body) && typeof partBody(parts, "traffic").status === "string" ? trafficPart(partBody(parts, "traffic")) : null,
    articles: typeof art.published_week === "number"
      ? {
          published_week: intOr0(art.published_week),
          published_total: intOr0(art.published_total),
          young: intOr0(art.young_articles),
          package: isRec(pkg) ? { obligation: intOr0(pkg.obligation), published: intOr0(pkg.published) } : null,
          metrika: contributionBlock(contrib),
          // из changes, а не из previous: при неназванных страницах прошлой недели сервер там число убирает (это «не меньше»)
          metrika_previous: Object.fromEntries(Object.entries(isRec(contrib?.changes) ? contrib.changes : {}).map(([k, c]) => [k, isRec(c) ? finiteOrNull(c.before) : null])),
          google: contributionBlock(gcontrib),
          yandex: {
            status: ya.status === "ok" ? "ok" : "no_data",
            reason: strOrNull(ya.reason),
            impressions: ya.status === "ok" ? nonNegOrNull(ya.impressions) : null,
            clicks: ya.status === "ok" ? nonNegOrNull(ya.clicks) : null,
            not_covered: intOr0(ya.not_covered),
            preliminary: ya.preliminary === true,
            period: dateRange(ya),
            days: nonNegOrNull(ya.days),
            days_total: nonNegOrNull(ya.days_total),
          },
        }
      : null,
    indexing: isoDay(point.day) && isRec(point.values) ? { day: str(point.day), values: nonNegMap(point.values), previous: nonNegMap(before.values) } : null,
    ai: citation
      ? {
          runs: recs(citation.runs).filter((x) => typeof x.system === "string" && isoDay(x.measured_on) !== null).map((x) => ({
            system: str(x.system), kind: aiKind(x.kind), measured_on: str(x.measured_on),
            mention_share: x.conclusion === true ? share(x.mention_share) : null, note: AI_NOTES.find((n) => n === x.note) ?? null,
          })),
          last_measured_on: isoDay(citation.last_measured_on),
          robots: robots ? nonNegOrNull(robots.total) : null,
        }
      : null,
    start: ["start_yandex", "start_google"].flatMap((name) => recs(partBody(parts, name).sources))
      .filter((s) => typeof s.source === "string" && s.status === "ok")
      .map((s) => normalizeMetricPeriods(s, "start")),
    signals: weeklySignals(r.signals),
    failed: Object.keys(parts).filter((name) => partBody(parts, name).reason === "internal"),
    notes: [...recs(notes.notes), ...recs(partBody(parts, "notes_google").notes)].map((n) => ({ code: str(n.code), text: str(n.text) })).filter((n) => n.text),
    updates: searchUpdates(isRec(notes.updates) ? notes.updates.events : null),
    team: {
      sources: [...recs(head.sources), ...recs(partBody(parts, "header_google").sources)].filter((s) => typeof s.key === "string").map((s) => ({
        key: str(s.key), title: str(s.title), status: knownStatus(s.status), last_day: isoDay(s.last_day),
        days_missing: intOr0(s.days_missing), days_empty: intOr0(s.days_empty),
      })),
      failed_parts: [head, partBody(parts, "header_google")].flatMap((h) => (Array.isArray(h.failed_parts) ? h.failed_parts.map((x) => str(x)) : [])),
      review: Object.entries(counts).flatMap(([status, n]) => { const text = statusText.get(status); const count = intOr0(n); return text && count ? [{ text, count }] : []; }),
    },
  };
}

const PAGE_GROUPS: PageGroup[] = ["echo", "blog", "pages"];
const pageNumbers = (v: unknown): PageNumbers | null =>
  isRec(v) ? { visits: finiteOrNull(v.visits), search: finiteOrNull(v.search), leads: finiteOrNull(v.leads) } : null;

function sitePageRow(v: unknown): SitePageRow | null {
  if (!isRec(v) || typeof v.key !== "string" || typeof v.path !== "string" || !PAGE_GROUPS.includes(v.group as PageGroup)) return null;
  const n = pageNumbers(v)!;
  // адрес только https: ссылка из ответа не должна вести на javascript: или чужую схему
  const url = typeof v.url === "string" && v.url.startsWith("https://") ? v.url : "";
  return { ...n, key: v.key, path: v.path, url, title: strOrNull(v.title), group: v.group as PageGroup, previous: pageNumbers(v.previous), published_on: strOrNull(v.published_on) };
}

/** Страницы и статьи сайта (решение 872). Битая строка пропускается; неизвестный статус = no_data без строк. */
export function normalizeSitePages(raw: unknown, period: AnalyticsPeriod): SitePages {
  const r = asObj(raw);
  if (!Array.isArray(r.rows)) throw new ApiRequestError("bad_response", 502);
  const known = HEALTH_STATUSES.includes(r.status as HealthStatus);
  const groups: SitePageGroupSum[] = known && Array.isArray(r.groups)
    ? r.groups.filter(isRec).filter((g) => PAGE_GROUPS.includes(g.key as PageGroup)).map((g) => ({ ...pageNumbers(g)!, key: g.key as PageGroup, label: str(g.label), pages: finiteOrNull(g.pages) ?? 0 }))
    : [];
  const total = known && isRec(r.total) ? { ...pageNumbers(r.total)!, previous: pageNumbers(r.total.previous) } : null;
  const rest = known && isRec(r.rest) ? { ...pageNumbers(r.rest)!, pages: finiteOrNull(r.rest.pages) ?? 0 } : null;
  return {
    status: knownStatus(r.status),
    reason: strOrNull(r.reason),
    period: r.period === "28" || r.period === "90" || r.period === "start" || r.period === "custom" ? r.period : period,
    origin: str(r.origin) || "Яндекс Метрика",
    range: dateRange(r.range),
    previous_range: dateRange(r.previous_range),
    previous_reason: strOrNull(r.previous_reason),
    fetched_at: strOrNull(r.fetched_at),
    leads: r.leads === "ok" || r.leads === "not_chosen" || r.leads === "no_data" ? r.leads : null,
    leads_text: strOrNull(r.leads_text),
    total,
    groups,
    rows: known ? r.rows.map(sitePageRow).filter((x): x is SitePageRow => x !== null) : [],
    rest,
    other: known ? pageNumbers(r.other) : null,
    no_page: known ? pageNumbers(r.no_page) : null,
    cut: known ? pageNumbers(r.cut) : null,
    blog_url: strOrNull(r.blog_url),
    blog_by: r.blog_by === "site" || r.blog_by === "path_names" ? r.blog_by : null,
    days: dateRange(r.days),
    data_from: strOrNull(r.data_from),
    notes: stringList(r.notes),
  };
}

const TASK_KINDS: PageTaskKind[] = ["fix", "title", "merge", "rework", "links"];
const TASK_STATUSES: PageTaskStatus[] = ["in_work", "done", "dismissed"];
const httpUrl = (v: unknown): string | null => (typeof v === "string" && /^https?:\/\//i.test(v) ? v : null);

const TRIAL_RESULTS = ["helped", "worse", "not_proven", "no_data"] as const;
const trialArm = (v: unknown) => ({ read: finiteOrNull(asObj(v).read) ?? 0, pages: finiteOrNull(asObj(v).pages) ?? 0 });

function pageTrial(raw: unknown): PageWatch["trial"] {
  if (!isRec(raw)) return null;
  const run = isRec(raw.running) ? raw.running : null;
  const last = isRec(raw.last) ? raw.last : null;
  const result = TRIAL_RESULTS.find((x) => x === last?.result);
  return {
    running: run && { started_at: str(run.started_at), apply_until: str(run.apply_until), check_from: strOrNull(run.check_from), linked: finiteOrNull(run.linked) ?? 0, pages: finiteOrNull(run.pages) ?? 0, todo: (Array.isArray(run.todo) ? run.todo : []).map(httpUrl).filter((u): u is string => u !== null) },
    last: last && result ? { result, reason: strOrNull(last.reason), finished_at: str(last.finished_at), link: trialArm(last.link), control: trialArm(last.control) } : null,
    can_start: raw.can_start === true,
    apply_days: finiteOrNull(raw.apply_days) ?? 14,
    watch_days: finiteOrNull(raw.watch_days) ?? 14,
  };
}

const CYCLE_LINKS = ["links_start", "links_wait", "links_on", "links_stop", "links_unproven", "links_again", "google_back"] as const;
function pageCycle(raw: unknown): PageCycle | null {
  if (!isRec(raw) || typeof raw.from !== "string" || typeof raw.to !== "string") return null;
  const edge = (v: unknown) => {
    if (!isRec(v)) return null;
    const read = finiteOrNull(v.read), indexed = finiteOrNull(v.indexed), total = finiteOrNull(v.total), checked = finiteOrNull(v.checked);
    return read !== null && indexed !== null && total !== null && checked !== null ? { day: str(v.day), read, indexed, checked, total } : null;
  };
  const t = isRec(raw.topics) && typeof raw.topics.at === "string" ? raw.topics : null;
  return {
    from: raw.from, to: raw.to, before: edge(raw.before), after: edge(raw.after),
    topics: t && { at: str(t.at), raised: finiteOrNull(t.raised) ?? 0, lowered: finiteOrNull(t.lowered) ?? 0 },
    links: CYCLE_LINKS.find((x) => x === raw.links) ?? null, pace: finiteOrNull(raw.pace),
  };
}

/** Проверка страниц в поиске (решение 1344). Битая строка и неизвестный вид работы пропускаются. */
export function normalizePageWatch(raw: unknown): PageWatch {
  const r = asObj(raw);
  if (typeof r.enabled !== "boolean" || !isRec(r.gate) || !Array.isArray(r.groups)) throw new ApiRequestError("bad_response", 502);
  const run = isRec(r.run) ? r.run : {};
  const visits = isRec(r.visits) ? r.visits : {};
  const runStatus = (["ok", "partial", "error"] as const).find((x) => x === run.status) ?? null;
  return {
    enabled: r.enabled,
    starts_itself: r.starts_itself === true,
    problems: recs(r.problems).filter((p) => ["google", "yandex", "site"].includes(str(p.engine)) && str(p.title)).map((p) => ({
      engine: p.engine as SearchProblem["engine"], code: str(p.code), title: str(p.title), text: str(p.text), pages: finiteOrNull(p.pages),
      since: strOrNull(p.since), seen: strOrNull(p.seen),
      links: recs(p.links).map((l) => ({ page: str(l.page), to: (Array.isArray(l.to) ? l.to : []).filter((u): u is string => typeof u === "string") })).filter((l) => l.page && l.to.length),
    })),
    not_ready: strOrNull(r.not_ready),
    run: { at: strOrNull(run.at), status: runStatus, error: strOrNull(run.error) },
    total: finiteOrNull(r.total),
    checked: finiteOrNull(r.checked),
    indexed: finiteOrNull(r.indexed),
    yandex_in_search: finiteOrNull(r.yandex_in_search),
    buckets: numMap(r.buckets),
    // запрет неизвестен = считаем, что он действует: обещать выпуск по битому ответу нельзя
    gate: { hold_new: r.gate.hold_new === true, auto: r.gate.auto === "held" || r.gate.auto === "released" ? r.gate.auto : null, by: (Array.isArray(r.gate.by) ? r.gate.by : []).filter((x): x is PageWatch["gate"]["by"][number] => x === "share" || x === "recent" || x === "owner"), stuck: finiteOrNull(r.gate.stuck),
      articles: recs(r.gate.articles).filter((a) => httpUrl(a.url)).map((a) => ({ url: str(a.url), title: strOrNull(a.title), blog: a.blog === true, reason: str(a.reason) })),
      place: (["site", "blog", "both"] as const).find((x) => x === (r.gate as { place?: unknown }).place) ?? null,
      min_share: finiteOrNull(r.gate.min_share) ?? 60, blocked: r.gate.blocked !== false, reason: strOrNull(r.gate.reason) },
    numbers: dateRange(r.numbers),
    visits: { search: finiteOrNull(visits.search), previous: finiteOrNull(visits.previous), from: strOrNull(visits.from), to: strOrNull(visits.to) },
    groups: recs(r.groups).filter((g) => TASK_KINDS.includes(g.kind as PageTaskKind)).map((g) => ({
      kind: g.kind as PageTaskKind,
      count: finiteOrNull(g.count) ?? 0,
      rows: recs(g.rows).filter((p) => httpUrl(p.url)).map((p) => ({
        url: str(p.url), title: strOrNull(p.title), reason: str(p.reason), impressions: finiteOrNull(p.impressions), clicks: finiteOrNull(p.clicks),
        position: finiteOrNull(p.position), visits: finiteOrNull(p.visits), target_url: httpUrl(p.target_url),
        trial: ((["link", "control"] as const).find((x) => x === p.trial) ?? null),
      })),
    })),
    decided: recs(r.decided).filter((t) => httpUrl(t.url) && TASK_KINDS.includes(t.kind as PageTaskKind) && TASK_STATUSES.includes(t.status as PageTaskStatus)).map((t) => ({
      url: str(t.url), kind: t.kind as PageTaskKind, status: t.status as PageTaskStatus, target_url: httpUrl(t.target_url),
      base_visits: finiteOrNull(t.base_visits), base_to: strOrNull(t.base_to), visits: finiteOrNull(t.visits),
    })),
    trial: pageTrial(r.trial),
    cycle: pageCycle(r.cycle),
    history: recs(r.history).filter((d) => typeof d.day === "string").map((d) => ({
      day: str(d.day), total: finiteOrNull(d.total) ?? 0, checked: finiteOrNull(d.checked) ?? 0, indexed: finiteOrNull(d.indexed) ?? 0, yandex_in_search: finiteOrNull(d.yandex_in_search),
    })),
  };
}

const PAGE_EDIT_STATUSES: PageEditStatus[] = ["proposed", "queued", "opening", "open", "merged", "verified", "diverged", "closed", "failed", "stale", "rejected", "expired", "rolled_back", "replaced"];
const githubUrl = (v: unknown): string | null => (typeof v === "string" && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+$/.test(v) ? v : null);

const linkText = (r: Record<string, unknown>) => ({ mode: r.mode === "line" ? ("line" as const) : ("wrap" as const), text: str(r.text), before: str(r.before), after: str(r.after) });

/** Непонятный ответ не останавливает и не разрешает: null, решает все равно сервер. */
function siteReach(v: unknown): SiteReach | null {
  if (!isRec(v)) return null;
  const edits = (["ok", "one", "stopped"] as const).find((x) => x === v.edits), merges = (["ok", "stopped"] as const).find((x) => x === v.merges);
  if (!edits || !merges) return null;
  return { edits, merges, match: (["yes", "part", "no"] as const).find((x) => x === v.match) ?? "unknown", pages: nonNegOrNull(v.pages), missing: nonNegOrNull(v.missing), checked_at: strOrNull(v.checked_at) };
}

/** Правка вышедших страниц (Issue #1359). Правка с неизвестным состоянием пропускается: показать ее честно нельзя. */
export function normalizePageEdit(raw: unknown): PageEditState {
  const r = asObj(raw);
  if (typeof r.enabled !== "boolean" || !Array.isArray(r.edits)) throw new ApiRequestError("bad_response", 502);
  const limits = isRec(r.limits) ? r.limits : {};
  return {
    available: r.available === true, reason: strOrNull(r.reason), enabled: r.enabled, staff: r.staff === true, auto: r.auto === true, renew: r.renew === true, version: strOrNull(r.version), repo: strOrNull(r.repo), site_url: strOrNull(r.site_url), url_pattern: httpUrl(r.url_pattern), reach: siteReach(r.reach),
    limits: { per_day: finiteOrNull(limits.per_day) ?? 10, title_max: finiteOrNull(limits.title_max) ?? 200, description_max: finiteOrNull(limits.description_max) ?? 500 },
    edits: recs(r.edits).filter((e) => httpUrl(e.url) && typeof e.id === "string" && PAGE_EDIT_STATUSES.includes(e.status as PageEditStatus)).map((e): PageEditItem => ({
      id: str(e.id), kind: e.kind === "rollback" ? "rollback" : "edit", auto: e.auto === true, url: str(e.url), status: e.status as PageEditStatus, error: strOrNull(e.error),
      before_title: str(e.before_title), after_title: str(e.after_title), before_description: strOrNull(e.before_description), after_description: strOrNull(e.after_description), search_title: e.search_title === true,
      other_titles: recs(e.other_titles).map((o) => ({ before: str(o.before), after: str(o.after) })),
      link: isRec(e.link) && httpUrl(e.link.url) ? { url: str(e.link.url), title: str(e.link.title), ...linkText(e.link) } : null,
      preview_sha: str(e.preview_sha), pr_url: githubUrl(e.pr_url), created_at: strOrNull(e.created_at), expires_at: strOrNull(e.expires_at), approved_at: strOrNull(e.approved_at),
      merged_at: strOrNull(e.merged_at), verified_at: strOrNull(e.verified_at), checked_at: strOrNull(e.checked_at),
      can_approve: e.can_approve === true, can_reject: e.can_reject === true, can_check: e.can_check === true, can_rollback: e.can_rollback === true,
    })),
  };
}

const IMPROVE_STATUSES: ImproveStatus[] = ["applying", "watching", "returning", "done", "stopped"];
const improveNumbers = (v: unknown): ImproveNumbers | null => {
  if (!isRec(v)) return null;
  const shows = nonNegOrNull(v.shows), clicks = nonNegOrNull(v.clicks);
  return shows === null || clicks === null ? null : { shows, clicks, position: finiteOrNull(v.position), from: strOrNull(v.from), to: strOrNull(v.to) };
};
/** Улучшение страниц без человека (Issue #1605). Страница с неизвестным состоянием пропускается. */
export function normalizePageImprove(raw: unknown): PageImprove {
  const r = asObj(raw);
  if (typeof r.enabled !== "boolean" || !Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
  const counts = isRec(r.counts) ? r.counts : {}, n = (key: string) => nonNegOrNull(counts[key]) ?? 0;
  return {
    enabled: r.enabled, running: r.running !== false, numbers: r.numbers === true, preparing: nonNegOrNull(r.preparing) ?? 0, personal: nonNegOrNull(r.personal) ?? 0,
    counts: { total: n("total"), better: n("better"), returned: n("returned"), waiting: n("waiting") },
    items: recs(r.items).filter((i) => typeof i.id === "string" && httpUrl(i.url) && IMPROVE_STATUSES.includes(i.status as ImproveStatus)).map((i) => ({
      id: str(i.id), wordpress: i.wordpress === true, url: str(i.url), status: i.status as ImproveStatus, before_title: str(i.before_title), after_title: str(i.after_title),
      before_description: strOrNull(i.before_description), after_description: strOrNull(i.after_description), applied_at: strOrNull(i.applied_at), due_at: strOrNull(i.due_at),
      result: (["better", "worse", "same", "unknown"] as const).find((x) => x === i.result) ?? null, reason: strOrNull(i.reason), returned: i.returned === true,
      before: improveNumbers(i.before), after: improveNumbers(i.after),
    })),
  };
}

/** Страницы почти на первой странице поиска. Сотруднику сервер отдает только адреса: остальное пусто. */
export function normalizePageLift(raw: unknown): PageLift {
  const r = asObj(raw);
  if (!Array.isArray(r.pages)) throw new ApiRequestError("bad_response", 502);
  return {
    total: nonNegOrNull(r.total) ?? 0, raised: nonNegOrNull(r.raised) ?? 0, waiting: nonNegOrNull(r.waiting) ?? 0,
    pages: recs(r.pages).filter((p) => httpUrl(p.url)).map((p) => ({ url: str(p.url), title: strOrNull(p.title) })),
    items: recs(r.items).filter((i) => httpUrl(i.url) && (i.engine === "google" || i.engine === "yandex")).map((i) => ({
      url: str(i.url), engine: i.engine as LiftedPage["engine"], placed_at: str(i.placed_at), due_at: strOrNull(i.due_at),
      result: (["better", "worse", "same", "unknown"] as const).find((x) => x === i.result) ?? null, reason: strOrNull(i.reason),
      before: improveNumbers(i.before), after: improveNumbers(i.after),
    })),
  };
}

const PAGE_MERGE_STATUSES: PageMergeStatus[] = ["proposed", "queued", "moving", "verified", "returning", "rolled_back", "rejected", "expired", "stale", "failed", "closed"];
const MERGE_BATCH_STATUSES: PageMergeBatch["status"][] = ["opening", "open", "merged", "verified", "stale", "failed", "closed", "diverged"];

/** Объединение страниц (docs/PAGE-MERGE.md). Страница с неизвестным состоянием или без адреса пропускается. */
export function normalizePageMerge(raw: unknown): PageMergeState {
  const r = asObj(raw);
  if (typeof r.enabled !== "boolean" || !Array.isArray(r.items) || !isRec(r.limits)) throw new ApiRequestError("bad_response", 502);
  const l = r.limits;
  return {
    available: r.available === true, reason: strOrNull(r.reason), enabled: r.enabled, version: strOrNull(r.version), repo: strOrNull(r.repo), site_url: strOrNull(r.site_url),
    paused: isRec(r.paused) && typeof r.paused.error === "string" ? { error: r.paused.error } : null, reach: siteReach(r.reach),
    limits: { rows: finiteOrNull(l.rows) || 10, open: finiteOrNull(l.open) ?? 300, batch: finiteOrNull(l.batch) ?? 20, per_day: finiteOrNull(l.per_day) ?? 40, section_max: finiteOrNull(l.section_max) ?? 6000 },
    items: recs(r.items).filter((i) => httpUrl(i.url) && typeof i.id === "string" && (i.target === null || httpUrl(i.target)) && PAGE_MERGE_STATUSES.includes(i.status as PageMergeStatus)).map((i): PageMergeItem => ({
      id: str(i.id), batch: strOrNull(i.batch), url: str(i.url), title: str(i.title), target: strOrNull(i.target), target_title: strOrNull(i.target_title),
      section: strOrNull(i.section), has_section: i.has_section === true, status: i.status as PageMergeStatus, error: strOrNull(i.error),
      info: isRec(i.info) ? { words: finiteOrNull(i.info.words) ?? 0, heads: Array.isArray(i.info.heads) ? i.info.heads.filter((h): h is string => typeof h === "string") : [], visited: typeof i.info.visited === "boolean" ? i.info.visited : null, old_redirects: (["yes", "no", "unknown"] as const).find((v) => v === (i.info as Record<string, unknown>).old_redirects) ?? null, linked_from: finiteOrNull(i.info.linked_from) } : null,
      preview_sha: str(i.preview_sha), expires_at: strOrNull(i.expires_at), approved_at: strOrNull(i.approved_at), verified_at: strOrNull(i.verified_at), can_rollback: i.can_rollback === true,
    })),
    batches: recs(r.batches).filter((b) => typeof b.id === "string" && MERGE_BATCH_STATUSES.includes(b.status as PageMergeBatch["status"])).map((b): PageMergeBatch => ({
      id: str(b.id), kind: b.kind === "rollback" ? "rollback" : "merge", status: b.status as PageMergeBatch["status"], error: strOrNull(b.error), count: finiteOrNull(b.count) ?? 0,
      pr_url: githubUrl(b.pr_url), created_at: strOrNull(b.created_at), merged_at: strOrNull(b.merged_at), checked_at: strOrNull(b.checked_at),
    })),
  };
}

export function normalizePageLinks(raw: unknown): PageLinkOptions {
  const r = asObj(raw);
  if (!httpUrl(r.url) || !Array.isArray(r.sources)) throw new ApiRequestError("bad_response", 502);
  const places = (v: unknown): PageLinkPlace[] => recs(v).filter((p) => (p.mode === "wrap" || p.mode === "line") && Number.isInteger(p.at)).map((p) => ({ at: p.at as number, ...linkText(p) }));
  return {
    url: str(r.url), title: str(r.title),
    sources: recs(r.sources).filter((s) => httpUrl(s.url) && typeof s.file_sha === "string").map((s) => ({ url: str(s.url), title: str(s.title), file_sha: str(s.file_sha), places: places(s.places) })).filter((s) => s.places.length > 0),
  };
}

function normalizePageEditPage(raw: unknown): PageEditPage {
  const r = asObj(raw);
  if (typeof r.title !== "string" || typeof r.file_sha !== "string" || !httpUrl(r.url)) throw new ApiRequestError("bad_response", 502);
  return { url: str(r.url), file_sha: r.file_sha, title: r.title, page_title: str(r.page_title), description: strOrNull(r.description), description_editable: r.description_editable === true, search_title: r.search_title === true, other_titles: Array.isArray(r.other_titles) ? r.other_titles.filter((t): t is string => typeof t === "string") : [] };
}

/** Визиты и заявки по источнику. Битая строка пропускается; неизвестный статус = no_data без строк. */
const shareMap = (v: unknown): Record<string, number | null> => {
  const out: Record<string, number | null> = {};
  // сервер отдает проценты с одним знаком (article_contribution._share): 0..100, остальное = нет данных
  for (const [k, x] of Object.entries(numMap(v))) out[k] = x !== null && x >= 0 && x <= 100 ? x : null;
  return out;
};
const nonNegMap = (v: unknown): Record<string, number | null> => {
  const out: Record<string, number | null> = {};
  for (const [k, x] of Object.entries(numMap(v))) out[k] = x !== null && x >= 0 ? x : null;
  return out;
};
const isoDay = (v: unknown): string | null => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : null);

function contributionBlock(v: unknown): ContributionBlock | null {
  if (!isRec(v)) return null;
  const status = v.status === "ok" || v.status === "error" ? v.status : "no_data";
  const ok = status === "ok";
  return {
    source: str(v.source),
    status,
    reason: strOrNull(v.reason),
    from: isoDay(v.from),
    to: isoDay(v.to),
    fetched_at: strOrNull(v.fetched_at),
    stale: v.stale === true ? true : v.stale === false ? false : null,
    articles: nonNegOrNull(v.articles),
    // числа только у ok: иначе «нет данных», а не ноль
    values: ok ? nonNegMap(v.values) : {},
    site: ok ? nonNegMap(v.site) : {},
    share: ok ? shareMap(v.share) : {},
    ...(v.leads_reason === "not_chosen" || v.leads_reason === "no_data" ? { leads_reason: v.leads_reason } : {}),
    ...(ok && isRec(v.unnamed) ? { unnamed: Object.fromEntries(Object.entries(nonNegMap(v.unnamed)).filter((e): e is [string, number] => e[1] !== null)) } : {}),
    ...(v.days_missing !== undefined ? { days_missing: nonNegOrNull(v.days_missing) } : {}),
    ...(typeof v.zero_days === "number" && Number.isInteger(v.zero_days) && v.zero_days >= 0 ? { zero_days: v.zero_days } : {}),
  };
}

/** Вклад статей Echo AI (решение 864). Незнакомое значение = нет данных; строка «лучших статей» без адреса отбрасывается. */
export function normalizeArticlesContribution(raw: unknown, period: AnalyticsPeriod): ArticlesContribution {
  const r = asObj(raw);
  const num = (x: unknown) => { const n = finiteOrNull(x); return n !== null && n >= 0 ? n : null; };
  const top = (Array.isArray(r.top) ? r.top.filter(isRec) : [])
    .filter((t) => typeof t.url === "string" && t.url !== "" && typeof t.publication_id === "string")
    .map((t) => ({
      publication_id: str(t.publication_id), title: strOrNull(t.title), url: str(t.url), published_on: isoDay(t.published_on) ?? "",
      impressions: num(t.impressions), clicks: num(t.clicks), visits: num(t.visits), leads: num(t.leads),
    }));
  return {
    period: r.period === "28" || r.period === "90" || r.period === "start" || r.period === "custom" ? r.period : period,
    ...(isRec(r.range) && isoDay(r.range.from) && isoDay(r.range.to) ? { range: { from: isoDay(r.range.from)!, to: isoDay(r.range.to)! } } : {}),
    ...(r.data_from !== undefined ? { data_from: isoDay(r.data_from) } : {}),
    ...(r.data_to !== undefined ? { data_to: isoDay(r.data_to) } : {}),
    status: r.status === "ok" ? "ok" : "no_data",
    reason: strOrNull(r.reason),
    google_search: contributionBlock(r.google_search),
    metrika: contributionBlock(r.metrika),
    top,
  };
}

/** Статьи в ответах ИИ Google (Issue #2036). ok без счета статей или без строк списка = нет данных, а не «не показывал». */
export function normalizeArticlesAi(raw: unknown): ArticlesAi {
  const r = asObj(raw);
  const count = (x: unknown) => (typeof x === "number" && Number.isInteger(x) && x >= 0 ? x : null);
  const items = (Array.isArray(r.items) ? r.items.filter(isRec) : []).flatMap((i): ArticleAiItem[] => {
    const impressions = count(i.impressions);
    const clicks = count(i.clicks);
    if (typeof i.publication_id !== "string" || typeof i.url !== "string" || impressions === null || clicks === null) return [];
    return [{ publication_id: i.publication_id, title: strOrNull(i.title), url: i.url, published_on: isoDay(i.published_on), impressions, clicks }];
  });
  const articles = count(r.articles);
  const shown = count(r.shown);
  const ok = r.status === "ok" && articles !== null && articles > 0 && shown !== null && shown <= articles && shown === items.length;
  return {
    status: ok ? "ok" : r.status === "error" ? "error" : "no_data",
    reason: strOrNull(r.reason),
    from: isoDay(r.from),
    to: isoDay(r.to),
    fetched_at: strOrNull(r.fetched_at),
    stale: r.stale === true ? true : r.stale === false ? false : null,
    articles: ok ? articles : null,
    shown: ok ? shown : null,
    items: ok ? items : [],
    last_error: strOrNull(r.last_error),
  };
}

export function normalizeTrafficSources(raw: unknown, days: 28 | 90): TrafficSources {
  const r = asObj(raw);
  if (!Array.isArray(r.rows)) throw new ApiRequestError("bad_response", 502);
  const known = HEALTH_STATUSES.includes(r.status as HealthStatus);
  const lines = (v: unknown) => (known && Array.isArray(v) ? v.map(trafficLine).filter((x): x is TrafficLine => x !== null) : []);
  return {
    status: knownStatus(r.status),
    reason: strOrNull(r.reason),
    days: typeof r.days === "number" && Number.isInteger(r.days) && r.days > 0 ? r.days : days,
    period: dateRange(r.period),
    previous_period: dateRange(r.previous_period),
    previous_reason: strOrNull(r.previous_reason),
    data_from: strOrNull(r.data_from),
    fetched_at: strOrNull(r.fetched_at),
    leads: r.leads === "ok" || r.leads === "not_chosen" || r.leads === "no_data" ? r.leads : null,
    leads_text: strOrNull(r.leads_text),
    rows: lines(r.rows),
    ai: lines(r.ai),
    total: known ? trafficLine(r.total) : null,
    notes: stringList(r.notes),
    ...(r.engine === "all" || r.engine === "yandex" || r.engine === "google" ? { engine: r.engine } : {}),
  };
}

const AI_NOTES = ["small_sample", "not_done", "limit"] as const;
const AI_ANSWER_STATUSES = ["ok", "partial", "no_answer", "limit"] as const;
const aiObjs = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x)) : []);
const triState = (v: unknown): boolean | null => (v === true ? true : v === false ? false : null);
/** Доля 0..1 или null («вывода нет»): ничего вне диапазона не показываем. */
const share = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1 ? v : null);
const aiKind = (v: unknown): "search" | "model" => (v === "model" ? "model" : "search");
function aiFlags(a: Record<string, unknown>): AiAnswerFlags {
  const status = AI_ANSWER_STATUSES.find((s) => s === a.status) ?? "no_answer";
  const has = status === "ok" || status === "partial";
  return { system: str(a.system), kind: aiKind(a.kind), status, mentioned: has ? triState(a.mentioned) : null, linked: has ? triState(a.linked) : null };
}

/** Замеры нейросетей (Issue #610). Неизвестное значение = «нет данных»: доля null, статус ответа no_answer. */
export function normalizeAiResults(raw: unknown): AiResults {
  const r = asObj(raw);
  const version = nonNegOrNull(r.panel_version);
  return {
    panel_version: version,
    next_planned: strOrNull(r.next_planned),
    systems: aiObjs(r.systems)
      .filter((s) => typeof s.system === "string" && s.system !== "")
      .map((s) => ({
        system: str(s.system),
        kind: aiKind(s.kind),
        model: strOrNull(s.model),
        model_version: strOrNull(s.model_version),
        region_applied: strOrNull(s.region_applied),
        history: aiObjs(s.history)
          .filter((h) => typeof h.planned_for === "string")
          .map((h) => {
            const b = h.branded && typeof h.branded === "object" && !Array.isArray(h.branded) ? (h.branded as Record<string, unknown>) : {};
            const conclusion = h.conclusion === true && share(h.mention_share) !== null && share(h.link_share) !== null;
            return {
              planned_for: str(h.planned_for),
              measured_on: str(h.measured_on, str(h.planned_for)),
              status: (h.status === "limit" || h.status === "failed" ? h.status : "done") as AiRunRow["status"],
              panel_version: intOr0(h.panel_version),
              conclusion,
              mention_share: conclusion ? share(h.mention_share) : null,
              link_share: conclusion ? share(h.link_share) : null,
              note: conclusion ? null : AI_NOTES.find((n) => n === h.note) ?? "not_done",
              general_total: intOr0(h.general_total),
              general_answered: intOr0(h.general_answered),
              branded: { total: intOr0(b.total), answered: intOr0(b.answered), linked: intOr0(b.linked) },
              series_break: h.series_break === true,
            };
          }),
      }))
      .filter((s) => s.history.length > 0),
    questions: aiObjs(r.questions)
      .filter((q) => typeof q.key === "string" && typeof q.text === "string")
      .map((q) => ({ key: str(q.key), kind: q.kind === "branded" ? "branded" : "general", text: str(q.text), answers: aiObjs(q.answers).filter((a) => typeof a.system === "string").map(aiFlags) })),
  };
}

const AI_BOTS_STATES: AiBotsState[] = ["ok", "no_blog", "blog_not_live", "no_collector"];
const AI_BOTS_UNKNOWN: AiBots = { state: "unknown", days: 30, since: null, until: null, host: null, fresh: null, flushed_at: null, classes: [], families: [], fake_hits: 0, top_paths: [] };

/**
 * Заходы роботов ИИ (Issue #611). Неизвестное состояние, класс без целого числа заходов или пустой список классов при
 * состоянии ok = «нет данных» (state unknown, чисел нет): неверное число не превращаем в ноль.
 */
export function normalizeAiBots(raw: unknown): AiBots {
  const r = asObj(raw);
  const state = AI_BOTS_STATES.find((x) => x === r.state);
  const days = nonNegOrNull(r.days) ?? 30;
  const base = { ...AI_BOTS_UNKNOWN, days, since: strOrNull(r.since), until: strOrNull(r.until), host: strOrNull(r.host) };
  if (!state) return base;
  if (state !== "ok") return { ...base, state };
  const col = r.collector && typeof r.collector === "object" && !Array.isArray(r.collector) ? (r.collector as Record<string, unknown>) : {};
  const classes = aiObjs(r.classes);
  const hits = classes.map((c) => nonNegOrNull(c.hits));
  if (classes.length === 0 || hits.some((h) => h === null) || classes.some((c) => typeof c.class !== "string" || c.class === "")) return base;
  return {
    ...base,
    state: "ok",
    fresh: typeof col.fresh === "boolean" ? col.fresh : null,
    flushed_at: strOrNull(col.flushed_at),
    classes: classes.map((c, i) => ({ class: str(c.class), label: str(c.label, str(c.class)), hits: hits[i] ?? 0, confirmed: Math.min(nonNegOrNull(c.confirmed) ?? 0, hits[i] ?? 0) })),
    families: aiObjs(r.families)
      .filter((f) => typeof f.family === "string" && f.family !== "" && nonNegOrNull(f.hits) !== null)
      .map((f) => ({ family: str(f.family), publisher: str(f.publisher), class: str(f.class), hits: intOr0(f.hits) })),
    fake_hits: intOr0(r.fake_hits),
    top_paths: aiObjs(r.top_paths)
      .filter((p) => typeof p.path === "string" && p.path !== "" && nonNegOrNull(p.hits) !== null)
      .map((p) => ({ path: str(p.path), hits: intOr0(p.hits) })),
  };
}

const TRAFFIC_LEADS: TrafficLeads[] = ["ok", "not_chosen", "no_data"];
function trafficPeriod(v: unknown): { from: string; to: string } | null {
  const o = v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
  return o && typeof o.from === "string" && typeof o.to === "string" ? { from: o.from, to: o.to } : null;
}
function trafficRow(raw: Record<string, unknown> | undefined): TrafficAiRow | null {
  if (!raw || typeof raw.key !== "string") return null;
  const visits = nonNegOrNull(raw.visits);
  if (visits === null) return null;
  const prev = raw.previous && typeof raw.previous === "object" && !Array.isArray(raw.previous) ? (raw.previous as Record<string, unknown>) : null;
  const pv = prev ? nonNegOrNull(prev.visits) : null;
  return {
    key: raw.key,
    label: str(raw.label, raw.key),
    visits,
    leads: nonNegOrNull(raw.leads),
    previous: prev && pv !== null ? { visits: pv, leads: nonNegOrNull(prev.leads) } : null,
  };
}

/**
 * Переходы людей из нейросетей (Issue #613): группа «нейросети» из ответа вкладки «Источники и заявки». Неизвестный статус
 * = no_data; число не целое = строки нет (не ноль); при статусах без чисел строк нет.
 */
export function normalizeTrafficAi(raw: unknown): TrafficAi {
  const r = asObj(raw);
  const status = HEALTH_STATUSES.includes(r.status as HealthStatus) ? (r.status as HealthStatus) : "no_data";
  const withNumbers = status === "ok" || status === "stale" || status === "error" || status === "action_required";
  const rows = aiObjs(r.rows);
  const total = withNumbers ? trafficRow(rows.find((x) => x.key === "ai")) : null;
  const systems = withNumbers && total ? aiObjs(r.ai).map(trafficRow).filter((x): x is TrafficAiRow => x !== null && (x.visits > 0 || (x.previous?.visits ?? 0) > 0)) : [];
  return {
    status,
    reason: strOrNull(r.reason),
    days: nonNegOrNull(r.days) ?? 28,
    period: total ? trafficPeriod(r.period) : null,
    previous_period: total && total.previous ? trafficPeriod(r.previous_period) : null,
    data_from: total ? strOrNull(r.data_from) : null,
    fetched_at: strOrNull(r.fetched_at),
    leads: total ? (TRAFFIC_LEADS.find((x) => x === r.leads) ?? null) : null,
    leads_text: total ? strOrNull(r.leads_text) : null,
    total,
    systems,
    notes: stringList(r.notes),
  };
}

export function normalizeAiAnswers(raw: unknown): AiQuestionAnswers {
  const r = asObj(raw);
  return {
    key: str(r.key),
    text: str(r.text),
    answers: aiObjs(r.answers)
      .filter((a) => typeof a.system === "string")
      .map((a) => {
        const f = aiFlags(a);
        const has = f.status === "ok" || f.status === "partial";
        return {
          ...f,
          planned_for: str(a.planned_for),
          measured_on: str(a.measured_on, str(a.planned_for)),
          model: strOrNull(a.model),
          text: has ? strOrNull(a.text) : null,
          purged: a.purged === true,
          sources: has && Array.isArray(a.sources) ? a.sources.filter((x): x is string => typeof x === "string" && x !== "") : [],
        };
      }),
  };
}

const SITE_EDIT_STATUSES: SiteEditStatus[] = ["proposed", "applying", "verified", "failed", "unknown", "stale", "rolling_back", "rolled_back", "rejected", "expired"];

const EDIT_FIELDS: SiteEditField[] = ["title", "excerpt", "link", "text", "merge", "trash"];
const numOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** Одна правка. Неизвестное состояние читается как «unknown» (нужна проверка), кнопки без явного true выключены. */
export function normalizeSiteEditItem(raw: unknown): SiteEditItem {
  const o = asObj(raw);
  const link = o.link && typeof o.link === "object" ? asObj(o.link) : null;
  const retire = o.retire && typeof o.retire === "object" ? asObj(o.retire) : null;
  return {
    id: str(o.id),
    publication_id: str(o.publication_id),
    old: o.old === true,
    auto: o.auto === true,
    post_url: str(o.post_url),
    field: EDIT_FIELDS.includes(o.field as SiteEditField) ? (o.field as SiteEditField) : "title",
    link: link && { url: str(link.url), title: str(link.title), words: str(link.words), before: str(link.before), after: str(link.after), line: link.line === true },
    retire: retire && { url: str(retire.url), title: str(retire.title), words: count(retire.words), headings: texts(retire.headings), linked: numOrNull(retire.linked), visits: numOrNull(retire.visits) },
    before: str(o.before),
    after: str(o.after),
    basis: str(o.basis),
    status: SITE_EDIT_STATUSES.includes(o.status as SiteEditStatus) ? (o.status as SiteEditStatus) : "unknown",
    status_text: str(o.status_text),
    error: strOrNull(o.error),
    before_sha: str(o.before_sha),
    created_at: strOrNull(o.created_at),
    expires_at: strOrNull(o.expires_at),
    verified_at: strOrNull(o.verified_at),
    can_approve: o.can_approve === true,
    can_reject: o.can_reject === true,
    can_rollback: o.can_rollback === true,
    can_check: o.can_check === true,
  };
}

const TEXT_KINDS: OldTextBlock["kind"][] = ["h", "p", "li", "quote", "insert", "more"];
const objects = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.map(asObj) : []);
const textBlocks = (v: unknown): OldTextBlock[] =>
  objects(v).map((o) => ({ kind: TEXT_KINDS.includes(o.kind as OldTextBlock["kind"]) ? (o.kind as OldTextBlock["kind"]) : "p", text: str(o.text), n: count(o.n) }));
const texts = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/** Прежний текст старой записи WordPress (Issue #1590). */
export function normalizeOldText(raw: unknown): OldText {
  const o = asObj(raw);
  return {
    url: str(o.url), title: str(o.title), words: count(o.words), blocks: textBlocks(o.blocks), draft: str(o.draft), min: count(o.min), max: count(o.max),
    inserts: objects(o.inserts).map((x) => ({ n: count(x.n), what: str(x.what), must: x.must !== false })),
  };
}

export function normalizeOldTextPair(raw: unknown): OldTextPair {
  const o = asObj(raw);
  return { before: textBlocks(o.before), after: textBlocks(o.after), dropped: texts(o.dropped), moved: texts(o.moved) };
}

export function normalizeSiteEdit(raw: unknown): SiteEditState {
  const r = asObj(raw);
  const lim = r.limits && typeof r.limits === "object" && !Array.isArray(r.limits) ? (r.limits as Record<string, unknown>) : {};
  const list = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x)) : []);
  const old = r.old && typeof r.old === "object" ? (r.old as Record<string, unknown>) : {}; // прежний сервер блока не присылает
  return {
    available: r.available === true,
    reason: strOrNull(r.reason),
    enabled: r.enabled === true,
    old: { open: old.open === true, enabled: old.enabled === true, allowed: old.allowed === true, auto: old.auto === true, text: old.text === true, retire: old.retire === null ? null : str(old.retire) || "retire_tick", current: old.current === true },
    site_url: strOrNull(r.site_url),
    note: str(r.note),
    limits: { per_day: count(lim.per_day), used_today: count(lim.used_today), title_max: count(lim.title_max), excerpt_max: count(lim.excerpt_max) },
    posts: list(r.posts).map((o) => ({ publication_id: str(o.publication_id), post_id: count(o.post_id), url: str(o.url), article_title: str(o.article_title) })),
    edits: list(r.edits).map(normalizeSiteEditItem),
    journal: list(r.journal).map((o) => ({ at: strOrNull(o.at), edit_id: strOrNull(o.edit_id), actor: str(o.actor), action: str(o.action), outcome: str(o.outcome) })),
  };
}

const SETUP_STATUSES: SiteSetupStatus[] = ["off", "active", "done", "expired"];
const SETUP_CHANNELS: SiteSetupChannel[] = ["wordpress", "repo", "tilda", "bitrix", "static", "other"];
const SETUP_OP_STATUSES: SiteSetupOp["status"][] = ["sent", "unknown", "done", "failed", "rolling_back", "rolled_back"];
/** Ссылка из журнала и из шага «примите запрос»: только страница запроса на GitHub, иначе ссылки нет. */
const pullLink = (v: unknown): string | null => (typeof v === "string" && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d{1,10}$/.test(v) ? v : null);

/** Ход добавления сайта в Google (Issue #357). Незнакомое состояние читается как «не идет», метатег берем только в ожидаемом виде. */
export function normalizeGoogleSiteAdd(raw: unknown): GoogleSiteAdd {
  const r = asObj(raw);
  return {
    status: SETUP_STATUSES.includes(r.status as SiteSetupStatus) ? (r.status as SiteSetupStatus) : "off",
    need: strOrNull(r.need),
    busy: r.busy === true,
    can_start: r.can_start === true,
    tag: typeof r.tag === "string" && /^<meta name="google-site-verification" content="[\w=-]{16,100}" \/>$/.test(r.tag) ? r.tag : null,
    site: strOrNull(r.site),
    channel: SETUP_CHANNELS.includes(r.channel as SiteSetupChannel) ? (r.channel as SiteSetupChannel) : "other",
    by_link: r.by_link === true,
    version: str(r.version),
    checked_at: strOrNull(r.checked_at),
  };
}

/** Ответ «Настройки сайта» (Issue #1207). Незнакомое состояние записи читается как «исход неизвестен», кнопки без явного true выключены. */
export function normalizeSiteSetup(raw: unknown): SiteSetup | null {
  const r = asObj(raw);
  if (typeof r.site !== "string" || !r.site) return null;
  const list = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x)) : []);
  const consent = r.consent ? asObj(r.consent) : null;
  const offer = asObj(r.offer);
  const steps = asObj(r.steps);
  const values = asObj(r.values);
  return {
    site: r.site,
    host: str(r.host),
    status: SETUP_STATUSES.includes(r.status as SiteSetupStatus) ? (r.status as SiteSetupStatus) : "off",
    busy: r.busy === true,
    held: r.held === true,
    yandex: r.yandex === true,
    channel: SETUP_CHANNELS.includes(r.channel as SiteSetupChannel) ? (r.channel as SiteSetupChannel) : "other",
    consent: consent && { at: strOrNull(consent.at), version: str(consent.version), actions: strings(consent.actions), source: str(consent.source) },
    offer: { version: str(offer.version), actions: list(offer.actions).map((a) => ({ code: str(a.code), text: str(a.text), separate: a.separate === true })) },
    steps: { counter: steps.counter === true, webmaster: steps.webmaster === true, code: steps.code === true, data: steps.data === true },
    needs: list(r.needs).map((n) => ({
      code: str(n.code),
      reason: strOrNull(n.reason),
      counters: list(n.counters).map((c) => ({ id: str(c.id), name: str(c.name), site: str(c.site) })),
      url: pullLink(n.url),
      connected: n.connected === true,
      link: n.link === true,
      ...(n.skipped === true ? { skipped: true } : {}),
      ...(typeof n.account === "string" && n.account ? { account: n.account } : {}),
      ...(n.tag === true ? { tag: true } : {}),
      ...(n.empty_tag === true ? { empty_tag: true } : {}),
      ...(Array.isArray(n.adds) ? { adds: strings(n.adds).filter((a) => a === "counter" || a === "tag") } : {}),
      ...(typeof n.drops === "string" && /^\d+$/.test(n.drops) ? { drops: n.drops } : {}),
      ...(typeof n.number === "number" ? { number: n.number } : {}),
      ...(n.lost === true ? { lost: true } : {}),
      ...(n.outdated === true ? { outdated: true } : {}),
    })),
    values: {
      counter_id: strOrNull(values.counter_id),
      counter_code: strOrNull(values.counter_code),
      verification_code: strOrNull(values.verification_code),
      verification_tag: strOrNull(values.verification_tag),
      google_tag: strOrNull(values.google_tag),
    },
    ...(typeof r.blog_counter === "string" && /^\d+$/.test(r.blog_counter) ? { blog_counter: r.blog_counter } : {}),
    checked_at: strOrNull(r.checked_at),
    next_at: strOrNull(r.next_at),
    deadline_at: strOrNull(r.deadline_at),
    journal: list(r.journal).map((o) => ({
      id: str(o.id),
      action: str(o.action),
      status: SETUP_OP_STATUSES.includes(o.status as SiteSetupOp["status"]) ? (o.status as SiteSetupOp["status"]) : "unknown",
      error: strOrNull(o.error),
      resource: strOrNull(o.resource),
      url: pullLink(o.url),
      undo_pull: typeof o.undo_pull === "number" ? o.undo_pull : null,
      at: strOrNull(o.at),
      undone_at: strOrNull(o.undone_at),
      can_undo: o.can_undo === true,
    })),
  };
}

const PLAN_PRIORITIES: PlanPriority[] = ["high", "medium", "low"];
const PLAN_ROLES: PlanRole[] = ["client", "developer", "hosting"];
const count = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

function planSource(raw: unknown): PlanSource | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  return { name: str(o.name), kind: str(o.kind), checked_at: strOrNull(o.checked_at) };
}

/**
 * Ответ плана оптимизации. Битый пункт пропускается, остальные остаются; неизвестный приоритет = низкий, неизвестный
 * статус проверки = «нет данных» (ничего не придумываем); число не число = 0 только у счетчиков пунктов.
 */
const STRATEGY_PRIORITIES: StrategyPriority[] = ["high", "medium", "low"];
const STRATEGY_DECISIONS: StrategyDecision[] = ["new", "update", "refuse", "check"];

/**
 * Ответ стратегии (Issue #452). Битая карточка темы пропускается; неизвестное решение = «нужна проверка», неизвестный
 * приоритет = низкий (ничего не придумываем и не повышаем); число спроса не число = спроса нет («нет данных»).
 */
/** Решение человека Echo AI по теме (Issue #624): незнакомое решение не показываем. */
function strategyReview(raw: unknown): StrategyReview | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  if (o.decision !== "new" && o.decision !== "refuse") return null;
  return { decision: o.decision, reason: strOrNull(o.reason), at: strOrNull(o.at), applied: o.applied === true };
}

/** Индекс страниц сайта (Issue #624). Нет поля или не объект: null («нет данных», не ноль). */
function pageIndex(raw: unknown): StrategyPageIndex | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  return { complete: o.complete === true, near: o.near === true, total: count(o.total), read: count(o.read), unreadable: count(o.unreadable),
    pending: count(o.pending), sitemap_state: strOrNull(o.sitemap_state), running: o.running === true,
    lost: count(o.lost), cut: o.cut === true };
}

const PLAN_CHANNEL: PlanChannelState[] = ["out", "approved", "waits", "auto", "sent", "failed"];

/** Метки каналов: незнакомое состояние пропускаем, а не выдаем за «выйдет само». */
function planChannels(raw: unknown): PlanChannel[] {
  return (Array.isArray(raw) ? raw : []).filter((c): c is Record<string, unknown> => !!c && typeof c === "object").filter((c) => str(c.channel) && PLAN_CHANNEL.includes(c.state as PlanChannelState))
    .map((c) => ({ channel: str(c.channel), state: c.state as PlanChannelState, to_dzen: c.to_dzen === true }));
}

const PLAN_STAGES: PlanStage[] = ["topic", "queued", "preparing", "review", "revision", "approved", "awaiting", "problem", "published", "rejected", "withdrawn", "page_update"];

/** Плановые даты и этапы тем (приоритет 3 владельца 18.12.2026). Нет блока или он битый: null, экран показывает план без дат («нет данных»).
 * Незнакомый этап пропускаем целиком: вместо догадки о состоянии статьи темы не показываем статус. */
function planView(raw: unknown): StrategyPlanView | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  const sch = o.schedule && typeof o.schedule === "object" && !Array.isArray(o.schedule) ? (o.schedule as Record<string, unknown>) : {};
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const items: StrategyPlanItem[] = [];
  for (const x of Array.isArray(o.items) ? o.items : []) {
    if (!x || typeof x !== "object" || Array.isArray(x)) continue;
    const i = x as Record<string, unknown>;
    if (!PLAN_STAGES.includes(i.stage as PlanStage) || !str(i.key)) continue;
    const kind = i.date_kind === "plan" || i.date_kind === "article" || i.date_kind === "published" ? i.date_kind : null;
    items.push({ key: str(i.key), stage: i.stage as PlanStage, date: kind ? strOrNull(i.date) : null, date_kind: kind, late: i.late === true, article_id: strOrNull(i.article_id), url: strOrNull(i.url), needs_client: i.needs_client === true, title: strOrNull(i.title), channels: planChannels(i.channels) });
  }
  return {
    schedule: {
      status: str(sch.status, "no_data"),
      reason: strOrNull(sch.reason),
      basis: sch.basis === "approved" || sch.basis === "preview" ? sch.basis : null,
      from: strOrNull(sch.from),
      per_month: num(sch.per_month),
      window_days: num(sch.window_days),
      lead_days: num(sch.lead_days),
    },
    items,
    reserve: strings(o.reserve),
    swap: o.swap === true,
  };
}

export function normalizeStrategy(raw: unknown): StrategyState {
  const r = asObj(raw);
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  const list = (v: unknown) => (Array.isArray(v) ? v.filter(isObj) : []);
  const numOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const topic = (o: Record<string, unknown>): StrategyTopic => {
    const d = isObj(o.demand) && typeof o.demand.count === "number" && Number.isFinite(o.demand.count) ? o.demand : null;
    const n = isObj(o.nearest) ? o.nearest : null;
    const v = isObj(o.vetoed_now) ? o.vetoed_now : null;
    return {
      key: str(o.key),
      cluster: str(o.cluster),
      query: str(o.query),
      intent: str(o.intent),
      intent_text: str(o.intent_text),
      asset: strOrNull(o.asset),
      reason_external: strOrNull(o.reason_external),
      demand: d ? { count: count(d.count), month: str(d.month), region: strOrNull(d.region), checked_at: str(d.checked_at), source: str(d.source), phrase: strOrNull(d.phrase) } : null,
      nearest: n ? { url: strOrNull(n.url), slug: strOrNull(n.slug), title: strOrNull(n.title), kind: str(n.kind), noindex: n.noindex === true } : null,
      decision: STRATEGY_DECISIONS.includes(o.decision as StrategyDecision) ? (o.decision as StrategyDecision) : "check",
      decision_reason: str(o.decision_reason),
      rule_decision: STRATEGY_DECISIONS.includes(o.rule_decision as StrategyDecision) ? (o.rule_decision as StrategyDecision) : undefined,
      review: strategyReview(o.review),
      priority: STRATEGY_PRIORITIES.includes(o.priority as StrategyPriority) ? (o.priority as StrategyPriority) : "low",
      reasons: strings(o.reasons),
      vetoed_now: v ? { reason: strOrNull(v.reason), at: strOrNull(v.at) } : null,
      page_check: str(o.page_check),
      pages_checked: count(o.pages_checked),
      note: isObj(o.note) && str(o.note.text) ? { text: str(o.note.text), at: strOrNull(o.note.at) } : null,
      pinned: isObj(o.pinned) ? { replaces: strOrNull(o.pinned.replaces) } : null,
    };
  };
  let strategy: StrategyState["strategy"] = null;
  if (isObj(r.strategy) && isObj(r.strategy.result)) {
    const s = r.strategy;
    const res = s.result as Record<string, unknown>;
    const goals: Record<string, { label: string; value: string | null; reason: string | null }> = {};
    if (isObj(res.goals)) {
      for (const [k, g] of Object.entries(res.goals)) {
        if (isObj(g)) goals[k] = { label: str(g.label), value: strOrNull(g.value), reason: strOrNull(g.reason) };
      }
    }
    const actions = isObj(res.site_actions) ? res.site_actions : {};
    const pages = isObj(res.pages) ? res.pages : {};
    const plan = isObj(res.month_plan) ? res.month_plan : {};
    const ts = isObj(res.topic_set) ? res.topic_set : null;
    strategy = {
      version: count(s.version),
      built_at: strOrNull(s.built_at),
      plan_sha: str(s.plan_sha),
      approved: s.approved === true,
      approved_at: strOrNull(s.approved_at),
      approved_by_system: s.approved_by_system === true,
      // неизвестное или отсутствующее состояние у согласованного плана читается как «ждет»: «передан» только по явному ответу сервера
      generation: isObj(s.generation)
        ? { state: s.generation.state === "handed" ? "handed" : "waiting", handed_at: s.generation.state === "handed" ? strOrNull(s.generation.handed_at) : null }
        : null,
      plan: planView(s.plan),
      result: {
        built_at: strOrNull(res.built_at),
        site_url: strOrNull(res.site_url),
        goals,
        state: list(res.state).map((x) => ({
          key: str(x.key),
          title: str(x.title),
          origin: strOrNull(x.origin),
          status: str(x.status, "no_data"),
          reason: strOrNull(x.reason),
          observed_at: strOrNull(x.observed_at),
          items: list(x.items).map((i) => ({ label: str(i.label), value: numOrNull(i.value), unit: str(i.unit), text: strOrNull(i.text) })),
        })),
        site_actions: {
          status: str(actions.status, "no_data"),
          reason: strOrNull(actions.reason),
          built_at: strOrNull(actions.built_at),
          items: list(actions.items).map((i) => ({ id: str(i.id), title: str(i.title), priority: str(i.priority), count: count(i.count), of: count(i.of) })),
        },
        pages: { status: str(pages.status, "none"), checked: count(pages.checked), index: pageIndex(pages.index) },
        clusters: list(res.clusters).map((c) => ({
          name: str(c.name),
          priority: STRATEGY_PRIORITIES.includes(c.priority as StrategyPriority) ? (c.priority as StrategyPriority) : null,
          topics: strings(c.topics),
          admitted: count(c.admitted),
          reason: str(c.reason),
        })),
        topics: list(res.topics).map(topic),
        month_plan: { status: str(plan.status, "no_data"), reason: strOrNull(plan.reason), month_articles: numOrNull(plan.month_articles), topics: strings(plan.topics) },
        topic_set: ts
          ? { source: str(ts.source), generator: strOrNull(ts.generator), imported_at: strOrNull(ts.imported_at), count: count(ts.count), brief_match: ts.brief_match === true }
          : null,
        note: str(res.note),
      },
    };
  }
  const ts = isObj(r.topic_set) ? r.topic_set : null;
  return {
    site: strOrNull(r.site),
    ...(typeof r.auto_approve === "boolean" ? { auto_approve: r.auto_approve } : {}),
    strategy,
    versions: list(r.versions).map((v) => ({ version: count(v.version), built_at: strOrNull(v.built_at), approved_at: strOrNull(v.approved_at) })),
    topic_set: ts ? { source: str(ts.source), count: count(ts.count), imported_at: strOrNull(ts.imported_at) } : null,
    vetoes: list(r.vetoes).map((v) => ({ key: str(v.key), query: str(v.query), reason: strOrNull(v.reason), rejected_at: strOrNull(v.rejected_at) })),
    stale: strings(r.stale),
    builds_left: count(r.builds_left),
    demand_shown: r.demand_shown === true,
  };
}

const nonNegOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isInteger(v) && v >= 0 ? v : null);
const intOr0 = (v: unknown): number => nonNegOrNull(v) ?? 0;
const PACKAGE_REASONS: PackageReason[] = [
  "waiting_client_approval",
  "waiting_site_merge",
  "publication_problem",
  "approved_in_queue",
  "no_articles_prepared",
  "publishing_paused",
  "publishing_paused_client",
  "revision_requested",
  "no_publish_target",
  "tilda_setup_pending",
];

export function normalizePlans(raw: unknown): ServicePlan[] {
  return (Array.isArray(raw) ? raw : [])
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x))
    .map((p) => ({ id: str(p.id), title: str(p.title), articles_per_month: intOr0(p.articles_per_month), term_months: intOr0(p.term_months), price_minor: nonNegOrNull(p.price_minor), active: p.active === true }));
}

function packageInfo(raw: unknown): PackageInfo | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  return {
    ...(typeof r.id === "string" ? { id: r.id } : {}),
    title: str(r.title),
    articles_per_month: intOr0(r.articles_per_month),
    term_months: intOr0(r.term_months),
    started_on: str(r.started_on),
    opening_balance: intOr0(r.opening_balance),
    closed: r.closed === true,
    closed_reason: strOrNull(r.closed_reason),
    plan_id: strOrNull(r.plan_id),
    ...(typeof r.closed_at === "string" ? { closed_at: r.closed_at } : {}),
    ...(typeof r.ends_on === "string" ? { ends_on: r.ends_on } : {}),
    ...(r.kind === "paid" || r.kind === "trial" || r.kind === "free" ? { kind: r.kind } : {}),
    ...(r.awaits_first_article === true ? { awaits_first_article: true } : {}),
    ...("price_minor" in r ? { price_minor: nonNegOrNull(r.price_minor) } : {}),
    ...("note" in r ? { note: strOrNull(r.note) } : {}),
  };
}

function packageEvents(raw: unknown): PackageEvent[] {
  const list = Array.isArray(asObj(raw).events) ? (asObj(raw).events as unknown[]) : [];
  return list
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x))
    .map((e) => {
      const d = asObj(e.detail);
      return {
        id: str(e.id),
        action: str(e.action) as PackageEvent["action"],
        at: str(e.at),
        detail: {
          ...(typeof d.title === "string" ? { title: d.title } : {}),
          ...(d.kind === "paid" || d.kind === "trial" || d.kind === "free" ? { kind: d.kind } : {}),
          ...(d.awaits_first_article === true ? { awaits_first_article: true } : {}),
          ...(typeof d.started_on === "string" ? { started_on: d.started_on } : {}),
          ...(typeof d.ends_on === "string" ? { ends_on: d.ends_on } : {}),
          ...("price_minor" in d ? { price_minor: nonNegOrNull(d.price_minor) } : {}),
          ...("paused_days" in d ? { paused_days: nonNegOrNull(d.paused_days) } : {}),
        },
        reason: strOrNull(e.reason),
        actor: strOrNull(e.actor),
      };
    });
}

/** Пакет услуги: неверное число или состояние не превращаем в ноль, у месяца без данных остается null. */
const PACKAGE_KINDS: PackageKind[] = ["paid", "trial", "free"];
const posIntOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null);
export function normalizePendingActivation(raw: unknown): PendingActivation | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.invite_id !== "string") return null;
  return {
    invite_id: r.invite_id,
    plan_title: strOrNull(r.plan_title),
    plan_active: r.plan_active === true,
    kind: PACKAGE_KINDS.find((k) => k === r.kind) ?? "paid",
    term_months: posIntOrNull(r.term_months),
    trial_days: posIntOrNull(r.trial_days),
    price_minor: posIntOrNull(r.price_minor),
    registered_at: strOrNull(r.registered_at),
  };
}
export function normalizePackageView(raw: unknown): PackageView {
  const r = asObj(raw);
  const objs = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x)) : []);
  const t = r.totals && typeof r.totals === "object" && !Array.isArray(r.totals) ? (r.totals as Record<string, unknown>) : null;
  const a = r.after_term && typeof r.after_term === "object" && !Array.isArray(r.after_term) ? (r.after_term as Record<string, unknown>) : null;
  const p = r.pipeline && typeof r.pipeline === "object" && !Array.isArray(r.pipeline) ? (r.pipeline as Record<string, unknown>) : null;
  return {
    package: packageInfo(r.package),
    ends_on: strOrNull(r.ends_on),
    months: objs(r.months).map((m) => ({
      n: intOr0(m.n),
      from: str(m.from),
      to: str(m.to),
      state: m.state === "past" || m.state === "current" ? m.state : "future",
      paid: intOr0(m.paid),
      carried_in: nonNegOrNull(m.carried_in),
      due: nonNegOrNull(m.due),
      prepared: nonNegOrNull(m.prepared),
      approved: nonNegOrNull(m.approved),
      published: nonNegOrNull(m.published),
      shortfall: nonNegOrNull(m.shortfall),
      carried_out: nonNegOrNull(m.carried_out),
    })),
    totals: t && nonNegOrNull(t.paid) !== null && nonNegOrNull(t.obligation) !== null
      ? { paid: intOr0(t.paid), opening_balance: intOr0(t.opening_balance), obligation: intOr0(t.obligation), published: nonNegOrNull(t.published), published_in_term: nonNegOrNull(t.published_in_term), ...(Array.isArray(t.published_days) ? { published_days: t.published_days.filter((x): x is string => typeof x === "string") } : {}), remaining: nonNegOrNull(t.remaining) }
      : null,
    after_term: a && nonNegOrNull(a.remaining) !== null ? { from: str(a.from), remaining_at_end: intOr0(a.remaining_at_end), published_after: intOr0(a.published_after), remaining: intOr0(a.remaining) } : null,
    pipeline: p ? { waiting_client: intOr0(p.waiting_client), revision: intOr0(p.revision), awaiting_site_merge: intOr0(p.awaiting_site_merge), publish_problem: intOr0(p.publish_problem), queued: intOr0(p.queued) } : null,
    reasons: (Array.isArray(r.reasons) ? r.reasons : []).filter((x): x is PackageReason => PACKAGE_REASONS.includes(x as PackageReason)),
    previous: (Array.isArray(r.previous) ? r.previous : []).map(packageInfo).filter((x): x is PackageInfo => x !== null),
    plans: normalizePlans(r.plans),
    ...(r.starts_with_article === true ? { starts_with_article: true } : {}),
    ...(r.pending_activation !== undefined ? { pending_activation: normalizePendingActivation(r.pending_activation) } : {}),
    ...(r.client && typeof r.client === "object" && !Array.isArray(r.client)
      ? { client: { internal: asObj(r.client).internal === true, status: strOrNull(asObj(r.client).status), status_changed_at: strOrNull(asObj(r.client).status_changed_at) } }
      : {}),
    ...("paused_days" in r ? { paused_days: nonNegOrNull(r.paused_days) } : {}),
  };
}

export function normalizePackageHistory(raw: unknown): { items: PackageHistoryItem[]; total: number } {
  const r = asObj(raw);
  const items = (Array.isArray(r.items) ? r.items : [])
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x))
    .map((i) => ({ title: str(i.title), url: strOrNull(i.url), published_at: str(i.published_at), package: strOrNull(i.package), month: nonNegOrNull(i.month), after_term: i.after_term === true }));
  return { items, total: intOr0(r.total) };
}

function normalizeRepoFormat(raw: unknown): AdminRepoFormat | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.dir !== "string" || typeof r.file !== "string" || typeof r.url !== "string") return null;
  const strMap = (v: unknown): Record<string, string> =>
    v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).filter(([, x]) => typeof x === "string")) as Record<string, string> : {};
  const staticMap = (v: unknown): Record<string, string | number | boolean> =>
    v && typeof v === "object" && !Array.isArray(v)
      ? (Object.fromEntries(Object.entries(v).filter(([, x]) => ["string", "number", "boolean"].includes(typeof x))) as Record<string, string | number | boolean>)
      : {};
  return {
    generator: typeof r.generator === "string" ? r.generator : "astro",
    dir: r.dir,
    file: r.file,
    url: r.url,
    fields: strMap(r.fields),
    date_format: typeof r.date_format === "string" ? r.date_format : "date",
    static: staticMap(r.static),
    body: typeof r.body === "string" ? r.body : "html",
  };
}

export function normalizeAdminRepoAccess(raw: unknown): AdminRepoAccess {
  const r = asObj(raw);
  const status = r.status === "active" || r.status === "no_format" || r.status === "needs_action" ? r.status : "none";
  return { status, reason: strOrNull(r.reason), repo: strOrNull(r.repo), checked_at: strOrNull(r.checked_at), format: normalizeRepoFormat(r.format),
    proposal: r.proposal && typeof r.proposal === "object" ? { ...normalizeRepoFormatSuggestion(r.proposal), proposed_at: strOrNull(asObj(r.proposal).proposed_at), stale: asObj(r.proposal).stale === true } : null };
}

export function normalizeRepoFormatSuggestion(raw: unknown): AdminRepoFormatSuggestion {
  const r = asObj(raw);
  const e = asObj(r.evidence);
  const strs = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);
  const files = e.files && typeof e.files === "object" && !Array.isArray(e.files)
    ? (Object.fromEntries(Object.entries(e.files).filter(([, x]) => typeof x === "number")) as Record<string, number>)
    : {};
  const dirs = (Array.isArray(e.dirs) ? e.dirs : [])
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && typeof (x as Record<string, unknown>).dir === "string")
    .map((x) => ({ dir: x.dir as string, count: typeof x.count === "number" ? x.count : 0 }));
  return {
    repo: typeof r.repo === "string" ? r.repo : "",
    format: normalizeRepoFormat(r.format),
    warnings: strs(r.warnings),
    evidence: {
      branch: strOrNull(e.branch),
      dir: strOrNull(e.dir),
      dirs,
      files,
      samples: typeof e.samples === "number" ? e.samples : null,
      unfilled_keys: strs(e.unfilled_keys),
      url_confirmed: typeof e.url_confirmed === "boolean" ? e.url_confirmed : null,
      deploy_workflows: strs(e.deploy_workflows),
      workflows_read: typeof e.workflows_read === "number" ? e.workflows_read : null,
      workflows_total: typeof e.workflows_total === "number" ? e.workflows_total : null,
      any_branch_workflows: strs(e.any_branch_workflows),
      unparsed_workflows: strs(e.unparsed_workflows),
      product_signs: strs(e.product_signs),
    },
  };
}

export function normalizeAdminWebmasterQueries(raw: unknown): AdminWebmasterQueries {
  const r = asObj(raw);
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null);
  const rows = (Array.isArray(r.rows) ? r.rows : [])
    .filter((x): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x) && typeof x.query === "string" && num(x.shows) !== null)
    .map((x) => ({ query: x.query as string, shows: num(x.shows) as number, clicks: num(x.clicks), position: num(x.position) }));
  const status = r.status === "ok" || r.status === "empty" || r.status === "error" ? r.status : "no_data";
  const sent = r.sent && typeof r.sent === "object" && !Array.isArray(r.sent) ? asObj(r.sent) : {};
  const count = num(sent.count);
  return {
    status,
    reason: strOrNull(r.reason),
    reason_text: strOrNull(r.reason_text),
    period_from: strOrNull(r.period_from),
    period_to: strOrNull(r.period_to),
    fetched_at: strOrNull(r.fetched_at),
    stale: r.stale === true,
    total: num(r.total),
    dropped_pii: num(r.dropped_pii) ?? 0,
    enabled: r.enabled === true,
    rows,
    candidates: normalizeWebmasterCandidates(r.candidates),
    sent: count === null || typeof sent.at !== "string" ? null : { count, at: sent.at },
  };
}

function normalizeWebmasterCandidates(raw: unknown): WebmasterCandidates {
  const r = raw && typeof raw === "object" && !Array.isArray(raw) ? asObj(raw) : {}; // сервер до решения 980 кандидатов не присылал
  const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null);
  const band = (v: unknown): "top3" | "page1" | null => (v === "top3" || v === "page1" ? v : null);
  const items: WebmasterCandidate[] = [];
  for (const x of Array.isArray(r.items) ? r.items : []) {
    if (!x || typeof x !== "object" || Array.isArray(x)) continue;
    const o = asObj(x);
    const b = band(o.band);
    const shows = num(o.shows);
    const position = num(o.position);
    if (typeof o.query !== "string" || b === null || shows === null || position === null) continue; // строка без числа не рисуется
    items.push({ query: o.query, band: b, shows, clicks: num(o.clicks), queries: num(o.queries) ?? 1, position });
  }
  const bands = (Array.isArray(r.bands) ? r.bands : []).flatMap((x) => {
    if (!x || typeof x !== "object" || Array.isArray(x)) return [];
    const o = asObj(x);
    const b = band(o.band);
    const from = num(o.from);
    const to = num(o.to);
    return b !== null && from !== null && to !== null && typeof o.text === "string" ? [{ band: b, from, to, text: o.text }] : [];
  });
  return {
    status: r.status === "ok" ? "ok" : "no_data",
    reason: strOrNull(r.reason),
    reason_text: strOrNull(r.reason_text),
    fetched_at: strOrNull(r.fetched_at),
    min_shows: num(r.min_shows) ?? 20,
    max_words: num(r.max_words) ?? 3,
    per_band: num(r.per_band) ?? 3,
    total: num(r.total) ?? 10,
    bands,
    items,
  };
}

function monthTariff(raw: unknown): AdminStrategyTopics["month_tariff"] {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const t = asObj(raw);
  const n = t.articles_per_month;
  if (typeof n !== "number" || !Number.isInteger(n) || n < 1 || n > 60) return null;
  return { title: str(t.title), articles_per_month: n, started_on: str(t.started_on), started: t.started === true };
}

function monthOverride(raw: unknown): AdminStrategyTopics["month_override"] {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = asObj(raw);
  const n = o.articles;
  if (typeof n !== "number" || !Number.isInteger(n) || n < 1 || n > 60) return null;
  return { articles: n, reason: str(o.reason), set_at: strOrNull(o.set_at), legacy: o.legacy === true, superseded: o.superseded === true };
}

export function normalizeAdminStrategyTopics(raw: unknown): AdminStrategyTopics {
  const r = asObj(raw);
  const ts = r.topic_set && typeof r.topic_set === "object" && !Array.isArray(r.topic_set) ? (r.topic_set as Record<string, unknown>) : null;
  const m = r.month_articles;
  return {
    site: strOrNull(r.site),
    topic_set: ts
      ? { source: str(ts.source), generator: strOrNull(ts.generator), count: count(ts.count), imported_at: strOrNull(ts.imported_at), brief_sha: str(ts.brief_sha) }
      : null,
    month_articles: typeof m === "number" && Number.isInteger(m) && m >= 1 && m <= 60 ? m : null,
    month_articles_source: r.month_articles_source === "package" || r.month_articles_source === "override" ? r.month_articles_source : "none",
    month_tariff: monthTariff(r.month_tariff),
    month_override: monthOverride(r.month_override),
    brief_sha: str(r.brief_sha),
    review: adminReview(r.review),
    steps: strategySteps(r.steps),
    current: strOrNull(r.current),
    plan_topics: (Array.isArray(r.plan_topics) ? r.plan_topics : [])
      .filter((t): t is Record<string, unknown> => !!t && typeof t === "object" && !Array.isArray(t))
      .map((t) => ({ key: str(t.key), query: str(t.query), ymyl: strOrNull(t.ymyl), ymyl_prev: strOrNull(t.ymyl_prev), ...(t.ymyl_source === "default" || t.ymyl_source === "explicit" ? { ymyl_source: t.ymyl_source } : {}), client_note: strOrNull(t.client_note) })),
  };
}

const STEP_ACTIONS: AdminStrategyStep["action"][] = ["month_override", "open_brief", "topics_input", "review", "ymyl"];

function strategySteps(raw: unknown): AdminStrategyStep[] {
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  return (Array.isArray(raw) ? raw.filter(isObj) : []).map((s) => ({
    key: str(s.key),
    title: str(s.title),
    done: s.done === true,
    state: s.state === "done" || s.state === "current" ? s.state : "pending",
    who: s.who === "admin" || s.who === "client" || s.who === "system" ? s.who : null,
    text: str(s.text),
    action: STEP_ACTIONS.includes(s.action as AdminStrategyStep["action"]) ? (s.action as AdminStrategyStep["action"]) : null,
    at: strOrNull(s.at),
  }));
}

function adminReview(raw: unknown): AdminStrategyReview {
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  const r = isObj(raw) ? raw : {};
  const dec = (v: unknown, fallback: StrategyDecision): StrategyDecision => (STRATEGY_DECISIONS.includes(v as StrategyDecision) ? (v as StrategyDecision) : fallback);
  return {
    version: typeof r.version === "number" ? r.version : null,
    stale: strings(r.stale),
    pages: pageIndex(r.pages),
    topics: (Array.isArray(r.topics) ? r.topics.filter(isObj) : []).map((t) => {
      const n = isObj(t.nearest) ? t.nearest : null;
      const rv = isObj(t.review) && (t.review.decision === "new" || t.review.decision === "refuse") ? t.review : null;
      return {
        key: str(t.key),
        query: str(t.query),
        cluster: str(t.cluster),
        decision: dec(t.decision, "check"),
        rule_decision: dec(t.rule_decision, "check"),
        decision_reason: str(t.decision_reason),
        nearest: n ? { url: strOrNull(n.url), title: strOrNull(n.title) } : null,
        review: rv ? { decision: rv.decision as "new" | "refuse", reason: strOrNull(rv.reason), at: strOrNull(rv.at) } : null,
      };
    }),
  };
}

export function normalizeGenerationInput(raw: unknown): GenerationInputPreview {
  const r = asObj(raw);
  const b = r.blocked && typeof r.blocked === "object" && !Array.isArray(r.blocked) ? (r.blocked as Record<string, unknown>) : null;
  const br = r.brief && typeof r.brief === "object" && !Array.isArray(r.brief) ? (r.brief as Record<string, unknown>) : {};
  const obj = (x: unknown): Record<string, unknown> => (x && typeof x === "object" && !Array.isArray(x) ? (x as Record<string, unknown>) : {});
  const list = (x: unknown): Record<string, unknown>[] => (Array.isArray(x) ? x.map(obj) : []);
  return {
    slug: str(r.slug),
    blocked: b ? { code: str(b.code), message: str(b.message) } : null,
    topics: list(r.topics).map((x) => ({ key: str(x.key), slug: str(x.slug), primary_query: str(x.primary_query), decision: str(x.decision), closest: str(x.closest), demand: str(x.demand), ymyl: strOrNull(x.ymyl), ...(x.ymyl_source === "default" || x.ymyl_source === "explicit" ? { ymyl_source: x.ymyl_source } : {}) })),
    skipped: list(r.skipped).map((x) => ({ key: str(x.key), query: str(x.query), reason: str(x.reason) })),
    plan_sha: str(r.plan_sha),
    ymyl_values: stringList(r.ymyl_values),
    brief: { ready: br.ready === true, approved: br.approved === true },
    pages: typeof r.pages === "number" && Number.isInteger(r.pages) && r.pages >= 0 ? r.pages : 0,
  };
}

export function normalizeTopicsInput(raw: unknown): TopicsInputPreview {
  const r = asObj(raw);
  const b = r.blocked && typeof r.blocked === "object" && !Array.isArray(r.blocked) ? (r.blocked as Record<string, unknown>) : null;
  const br = r.brief && typeof r.brief === "object" && !Array.isArray(r.brief) ? (r.brief as Record<string, unknown>) : {};
  return {
    slug: str(r.slug),
    blocked: b ? { code: str(b.code), message: str(b.message) } : null,
    brief: { ready: br.ready === true, approved: br.approved === true, full_sha: str(br.full_sha), deletion_pending: br.deletion_pending === true },
    pages: typeof r.pages === "number" && Number.isInteger(r.pages) && r.pages >= 0 ? r.pages : 0,
  };
}

/** GET /api/analysis (решение 958): этапы по порядку ANALYSIS_KEYS; незнакомый ключ отбрасывается, незнакомое состояние
 * становится «failed» (честнее, чем «готово»), отсутствующий этап «нет данных» не выдумывается: его просто нет. */
export function normalizeAnalysis(raw: unknown): AnalysisState {
  const r = asObj(raw);
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  const stages: AnalysisStage[] = [];
  for (const o of (Array.isArray(r.stages) ? r.stages : []).filter(isObj)) {
    if (!ANALYSIS_KEYS.includes(o.key as AnalysisKey) || stages.some((s) => s.key === o.key)) continue;
    stages.push({
      key: o.key as AnalysisKey,
      state: ANALYSIS_STATES.includes(o.state as AnalysisStageState) ? (o.state as AnalysisStageState) : "failed",
      reason: strOrNull(o.reason),
      at: strOrNull(o.at),
      detail: isObj(o.detail) ? o.detail : {},
    });
  }
  stages.sort((a, b) => ANALYSIS_KEYS.indexOf(a.key) - ANALYSIS_KEYS.indexOf(b.key));
  const candidates = (Array.isArray(r.candidates) ? r.candidates : [])
    .filter(isObj)
    .filter((c) => typeof c.host === "string" && c.host !== "")
    .map((c) => ({ host: str(c.host), answers: typeof c.answers === "number" ? c.answers : 0 }));
  return { stages, candidates };
}

export function normalizeSitePlan(raw: unknown): SitePlanState {
  const r = asObj(raw);
  const isObj = (x: unknown): x is Record<string, unknown> => !!x && typeof x === "object" && !Array.isArray(x);
  let plan: OptimizationPlan | null = null;
  if (isObj(r.plan)) {
    const p = r.plan;
    const crawl = isObj(p.crawl) ? p.crawl : {};
    const totals = isObj(p.totals) ? p.totals : {};
    const items: PlanItem[] = (Array.isArray(p.items) ? p.items : []).filter(isObj).map((o) => {
      const adapter = isObj(o.adapter) ? o.adapter : {};
      return {
        id: str(o.id),
        group: str(o.group),
        kind: o.kind === "recommendation" ? "recommendation" : "problem",
        priority: PLAN_PRIORITIES.includes(o.priority as PlanPriority) ? (o.priority as PlanPriority) : "low",
        title: str(o.title),
        what: str(o.what),
        where: strings(o.where),
        count: count(o.count),
        of: count(o.of),
        why: str(o.why),
        fix: str(o.fix),
        fix_by: strings(o.fix_by).filter((x): x is PlanRole => PLAN_ROLES.includes(x as PlanRole)),
        adapter: { fits: adapter.fits === true, available: adapter.available === true, note: strOrNull(adapter.note) },
        source: planSource(o.source) ?? { name: "нет данных", kind: "", checked_at: null },
      };
    });
    const coverage: PlanCoverage[] = (Array.isArray(p.coverage) ? p.coverage : []).filter(isObj).map((o) => ({
      id: str(o.id),
      title: str(o.title),
      group: str(o.group),
      status: o.status === "ok" || o.status === "problem" ? o.status : "no_data",
      reason: strOrNull(o.reason),
      source: planSource(o.source),
    }));
    plan = {
      status: p.status === "ok" ? "ok" : "no_data",
      reason: strOrNull(p.reason),
      site_url: strOrNull(p.site_url),
      engine: str(p.engine),
      checked_at: strOrNull(p.checked_at),
      built_at: strOrNull(p.built_at),
      crawl: { checked: count(crawl.checked), found: count(crawl.found), stop: strOrNull(crawl.stop), partial: crawl.partial === true, skipped_by_robots: count(crawl.skipped_by_robots) },
      items,
      coverage,
      totals: { items: count(totals.items), high: count(totals.high), medium: count(totals.medium), low: count(totals.low), checks: count(totals.checks), ok: count(totals.ok), no_data: count(totals.no_data) },
      groups: isObj(p.groups) ? Object.fromEntries(Object.entries(p.groups).filter((e): e is [string, string] => typeof e[1] === "string")) : {},
      note: str(p.note),
    };
  }
  return {
    site: strOrNull(r.site),
    running: r.running === true,
    started_at: strOrNull(r.started_at),
    finished_at: strOrNull(r.finished_at),
    plan,
    outdated: r.outdated === true,
    retry_after: count(r.retry_after),
    waiting: r.waiting === true,
    retry_at: strOrNull(r.retry_at),
  };
}

export function normalizeNotifyOverview(raw: unknown): NotifyOverview {
  const r = asObj(raw);
  const kinds = Array.isArray(r.kinds)
    ? r.kinds
        .map((k) => (k && typeof k === "object" ? (k as Record<string, unknown>) : null))
        .filter((k): k is Record<string, unknown> => k !== null && KINDS.includes(k.kind as NotifyKind))
        .map((k) => ({ kind: k.kind as NotifyKind, available: k.available === true }))
    : [];
  const bot = str(r.bot);
  return {
    configured: r.configured === true,
    bot: bot === "" ? null : bot,
    frequencies: stringList(r.frequencies).filter((f): f is NotifyFrequency => FREQS.includes(f as NotifyFrequency)),
    kinds,
    max_chats: posInt(r.max_chats, 5),
    chats: Array.isArray(r.chats) ? r.chats.map(normalizeNotifyChat) : [],
  };
}

export function normalizeNotifyCode(raw: unknown): NotifyCode {
  const r = asObj(raw);
  const purpose = r.purpose === "group" || r.purpose === "channel" ? r.purpose : "private";
  const link = typeof r.link === "string" && /^https:\/\/t\.me\//.test(r.link) ? r.link : null; // только ссылка на t.me: ответ не уводит на чужой сайт
  if (typeof r.code !== "string" || r.code === "") throw new ApiRequestError("bad_response", 502);
  return { code: r.code, link, purpose: purpose as NotifyPurpose, expires_at: str(r.expires_at), instruction: str(r.instruction) };
}

export const DEFAULT_API_ORIGIN = "https://api.echo-ai.tech";

/** Заголовок аккаунта вкладки (docs/ACCOUNT-SWITCH.md): для /api и для выхода из текущего аккаунта (вкладка под прежним
 * аккаунтом не закроет чужой текущий вход); остальные маршруты входа /auth его не получают. */
const ACCOUNT_AUTH_PATHS = new Set(["/auth/logout", "/auth/logout-all"]);
function accountHeader(path: string): Record<string, string> {
  const id = expectedAccount();
  return id && (!path.startsWith("/auth/") || ACCOUNT_AUTH_PATHS.has(path)) ? { [ACCOUNT_HEADER]: id } : {};
}

const ACCOUNT_ROLES: ReadonlySet<string> = new Set(["client", "admin", "super_admin"]);

/** Ответ GET /auth/accounts: записи без ключа нужного вида и с неизвестной ролью отбрасываются. */
export function normalizeBrowserAccounts(raw: unknown): BrowserAccount[] {
  const list = raw && typeof raw === "object" && Array.isArray((raw as { accounts?: unknown }).accounts) ? (raw as { accounts: unknown[] }).accounts : [];
  const out: BrowserAccount[] = [];
  for (const item of list.slice(0, 10)) {
    if (!item || typeof item !== "object") continue;
    const r = item as Record<string, unknown>;
    if (typeof r.key !== "string" || !/^[0-9a-f]{20}$/.test(r.key) || typeof r.role !== "string" || !ACCOUNT_ROLES.has(r.role)) continue;
    out.push({
      key: r.key,
      name: typeof r.name === "string" && r.name.trim() ? r.name.slice(0, 200) : null,
      hint: typeof r.hint === "string" && r.hint ? r.hint.slice(0, 200) : null,
      role: r.role as PlatformRole,
      method: typeof r.method === "string" ? r.method : null,
      current: r.current === true,
    });
  }
  return out;
}

const WRITE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
/** Ответы, после которых вкладка перечитывает /api/me (A10-01, Issue #623): проект запроса не тот, что на экране. */
const CHANGED_CODES = new Set(["project_mismatch", "project_required"]);

/** Маршруты без кабинета проекта: выход из поддержки, свой аккаунт (сервер сам решает, что можно в поддержке). */
const ACCOUNT_PATHS = ["/api/support/", "/api/account/"];
/** И еще маршруты, которым проект вкладки не нужен: список и создание проектов, админка. */
const PROJECT_FREE_PATHS = [...ACCOUNT_PATHS, "/api/projects", "/api/admin/"];
/** POST без введенных человеком данных (поиск, проверка, начало входа или изучения): прервали, терять нечего. */
export const LOOKUP_PATHS = new Set([
  "/api/audit/claim/check",
  "/api/company-profile/start",
  "/api/company-profile/refresh",
  "/api/connections/yandex/start",
  "/api/connections/google/start",
  "/api/site/lead-goals/list",
  "/api/connections/yandex/discover",
  "/api/connections/google/discover",
  "/api/connections/wordpress/authorize",
  "/api/connections/wordpress/check",
  "/api/site/probe",
  "/api/site/webmaster/check",
  "/api/publish-connection/check",
  "/api/repo-access/check",
  "/api/repo-access/format/detect",
  "/api/repo-access/github-app/start",
  "/api/site/plan",
  "/api/site/plan/auto",
  "/api/notify/telegram/codes",
  "/api/blog/check",
]);
/** То же для путей с id: проверка правки сайта и текст для ручной публикации. */
const LOOKUP_BY_ID = /^\/api\/(site\/edit\/[^/]+\/check|articles\/[^/]+\/manual\/[^/]+\/text)$/;
const under = (path: string, prefixes: string[]) => prefixes.some((p) => path.startsWith(p));

/**
 * Изменяющий запрос кабинета, который вкладка не отправляет (A10-01, Issue #623):
 * - support_read_only: вкладка в режиме поддержки, кабинет клиента только для просмотра (выход из режима, из аккаунта
 *   и маршруты своего аккаунта /api/account остаются: их в поддержке разрешает или отклоняет сервер);
 * - project_changed: вкладка показывает кабинет проекта, а проекта вкладки нет (его сняли после 404 project_not_found,
 *   /api/me еще не ответил). Без заголовка сервер записал бы данные экрана в оставшийся проект (приемка PR 700, Н1).
 */
function blockedWrite(method: string, path: string, project: string | null): "support_read_only" | "project_changed" | null {
  if (!WRITE_METHODS.has(method) || !path.startsWith("/api/")) return null;
  const view = tabView();
  if (!view) return null;
  if (view.support) return under(path, ACCOUNT_PATHS) ? null : "support_read_only";
  if (!project && !under(path, PROJECT_FREE_PATHS)) return "project_changed";
  return null;
}

function refuse(code: "support_read_only" | "project_changed"): never {
  if (code === "project_changed") {
    emitProjectChanged();
    throw new ApiRequestError(code, 409);
  }
  throw new ApiRequestError(code, 403);
}

/**
 * Ответ выполнен не по тому клиенту, что показан во вкладке (A10-01, Issue #623): сервер назвал другого клиента или
 * другой признак поддержки. /api/me не сверяется: он и задает, что показывает вкладка.
 */
function servedElsewhere(res: Response, path: string): boolean {
  const view = tabView();
  if (!view || path === "/api/me") return false;
  const client = res.headers?.get?.(CLIENT_HEADER);
  if (typeof client !== "string" || client === "") return false;
  return client !== view.client || (res.headers.get(SUPPORT_HEADER) === "1") !== view.support;
}

/** Запись успела выполниться по прежнему кабинету (вкладка сменилась, пока шел ответ): «ничего не сохранено» было бы неверно. */
function elsewhereCode(res: Response, method: string): "project_changed" | "project_changed_done" {
  return res.ok && WRITE_METHODS.has(method) ? "project_changed_done" : "project_changed";
}

/**
 * Боевой клиент: запросы с cookie сеанса (credentials: include), без токенов в коде.
 * screen: кабинет, для которого открыт экран (forScreen, Issue #1269).
 */
export function createHttpApi(origin: string = DEFAULT_API_ORIGIN, fetchFn: typeof fetch = (...a) => fetch(...a), screen: TabView | null = null): Api {
  /**
   * Вкладка уже показывает другой кабинет, а код прежнего экрана продолжает работу: его следующий запрос ушел бы с
   * проектом нового. Такой запрос не отправляется; о прерванной записи человеку скажет Layout.
   */
  function refuseLeft(method: string, path: string): void {
    if (!screen || !leftView(screen) || !path.startsWith("/api/") || under(path, PROJECT_FREE_PATHS)) return;
    leftUnsaved(method, path);
    throw new ApiRequestError("project_changed", 409);
  }
  /** Запись прежнего экрана прервана либо закончилась уже после смены: код экрана дальше не идет, остальное не сохранено. */
  function leftUnsaved(method: string, path: string): void {
    if (!screen || screen.support || !leftView(screen) || !WRITE_METHODS.has(method)) return;
    if (!LOOKUP_PATHS.has(path.split("?")[0]!) && !LOOKUP_BY_ID.test(path) && !under(path, PROJECT_FREE_PATHS)) emitLeftUnsaved(screen.client);
  }

  async function call<T>(method: string, path: string, body?: unknown, opts: { allow401?: boolean; project?: string; signal?: AbortSignal } = {}): Promise<T | null> {
    let res: Response;
    refuseLeft(method, path);
    const project = opts.project ?? activeProject();
    const place = here();
    const refused = blockedWrite(method, path, project);
    if (refused) refuse(refused);
    try {
      res = await fetchFn(`${origin}${path}`, {
        method,
        credentials: "include",
        headers: {
          Accept: "application/json",
          ...(body === undefined ? {} : { "Content-Type": "application/json" }),
          ...(project && !path.startsWith("/auth/") ? { [PROJECT_HEADER]: project } : {}),
          ...accountHeader(path),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
        ...(opts.signal ? { signal: opts.signal } : {}),
      });
    } catch {
      leftUnsaved(method, path);
      if (!opts.signal?.aborted && path !== "/api/help") noteError("network", place);
      throw new ApiRequestError("network", 0);
    }
    if (res.status === 401 && opts.allow401) return null;
    if (res.status === 401) emitUnauthorized();
    if (servedElsewhere(res, path)) {
      emitProjectChanged();
      leftUnsaved(method, path);
      throw new ApiRequestError(elsewhereCode(res, method), 409);
    }
    if (!res.ok) {
      leftUnsaved(method, path);
      let code = `http_${res.status}`;
      const data: ApiErrorData = {};
      try {
        const j = (await res.json()) as { error?: unknown; attempts_left?: unknown; retry_after?: unknown; reason?: unknown; index?: unknown; field?: unknown; code?: unknown; limit?: unknown; brief_value?: unknown; draft_value?: unknown; new_items?: unknown; last_run_at?: unknown; shape?: unknown; overlaps?: unknown; client_id?: unknown };
        if (typeof j.error === "string") code = j.error;
        if (typeof j.client_id === "string") data.client_id = j.client_id;
        if (typeof j.code === "string" && /^[a-z0-9_]{1,40}$/.test(j.code)) data.detail = j.code;
        if (Array.isArray(j.overlaps)) data.overlaps = j.overlaps.filter(isRec).filter((x) => isoDay(x.period_from) && isoDay(x.period_to))
          .map((x) => ({ period_from: String(x.period_from), period_to: String(x.period_to), same_money: x.same_money === true,
            ...(typeof x.payment_id === "string" ? { payment_id: x.payment_id } : {}) }));
        if (typeof j.shape === "string") data.shape = j.shape.slice(0, 1500);
        if (typeof j.attempts_left === "number" && Number.isFinite(j.attempts_left)) data.attempts_left = Math.max(0, Math.floor(j.attempts_left));
        if (typeof j.retry_after === "number" && Number.isFinite(j.retry_after)) data.retry_after = Math.max(1, Math.ceil(j.retry_after));
        if (typeof j.reason === "string" && /^[a-z0-9_]{1,40}$/.test(j.reason)) data.reason = j.reason;
        if (typeof j.index === "number" && Number.isInteger(j.index) && j.index >= 0) data.index = j.index;
        if (typeof j.field === "string" && j.field.length <= 40) data.field = j.field;
        // «О компании» (решение 935): оба значения поля при field_changed и новые элементы при version_conflict подтверждения
        if (typeof j.brief_value === "string" && j.brief_value.length <= 6000) data.brief_value = j.brief_value;
        if (typeof j.draft_value === "string" && j.draft_value.length <= 6000) data.draft_value = j.draft_value;
        if (Array.isArray(j.new_items)) data.new_items = itemIdList(j.new_items); // строки или {field, id} (решение 967)
        if (typeof j.limit === "number" && Number.isInteger(j.limit) && j.limit > 0) data.limit = j.limit;
        if (typeof j.last_run_at === "string" && j.last_run_at.length <= 40 && Number.isFinite(Date.parse(j.last_run_at))) data.last_run_at = j.last_run_at;
      } catch {
        /* тело не JSON: остается код по статусу */
      }
      if (data.retry_after === undefined) {
        const ra = Number(res.headers?.get?.("Retry-After"));
        if (Number.isFinite(ra) && ra > 0) data.retry_after = Math.min(60, Math.ceil(ra));
      }
      if (res.status === 409 && code === "account_changed") emitAccountChanged(); // аккаунт сменили в другой вкладке
      if (res.status === 404 && code === "project_not_found" && project) {
        // проект вкладки больше не доступен человеку: забываем его, кабинет перечитает /api/me и покажет доступный
        if (activeProject() === project) setActiveProject(null);
        emitProjectLost();
      }
      if (CHANGED_CODES.has(code)) emitProjectChanged();
      if (path !== "/api/help") noteError(data.reason ?? data.detail ?? code, place); // отказ самого обращения шагу не причина
      throw new ApiRequestError(code, res.status, data);
    }
    if (res.status === 204) return null;
    const answer = (await res.json()) as T;
    if (path.startsWith("/api/connections/")) noteError(refusalIn(answer), place);
    return answer;
  }
  const must = async <T>(method: string, path: string, body?: unknown) => (await call<T>(method, path, body)) as T;

  /** Файл в теле запроса или в ответе (выписка CSV, выгрузка, шаблон). Ошибки разбираются так же, как у call. */
  async function raw(method: string, path: string, file?: Blob, json?: unknown, accept?: string): Promise<Response> {
    let res: Response;
    refuseLeft(method, path);
    const project = activeProject();
    const refused = blockedWrite(method, path, project);
    if (refused) refuse(refused);
    try {
      res = await fetchFn(`${origin}${path}`, {
        method,
        credentials: "include",
        headers: {
          ...(json !== undefined
            ? { Accept: accept ?? "application/zip, application/json", "Content-Type": "application/json" }
            : file === undefined
              ? { Accept: accept ?? "application/json, text/csv" }
              : { Accept: "application/json", "Content-Type": "text/csv" }),
          ...(project ? { [PROJECT_HEADER]: project } : {}),
          ...accountHeader(path),
        },
        body: json !== undefined ? JSON.stringify(json) : file,
      });
    } catch {
      throw new ApiRequestError("network", 0);
    }
    if (res.status === 401) emitUnauthorized();
    if (servedElsewhere(res, path)) {
      emitProjectChanged();
      throw new ApiRequestError(elsewhereCode(res, method), 409);
    }
    if (!res.ok) {
      let code = `http_${res.status}`;
      const data: ApiErrorData = {};
      try {
        const j = (await res.json()) as { error?: unknown; index?: unknown; field?: unknown };
        if (typeof j.error === "string") code = j.error;
        if (typeof j.index === "number" && Number.isInteger(j.index) && j.index >= 0) data.index = j.index;
        if (typeof j.field === "string" && j.field.length <= 40) data.field = j.field;
      } catch {
        /* тело не JSON: остается код по статусу */
      }
      if (res.status === 409 && code === "account_changed") emitAccountChanged();
      if (CHANGED_CODES.has(code)) emitProjectChanged();
      throw new ApiRequestError(code, res.status, data);
    }
    return res;
  }

  /** «Правка страниц» по одному адресу для владельца и по другому для сотрудника: действия и ответы одинаковы. */
  const pageMergeApi = (base: string): PageMergeApi => ({
    getPageMerge: async () => normalizePageMerge(await must<unknown>("GET", base)),
    setPageMergePermission: async (enabled, seen) => normalizePageMerge(await must<unknown>("PUT", `${base}/permission`, { enabled, ...seen })),
    proposePageMerge: async (rows) => {
      const raw = await must<unknown>("POST", `${base}/proposals`, { rows });
      return { state: normalizePageMerge(raw), results: recs(asObj(raw).results).map((r) => ({ url: str(r.url), error: strOrNull(r.error) })) };
    },
    approvePageMerge: async (items) => normalizePageMerge(await must<unknown>("POST", `${base}/approve`, { items })),
    actPageMerge: async (kind, ids) => normalizePageMerge(await must<unknown>("POST", `${base}/${kind}`, { ids })),
    nudgePageMerge: async (kind) => normalizePageMerge(await must<unknown>("POST", `${base}/${kind}`)),
  });
  const pageEditApi = (base: string, lift: string): PageEditApi => ({
    getPageLift: async () => normalizePageLift(await must<unknown>("GET", lift)),
    getPageEdit: async () => normalizePageEdit(await must<unknown>("GET", base)),
    setPageEditPermission: async (enabled, seen) => normalizePageEdit(await must<unknown>("PUT", `${base}/permission`, { enabled, ...seen })),
    readPageForEdit: async (url) => normalizePageEditPage(await must<unknown>("POST", `${base}/read`, { url })),
    proposePageEdit: async (input) => normalizePageEdit(await must<unknown>("POST", `${base}/proposals`, input)),
    findPageLinks: async (url, source) => normalizePageLinks(await must<unknown>("POST", `${base}/links`, { url, source })),
    proposePageLink: async (input) => normalizePageEdit(await must<unknown>("POST", `${base}/links/proposals`, input)),
    autoPageLink: async (url) => normalizePageEdit(await must<unknown>("POST", `${base}/links/auto`, { url })),
    approvePageLinks: async (items) => normalizePageEdit(await must<unknown>("POST", `${base}/links/approve`, { items })),
    approvePageEdit: async (id, previewSha) => normalizePageEdit(await must<unknown>("POST", `${base}/${encodeURIComponent(id)}/approve`, { preview_sha: previewSha })),
    actPageEdit: async (id, kind) => normalizePageEdit(await must<unknown>("POST", `${base}/${encodeURIComponent(id)}/${kind}`)),
  });

  return {
    forScreen: (view) => createHttpApi(origin, fetchFn, view),
    startLogin: async (offer: boolean) => {
      const r = await must<{ url?: unknown }>("POST", "/auth/yandex/start", { consent: true, offer });
      if (typeof r.url !== "string" || !isYandexUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    authMethods: async (): Promise<AuthMethods> => {
      // Любой сбой (сеть, не тот ответ): показываем только Яндекс, форму почты не выдумываем.
      try {
        const r = await call<{ yandex?: unknown; email?: unknown; password?: unknown }>("GET", "/auth/methods");
        const email = r?.email === true;
        return { yandex: true, email, password: email && r?.password === true };
      } catch {
        return { yandex: true, email: false, password: false };
      }
    },
    startEmailLogin: async (email: string) => normalizeCodeSent(await must<unknown>("POST", "/auth/email/start", { email, consent: true })),
    verifyEmailLogin: async (code: string, offer: boolean): Promise<EmailLoginResult> => {
      const r = await must<{ created?: unknown; password_offer?: unknown } | null>("POST", "/auth/email/verify", { code, offer });
      return { created: r?.created === true, password_offer: r?.password_offer === true };
    },
    loginPassword: async (email: string, password: string) => {
      await must("POST", "/auth/email/password", { email, password, consent: true });
    },
    setStartPage: async (page: string | null) => {
      await must<unknown>("PUT", "/api/account/start-page", { page });
    },
    loginMethods: async () => normalizeLoginMethods(await must<unknown>("GET", "/api/account/login-methods")),
    setPassword: async (password: string, currentPassword?: string) =>
      endedCount(await must<unknown>("POST", "/api/account/password", currentPassword ? { password, current_password: currentPassword } : { password })),
    removePassword: async (currentPassword?: string) =>
      endedCount(await must<unknown>("POST", "/api/account/password/remove", currentPassword ? { current_password: currentPassword } : {})),
    unlinkYandex: async () => endedCount(await must<unknown>("POST", "/api/account/yandex/unlink")),
    unlinkEmail: async () => endedCount(await must<unknown>("POST", "/api/account/email/unlink")),
    listSessions: async () => normalizeSessions(await must<unknown>("GET", "/api/account/sessions")),
    endSession: async (id: string) => {
      await must("POST", `/api/account/sessions/${encodeURIComponent(id)}/end`);
    },
    startAccountEmail: async (email: string) => normalizeCodeSent(await must<unknown>("POST", "/api/account/email/start", { email })),
    verifyAccountEmail: async (code: string) => {
      const r = await must<{ merged?: unknown }>("POST", "/api/account/email/verify", { code });
      return { merged: r?.merged === true };
    },
    linkYandex: async () => {
      const r = await must<{ url?: unknown }>("POST", "/api/account/yandex/link");
      if (typeof r.url !== "string" || !isYandexUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    me: async (project?: string, firstScreen = false) => {
      // На первом экране до этого ответа ничего нет: зависший запрос дает сообщение и «Повторить», а не вечную заставку
      const late = new AbortController();
      const timer = firstScreen ? setTimeout(() => late.abort(), ME_WAIT_MS) : undefined;
      try {
        const raw = await call<unknown>("GET", "/api/me", undefined, { allow401: true, project, signal: late.signal });
        return raw ? normalizeMe(raw) : null;
      } catch (e) {
        throw late.signal.aborted ? new ApiRequestError("timeout", 0) : e;
      } finally {
        clearTimeout(timer);
      }
    },
    teamSetting: () => must<{ project_id: string | null }>("GET", "/api/projects/team"),
    setTeamProject: (project_id) => must<{ project_id: string | null }>("PUT", "/api/projects/team", { project_id }),
    listProjects: async () => normalizeProjectList(await must<unknown>("GET", "/api/projects")),
    sitesOverview: async () => normalizeSites(await must<unknown>("GET", "/api/projects/overview")),
    siteSummary: async (id) => normalizeSites(await must<unknown>("GET", `/api/projects/${encodeURIComponent(id)}/overview`))[0] ?? null,
    siteConnections: async (id) => normalizeSiteConnections(await must<unknown>("GET", `/api/projects/${encodeURIComponent(id)}/connections`)),
    siteReport: async (id) => normalizeSiteReport(await must<unknown>("GET", `/api/projects/${encodeURIComponent(id)}/weekly-report`)),
    siteReportPdf: async (id, week) => (await raw("GET", `/api/projects/${encodeURIComponent(id)}/weekly-report.pdf?week=${encodeURIComponent(week)}`, undefined, undefined, "application/pdf, application/json")).blob(),
    sendSiteReport: async (id, chatId, week) => ({
      now: asObj(await must<unknown>("POST", `/api/projects/${encodeURIComponent(id)}/weekly-report/telegram`, { chat_id: chatId, week_start: week })).now === true,
    }),
    sendReportSample: async (id, chatId) => ({
      now: asObj(await must<unknown>("POST", `/api/projects/${encodeURIComponent(id)}/weekly-report/chats/${encodeURIComponent(chatId)}/sample`)).now === true,
    }),
    chooseReports: async (id, chatId, choice) => {
      await must<unknown>("PUT", `/api/projects/${encodeURIComponent(id)}/weekly-report/chats/${encodeURIComponent(chatId)}/kinds`, choice);
    },
    chooseReportTopic: async (id, chatId, link) => ({
      thread_id: intOrNull(asObj(await must<unknown>("PUT", `/api/projects/${encodeURIComponent(id)}/weekly-report/chats/${encodeURIComponent(chatId)}/topic`, { link })).thread_id),
    }),
    connectReportGroup: async (id) => normalizeReportGroupLink(await must<unknown>("POST", `/api/projects/${encodeURIComponent(id)}/weekly-report/group`)),
    reportGroupState: async (id, linkId) => normalizeReportGroupState(await must<unknown>("GET", `/api/projects/${encodeURIComponent(id)}/weekly-report/group/${encodeURIComponent(linkId)}`)),
    disconnectReportChat: async (id, chatId) => {
      await must<unknown>("DELETE", `/api/projects/${encodeURIComponent(id)}/weekly-report/chats/${encodeURIComponent(chatId)}`);
    },
    createProject: async (input: ProjectInput) => projectOrFail(await must<unknown>("POST", "/api/projects", input)),
    selectProject: async (id: string) => projectOrFail(await must<unknown>("PUT", "/api/projects/current", { id })),
    renameProject: async (id: string, name: string) => projectOrFail(await must<unknown>("PATCH", `/api/projects/${encodeURIComponent(id)}`, { name })),
    logout: async () => {
      await call("POST", "/auth/logout");
    },
    logoutAll: async () => {
      await call("POST", "/auth/logout-all");
    },
    browserAccounts: async () => normalizeBrowserAccounts(await must<unknown>("GET", "/auth/accounts")),
    switchAccount: async (key: string) => {
      await must("POST", "/auth/switch", { key });
    },
    logoutBrowser: async () => {
      await must("POST", "/auth/logout-browser");
    },
    getDeletionRequest: async () => normalizeDeletionState(await must<unknown>("GET", "/api/me/deletion-request")),
    sendHelp: async (input) => {
      const number = asObj(await must<unknown>("POST", "/api/help", input)).number;
      if (typeof number !== "number") throw new ApiRequestError("bad_response", 0);
      return { number };
    },
    requestDeletion: async (confirm: string) => normalizeDeletionState(await must<unknown>("POST", "/api/me/deletion-request", { confirm })),
    withdrawDeletion: async () => normalizeDeletionState(await must<unknown>("DELETE", "/api/me/deletion-request")),
    listAttention: async () => normalizeAdminAttention(await must<unknown>("GET", "/api/admin/publications/attention")),
    decidePublication: async (clientId: string, publicationId: string, outcome: AttentionOutcome, url?: string, confirmed?: boolean) => {
      const r = asObj(
        await must<unknown>("POST", `/api/admin/publications/${encodeURIComponent(clientId)}/${encodeURIComponent(publicationId)}/decision`, {
          outcome,
          ...(url ? { url } : {}),
          ...(confirmed ? { confirmed: true } : {}),
        }),
      );
      return { status: str(r.status) };
    },
    decideBlogFile: async (fileId: string, outcome: BlogFileOutcome, confirmed?: boolean) => {
      const r = asObj(
        await must<unknown>("POST", `/api/admin/publications/files/${encodeURIComponent(fileId)}/decision`, {
          outcome,
          ...(confirmed ? { confirmed: true } : {}),
        }),
      );
      return { status: str(r.status) };
    },
    retryPublication: async (clientId: string, publicationId: string, confirmed?: boolean) => {
      const r = asObj(
        await must<unknown>("POST", `/api/admin/publications/${encodeURIComponent(clientId)}/${encodeURIComponent(publicationId)}/retry`, confirmed ? { confirmed: true } : {}),
      );
      return { status: str(r.status) };
    },
    confirmPrices: async (clientId, publicationId, prices) => {
      await must<unknown>("POST", `/api/admin/publications/${encodeURIComponent(clientId)}/${encodeURIComponent(publicationId)}/prices-checked`, { prices });
    },
    listManualMarks: async (clientId) => normalizeManualMarks(await must<unknown>("GET", `/api/admin/publications/${encodeURIComponent(clientId)}/manual`)),
    undoManualMark: async (clientId, publicationId, reason) => {
      const r = asObj(await must<unknown>("POST", `/api/admin/publications/${encodeURIComponent(clientId)}/${encodeURIComponent(publicationId)}/undo-published`, { reason }));
      return { status: str(r.status), sent_channels: ATTENTION_CHANNELS.filter((ch) => strings(r.sent_channels).includes(ch)) };
    },
    downloadRevisions: async (clientId: string) => (await raw("POST", `/api/admin/publications/${encodeURIComponent(clientId)}/revisions.md`)).blob(),
    listDeletionRequests: async (status?: DeletionStatus) =>
      normalizeAdminDeletionList(await must<unknown>("GET", `/api/admin/deletion-requests${status ? `?status=${encodeURIComponent(status)}` : ""}`)),
    decideDeletion: async (id: string, decision: "approve" | "decline", note: string) =>
      normalizeAdminDeletion(await must<unknown>("POST", `/api/admin/deletion-requests/${encodeURIComponent(id)}/${decision}`, { note })),
    reopenDeletion: async (id: string) =>
      normalizeAdminDeletion(await must<unknown>("POST", `/api/admin/deletion-requests/${encodeURIComponent(id)}/reopen`)),
    startSupport: async (clientId: string, reason: string) => {
      await call("POST", "/api/support/start", { client_id: clientId, reason });
    },
    endSupport: async () => {
      await call("POST", "/api/support/end");
    },
    getPublishing: async () => normalizePublishing(await must<unknown>("GET", "/api/publishing")),
    pausePublishing: async (reason: string) => normalizePublishing(await must<unknown>("POST", "/api/publishing/pause", { reason })),
    resumePublishing: async () => normalizePublishing(await must<unknown>("POST", "/api/publishing/resume")),
    turnSiteOff: async () => normalizeSiteOff(asObj(await must<unknown>("POST", "/api/site/off")).site_off),
    turnSiteOn: async () => normalizeSiteOff(asObj(await must<unknown>("POST", "/api/site/on")).site_off),
    startConnect: async (opts?: { webmasterAccess: "statistics" }) => {
      const body = opts?.webmasterAccess === "statistics" ? { webmaster_access: "statistics" } : undefined;
      const r = await must<{ url?: unknown }>("POST", "/api/connections/yandex/start", body);
      if (typeof r.url !== "string" || !isYandexUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    discover: () => must<DiscoverResponse>("POST", "/api/connections/yandex/discover"),
    startGoogleConnect: async (opts?: { ga4?: boolean; add?: boolean }) => {
      const body = { ...(opts?.ga4 ? { ga4: true } : {}), ...(opts?.add ? { add: true } : {}) };
      const r = await must<{ url?: unknown }>("POST", "/api/connections/google/start", Object.keys(body).length ? body : undefined);
      if (typeof r.url !== "string" || !isGoogleUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    discoverGoogle: async () => normalizeGoogleDiscover(await must<unknown>("POST", "/api/connections/google/discover")),
    saveGoogleSite: (input: GoogleSiteInput) => must<Site>("PUT", "/api/site/google", input),
    revokeGoogle: async (expected) => {
      // Нет явного true = Google отзыв не подтвердил: клиенту советуем проверить доступы, а не говорим «отозвано».
      const r = asObj(await must<unknown>("DELETE", ifShown("/api/connections/google", expected)));
      return { google_revoked: r.google_revoked === true, ...(r.google_shared === true ? { google_shared: true } : {}) };
    },
    saveSite: (input: SiteInput) => must<Site>("PUT", "/api/site", input),
    listLeadGoals: async () => normalizeLeadGoals(await must<unknown>("POST", "/api/site/lead-goals/list")),
    saveBlogPlace: (place: BlogPlace | null, url?: string | null) => must<Site>("PUT", "/api/site/blog-place", { place, url: url ?? null }),
    chooseLeadGoals: (counterId: string, ids: string[]) => must<Site>("PUT", "/api/site/lead-goals", { counter_id: counterId, goal_ids: ids }),
    probeSite: (url: string) => must<SiteProbe>("POST", "/api/site/probe", { url }),
    getAccessLink: () => must<AccessLink>("GET", "/api/access-link"),
    issueAccessLink: (domain, link, forget, setup, blog) => must<AccessLink>("POST", "/api/access-link", { domain, ...(link === undefined ? {} : { link }), ...(forget ? { forget } : {}), ...(setup ? { setup } : {}), ...(blog ? { blog, blog_counter: true } : {}) }),
    addAccessBlog: (domain, blog) => must<AccessLink>("POST", "/api/access-link/blog", { domain, blog, blog_counter: true }),
    revokeAccessLink: (domain, link) => must<AccessLink>("POST", "/api/access-link/revoke", { domain, ...(link === undefined ? {} : { link }) }),
    getProbe: () => call<SiteProbe>("GET", "/api/site/probe"),
    getSiteHealth: async () => normalizeSiteHealth(await must<unknown>("GET", "/api/site/health")),
    getMetricPeriods: async (source: MetricDaySource, period: AnalyticsPeriod, opts?: { range?: DateRange; scope?: MetricScope }) =>
      normalizeMetricPeriods(await must<unknown>("GET", `/api/site/health/periods?${periodQuery({ source, period }, period, opts?.range, opts?.scope)}`), period),
    getFreshNumbers: async () => normalizeFreshNumbers(await must<unknown>("GET", "/api/site/health/fresh")),
    getChartMarkers: async (period: AnalyticsPeriod, range?: DateRange) =>
      normalizeChartMarkers(await must<unknown>("GET", `/api/site/health/markers?${periodQuery({}, period, range)}`)),
    getInsights: async (period: AnalyticsPeriod, range?: DateRange) =>
      normalizeInsights(await must<unknown>("GET", `/api/site/health/insights?${periodQuery({}, period, range)}`), period),
    getHomeResults: async (period: MetricPeriod) =>
      normalizeHomeResults(await must<unknown>("GET", `/api/home/results?period=${encodeURIComponent(period)}`), period),
    getMetricHistory: async (source: string, weeks = 13) =>
      normalizeMetricSeries(await must<unknown>("GET", `/api/site/health/history?source=${encodeURIComponent(source)}&weeks=${Math.floor(weeks)}`)),
    getTrafficSources: async (days: 28 | 90, opts?: { range?: DateRange; source?: "all" | "yandex" | "google" }) => {
      const q = new URLSearchParams();
      // свой диапазон вместо days: оба вместе сервер отвергает (bad_range)
      if (opts?.range) { q.set("from", opts.range.from); q.set("to", opts.range.to); } else q.set("days", String(days));
      if (opts?.source && opts.source !== "all") q.set("source", opts.source);
      return normalizeTrafficSources(await must<unknown>("GET", `/api/site/traffic-sources?${q}`), days);
    },
    getArticlesContribution: async (period: AnalyticsPeriod, range?: DateRange) =>
      normalizeArticlesContribution(await must<unknown>("GET", `/api/site/articles-contribution?${periodQuery({}, period, range)}`), period),
    getArticlesAi: async () => normalizeArticlesAi(await must<unknown>("GET", "/api/site/articles-ai")),
    getArticleVisits: (period) => must("GET", `/api/site/article-visits?period=${period}`),
    getSitePages: async (period: AnalyticsPeriod, range?: DateRange) =>
      normalizeSitePages(await must<unknown>("GET", `/api/site/pages?${periodQuery({}, period, range)}`), period),
    getPageWatch: async () => normalizePageWatch(await must<unknown>("GET", "/api/site/page-watch")),
    savePageWatch: async (input) => normalizePageWatch(await must<unknown>("PUT", "/api/site/page-watch/settings", input)),
    decidePage: async (input) => normalizePageWatch(await must<unknown>("POST", "/api/site/page-watch/tasks", input)),
    setPageTrial: async (on) => normalizePageWatch(await must<unknown>("PUT", "/api/site/page-watch/trial", { on })),
    getPageImprove: async () => normalizePageImprove(await must<unknown>("GET", "/api/site/page-improve")),
    ...pageEditApi("/api/site/page-edit", "/api/site/page-lift"),
    ...pageMergeApi("/api/site/page-merge"),
    clientPageMerge: (clientId) => pageMergeApi(`/api/admin/clients/${encodeURIComponent(clientId)}/page-merge`),
    getClientWebmasterDetails: async (clientId) =>
      normalizeWebmasterDetails(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/webmaster-details`)),
    clientPageEdit: (clientId) => pageEditApi(`/api/admin/clients/${encodeURIComponent(clientId)}/page-edit`, `/api/admin/clients/${encodeURIComponent(clientId)}/page-edit/near`),
    getSearchSplit: async () => normalizeSearchSplit(await must<unknown>("GET", "/api/site/health/search-split")),
    listMonthlyReports: async () => normalizeMonthlyReports(await must<unknown>("GET", "/api/reports/monthly")),
    getMonthlyReport: async (month: string) => normalizeMonthlyReport(await must<unknown>("GET", `/api/reports/monthly/${encodeURIComponent(month)}`)),
    listWeeklyReports: async () => normalizeWeeklyReports(await must<unknown>("GET", "/api/reports/weekly")),
    getWeeklyReport: async (week: string) => normalizeWeeklyReport(await must<unknown>("GET", `/api/reports/weekly/${encodeURIComponent(week)}`)),
    getAiResults: async () => normalizeAiResults(await must<unknown>("GET", "/api/ai-panel/results")),
    getAiAnswers: async (key: string) => normalizeAiAnswers(await must<unknown>("GET", `/api/ai-panel/results/${encodeURIComponent(key)}`)),
    getAiBots: async () => normalizeAiBots(await must<unknown>("GET", "/api/ai-bots?days=30")),
    getTrafficAi: async () => normalizeTrafficAi(await must<unknown>("GET", "/api/site/traffic-sources?days=28")),
    getSitePlan: async () => normalizeSitePlan(await must<unknown>("GET", "/api/site/plan")),
    getAnalysis: async () => normalizeAnalysis(await must<unknown>("GET", "/api/analysis")),
    runSitePlan: async () => normalizeSitePlan(await must<unknown>("POST", "/api/site/plan")),
    autoSitePlan: async () => normalizeSitePlan(await must<unknown>("POST", "/api/site/plan/auto")),
    // «О компании» (решение 935): за выключателем по клиентам, вне его сервер отвечает 404 feature_off
    getCompanyProfile: async () => normalizeCompanyProfile(await must<unknown>("GET", "/api/company-profile")),
    startCompanyProfile: async () => ({ status: str(asObj(await must<unknown>("POST", "/api/company-profile/start")).status) }),
    patchCompanyDraft: async (version: number, ops: CompanyDraftOp[]) => {
      const r = asObj(await must<unknown>("PATCH", "/api/company-profile/draft", { version, ops }));
      return { version: posInt(r.version, version), saved_at: str(r.saved_at) };
    },
    confirmCompanyProfile: async (body: CompanyConfirmBody) => normalizeCompanyConfirm(await must<unknown>("POST", "/api/company-profile/confirm", body)),
    refreshCompanyProfile: async () => ({ status: str(asObj(await must<unknown>("POST", "/api/company-profile/refresh")).status) }),
    getCompanyChanges: async () => normalizeCompanyChanges(await must<unknown>("GET", "/api/company-profile/changes")),
    decideCompanyChanges: async (version: number, ids: string[], accept: boolean) => {
      const r = asObj(await must<unknown>("POST", "/api/company-profile/changes/decide", { version, ids, accept }));
      return { version: posInt(r.version, version) };
    },
    getCompanySource: async (item: string) => normalizeCompanySource(await must<unknown>("GET", `/api/company-profile/sources?item=${encodeURIComponent(item)}`)),
    getStrategy: async () => normalizeStrategy(await must<unknown>("GET", "/api/strategy")),
    getPackage: async () => normalizePackageView(await must<unknown>("GET", "/api/package")),
    getPackageHistory: async (limit = 50, offset = 0) =>
      normalizePackageHistory(await must<unknown>("GET", `/api/package/history?limit=${limit}&offset=${offset}`)),
    listTariffs: async () => normalizePlans(asObj(await must<unknown>("GET", "/api/admin/tariffs")).plans),
    createTariff: async (body: { title: string; articles_per_month: number; term_months: number; price_minor?: number | null }) =>
      normalizePlans(asObj(await must<unknown>("POST", "/api/admin/tariffs", body)).plans),
    updateTariff: async (id, body) =>
      normalizePlans(asObj(await must<unknown>("PATCH", `/api/admin/tariffs/${encodeURIComponent(id)}`, body)).plans),
    getServicePackage: async (clientId: string) =>
      must<import("./types").ServicePackageView>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/service-package`),
    setServicePackage: async (clientId: string, body: import("./types").ServicePackageBody) =>
      must<import("./types").ServicePackageView>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/service-package`, body),
    getServiceActivation: async (clientId: string) =>
      must<import("./types").ServiceActivation>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/service-activation`),
    setServiceActivation: async (clientId: string, body: import("./types").ServiceActivationBody) =>
      must<import("./types").ServiceActivation>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/service-activation`, body),
    getClientPackage: async (clientId: string) =>
      normalizePackageView(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/package`)),
    assignClientPackage: async (clientId: string, body: AssignPackageBody) =>
      normalizePackageView(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/package`, body)),
    activateClientPackage: async (clientId: string) =>
      normalizePackageView(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/package/activate`)),
    endClientPackage: async (clientId: string) =>
      normalizePackageView(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/package/end`)),
    extendClientPackage: async (clientId: string, body: { months?: number; days?: number; until?: string; reason?: string }) =>
      normalizePackageView(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/package/extend`, body)),
    getClientPackageChanges: async (clientId: string) =>
      packageEvents(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/package/history`)),
    setClientService: async (clientId: string, action: "suspend" | "resume", reason: string) =>
      normalizePackageView(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/service/${action}`, { reason })),
    setClientInternal: async (clientId: string, internal: boolean) =>
      normalizePackageView(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/internal`, { internal })),
    buildStrategy: async () => normalizeStrategy(await must<unknown>("POST", "/api/strategy")),
    rejectStrategyTopic: async (key: string, reason: string) =>
      normalizeStrategy(await must<unknown>("POST", "/api/strategy/topics/reject", { key, reason })),
    restoreStrategyTopic: async (key: string) => normalizeStrategy(await must<unknown>("POST", "/api/strategy/topics/restore", { key })),
    noteStrategyTopic: async (key: string, text: string) => normalizeStrategy(await must<unknown>("POST", "/api/strategy/topics/note", { key, text })),
    swapStrategyTopic: async (key: string, withKey: string) =>
      normalizeStrategy(await must<unknown>("POST", "/api/strategy/topics/swap", { key, with_key: withKey })),
    approveStrategy: async (version: number, planSha: string) =>
      normalizeStrategy(await must<unknown>("POST", "/api/strategy/approve", { version, plan_sha: planSha })),
    setStrategyApprovalMode: async (auto: boolean) => normalizeStrategy(await must<unknown>("PUT", "/api/strategy/approval-mode", { auto })),
    sitePluginUrl: () => `${origin}/api/public/echo-ai-connect.zip`,
    getGoogleSiteAdd: async () => normalizeGoogleSiteAdd(await must<unknown>("GET", "/api/site/google/add")),
    checkGoogleSiteAdd: async () => normalizeGoogleSiteAdd(await must<unknown>("POST", "/api/site/google/add")),
    confirmGoogleAccount: async (version: string) => normalizeGoogleSiteAdd(await must<unknown>("POST", "/api/site/google/add/account", { version })),
    getSiteSetup: async () => normalizeSiteSetup(await must<unknown>("GET", "/api/site/setup")),
    startSiteSetup: async (version: string, actions: string[]) =>
      normalizeSiteSetup(await must<unknown>("POST", "/api/site/setup", { version, actions })),
    checkSiteSetup: async (closed?: number) => normalizeSiteSetup(await must<unknown>("POST", "/api/site/setup/check", closed === undefined ? undefined : { closed })),
    stopSiteSetup: async () => normalizeSiteSetup(await must<unknown>("DELETE", "/api/site/setup")),
    undoSiteSetup: async (id: string) => normalizeSiteSetup(await must<unknown>("POST", `/api/site/setup/ops/${encodeURIComponent(id)}/undo`)),
    getSiteEdit: async () => normalizeSiteEdit(await must<unknown>("GET", "/api/site/edit")),
    setSiteEditEnabled: async (enabled: boolean, site?: string | null) =>
      normalizeSiteEdit(await must<unknown>("PUT", "/api/site/edit/permission", { enabled, confirm: enabled, site: site ?? null })),
    proposeSiteEdit: async (input: SiteEditProposal) =>
      normalizeSiteEditItem(await must<unknown>("POST", "/api/site/edit/proposals", { publication_id: input.publication_id, field: input.field, value: input.value })),
    setOldPosts: async (enabled, seen) => normalizeSiteEdit(await must<unknown>("PUT", "/api/site/edit/old-posts", { enabled, ...seen })),
    clientOldPosts: (clientId) => {
      const base = `/api/admin/clients/${encodeURIComponent(clientId)}/site-edit`;
      return {
        getOldPosts: async () => normalizeSiteEdit(await must<unknown>("GET", base)),
        proposeOldPost: async (input) => normalizeSiteEdit(await must<unknown>("POST", `${base}/proposals`, input)),
        actOldPost: async (item, kind, confirm) =>
          normalizeSiteEdit(await must<unknown>("POST", `${base}/${encodeURIComponent(item.id)}/${kind}`, kind === "approve" ? { before_sha: item.before_sha, ...(confirm ? { confirm } : {}) } : undefined)),
        readOldPost: async (url) => normalizeOldText(await must<unknown>("POST", `${base}/text`, { url })),
        oldPostText: async (id) => normalizeOldTextPair(await must<unknown>("GET", `${base}/${encodeURIComponent(id)}/text`)),
      };
    },
    approveSiteEdit: async (id: string, beforeSha: string) =>
      normalizeSiteEditItem(await must<unknown>("POST", `/api/site/edit/${encodeURIComponent(id)}/approve`, { before_sha: beforeSha })),
    rejectSiteEdit: async (id: string) => normalizeSiteEditItem(await must<unknown>("POST", `/api/site/edit/${encodeURIComponent(id)}/reject`)),
    rollbackSiteEdit: async (id: string) => normalizeSiteEditItem(await must<unknown>("POST", `/api/site/edit/${encodeURIComponent(id)}/rollback`)),
    checkSiteEdit: async (id: string) => normalizeSiteEditItem(await must<unknown>("POST", `/api/site/edit/${encodeURIComponent(id)}/check`)),
    getSiteEditText: async (id: string) => normalizeOldTextPair(await must<unknown>("GET", `/api/site/edit/${encodeURIComponent(id)}/text`)),
    getPublishConnection: () => must<PublishConnection>("GET", "/api/publish-connection"),
    checkPublishConnection: () => must<PublishConnectionCheck>("POST", "/api/publish-connection/check"),
    setPublishHandoff: (mode: PublishHandoff | null) => must<PublishConnection>("PUT", "/api/publish-connection/handoff", { mode }),
    getRepoAccess: async () => normalizeRepoAccess(await must<unknown>("GET", "/api/repo-access")),
    saveRepoAccess: async (input: RepoAccessInput) =>
      normalizeRepoAccess(await must<unknown>("PUT", "/api/repo-access", { repo: input.repo, token: input.token, consent: input.consent === true, consent_version: input.consent_version })),
    checkRepoAccess: async (): Promise<RepoAccessCheck> => {
      const raw = await must<unknown>("POST", "/api/repo-access/check");
      return { ...normalizeRepoAccess(raw), problem: strOrNull(asObj(raw).problem) };
    },
    detectRepoFormat: async () => normalizeRepoAccess(await must<unknown>("POST", "/api/repo-access/format/detect")),
    confirmRepoFormat: async (hash: string) => normalizeRepoAccess(await must<unknown>("POST", "/api/repo-access/format/confirm", { proposal: hash })),
    disconnectRepoAccess: async (expected) => {
      const r = asObj(await must<unknown>("DELETE", ifShown("/api/repo-access", expected)));
      return { remote_revoked: r.remote_revoked === true, ...(r.method === "app" || r.method === "token" ? { method: r.method } : {}), ...("app_page" in r ? { app_page: normalizeAppPage(r.app_page) } : {}) };
    },
    startGithubApp: async (mode: "install" | "authorize", consentVersion: string) => {
      const r = await must<{ url?: unknown }>("POST", "/api/repo-access/github-app/start", { consent: true, consent_version: consentVersion, mode });
      if (typeof r.url !== "string" || !isGithubUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return { url: r.url };
    },
    getGithubAppChoices: async () => normalizeGithubChoices(await must<unknown>("GET", "/api/repo-access/github-app/choices")),
    chooseGithubAppRepo: async (installationId: number, repositoryId: number) =>
      normalizeRepoAccess(await must<unknown>("POST", "/api/repo-access/github-app/choose", { installation_id: installationId, repository_id: repositoryId })),
    reconfirmRepoConsent: async (consentVersion: string) =>
      normalizeRepoAccess(await must<unknown>("POST", "/api/repo-access/consent", { consent: true, consent_version: consentVersion })),
    setRepoAutoMerge: async (enabled: boolean, consentVersion?: string) =>
      normalizeRepoAccess(await must<unknown>("PUT", "/api/repo-access/auto-merge", enabled ? { enabled: true, consent_version: consentVersion ?? "" } : { enabled: false })),
    getTelegramAccess: async () => normalizeTelegram(await must<unknown>("GET", "/api/connections/telegram")),
    issueTelegramCode: async () => {
      const r = await must<unknown>("POST", "/api/connections/telegram/code");
      const code = asObj(r).code;
      if (typeof code !== "string") throw new ApiRequestError("unexpected", 502);
      return { ...normalizeTelegram(r), code };
    },
    confirmTelegram: async (input: TelegramConfirm) => normalizeTelegram(await must<unknown>("POST", "/api/connections/telegram/confirm", input)),
    checkTelegramAccess: async () => normalizeTelegram(await must<unknown>("POST", "/api/connections/telegram/check")),
    setTelegramAutopost: async (enabled: boolean, expected: string | null) =>
      normalizeTelegram(await must<unknown>("PUT", "/api/connections/telegram/autopost", expected === null ? { enabled } : { enabled, expected })),
    disconnectTelegram: async (expected) => {
      const r = asObj(await must<unknown>("DELETE", ifShown("/api/connections/telegram", expected)));
      return { disconnected: r.disconnected === true };
    },
    getVkAccess: async () => normalizeVk(await must<unknown>("GET", "/api/connections/vk")),
    saveDzenTag: async (tag, site) => normalizeDzen(await must<unknown>("PUT", "/api/connections/dzen/tag", { tag, site })),
    checkDzenTag: async () => normalizeDzen(await must<unknown>("POST", "/api/connections/dzen/tag/check")),
    saveDzenSteps: async (steps: DzenSteps) => normalizeDzen(await must<unknown>("PUT", "/api/connections/dzen/steps", steps)),
    getDzenAccess: async () => normalizeDzen(await must<unknown>("GET", "/api/connections/dzen")),
    saveDzenAccess: async (url: string) => normalizeDzen(await must<unknown>("PUT", "/api/connections/dzen", { url })),
    removeDzenAccess: async () => normalizeDzen(await must<unknown>("DELETE", "/api/connections/dzen")),
    getDzenFeed: async () => normalizeDzenFeed(await must<unknown>("GET", "/api/connections/dzen/feed")),
    getDzenAvatar: async () => normalizeDzenAvatar(await must<unknown>("GET", "/api/connections/dzen/avatar")),
    getThreadsAccess: async () => normalizeThreads(await must<unknown>("GET", "/api/connections/threads")),
    startThreads: async (consent_version: string) => threadsUrl(await must<unknown>("POST", "/api/connections/threads/start", { consent: true, consent_version })),
    checkThreadsAccess: async () => normalizeThreads(await must<unknown>("POST", "/api/connections/threads/check")),
    setThreadsAutopost: async (enabled: boolean) => normalizeThreads(await must<unknown>("PUT", "/api/connections/threads/autopost", { enabled })),
    disconnectThreads: async (expected) => ({ disconnected: asObj(await must<unknown>("DELETE", ifShown("/api/connections/threads", expected))).disconnected === true }),
    connectVk: async (input: VkConnect) => normalizeVk(await must<unknown>("PUT", "/api/connections/vk", input)),
    findVkPage: async (address: string) => {
      const r = asObj(await must<unknown>("POST", "/api/connections/vk/page", { address }));
      const url = typeof r.url === "string" && /^https:\/\/vk\.ru\/club[0-9]+\?act=tokens$/.test(r.url) ? r.url : null;
      return { url, problem: url ? null : r.problem === "not_group" || r.problem === "bad_address" ? r.problem : "unknown" };
    },
    checkVkAccess: async () => normalizeVk(await must<unknown>("POST", "/api/connections/vk/check")),
    setVkAutopost: async (enabled: boolean) => normalizeVk(await must<unknown>("PUT", "/api/connections/vk/autopost", { enabled })),
    disconnectVk: async (expected) => ({ disconnected: asObj(await must<unknown>("DELETE", ifShown("/api/connections/vk", expected))).disconnected === true }),
    getWordPressAccess: async () => normalizeWordPress(await must<unknown>("GET", "/api/connections/wordpress")),
    saveWordPressAccess: async (input: WordPressInput) =>
      normalizeWordPress(await must<unknown>("PUT", "/api/connections/wordpress", { username: input.username, app_password: input.app_password, path: input.path ?? "" })),
    authorizeWordPress: async (input?: { path?: string }) => {
      const r = asObj(await must<unknown>("POST", "/api/connections/wordpress/authorize", { path: input?.path ?? "" }));
      // переводим браузер только на https-адрес: любой другой ответ сервера считаем сбоем
      if (typeof r.authorize_url !== "string" || !r.authorize_url.startsWith("https://")) throw new ApiRequestError("unexpected", 502);
      return { authorize_url: r.authorize_url };
    },
    checkWordPressAccess: async () => normalizeWordPress(await must<unknown>("POST", "/api/connections/wordpress/check")),
    setWordPressSection: async (sectionId, expected) =>
      normalizeWordPress(await must<unknown>("PUT", ifShown("/api/connections/wordpress/section", expected), { section_id: sectionId })),
    disconnectWordPress: async (expected) => {
      const r = asObj(await must<unknown>("DELETE", ifShown("/api/connections/wordpress", expected)));
      return { remote_revoked: r.remote_revoked === true };
    },
    revokeYandex: async (expected) => {
      await call("DELETE", ifShown("/api/connections/yandex", expected));
    },
    getBrief: () => must<Brief>("GET", "/api/brief"),
    saveBrief: (patch: BriefData) => must<Brief>("PUT", "/api/brief", { data: patch }),
    getBriefPublic: async () => normalizeBriefPublic(await must<unknown>("GET", "/api/brief/public")),
    approveBriefPublic: async (sha: string) => normalizeBriefPublic(await must<unknown>("POST", "/api/brief/public/approve", { sha })),
    listArticles: () => must<ArticleSummary[]>("GET", "/api/articles"),
    getAutoAccept: () => must<AutoAccept>("GET", "/api/articles/auto-accept"),
    setAutoAccept: (enabled) => must<AutoAccept>("PUT", "/api/articles/auto-accept", { enabled }),
    getArticle: (id: string) => must<ArticleDetail>("GET", `/api/articles/${encodeURIComponent(id)}`),
    getArticleMedia: async (id: string, name: string) => {
      const res = await raw("GET", `/api/articles/${encodeURIComponent(id)}/media/${encodeURIComponent(name)}`);
      return res.blob();
    },
    decideArticle: (id: string, d: ArticleDecision) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/decision`, d),
    declineAnnouncement: (id: string, channel: string) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/decline`),
    setAnnouncementCall: (id: string, channel: string, body: { text: string; every: boolean; by_rule?: boolean }) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/call`, body),
    getSignatures: async () => (await must<{ channels: ChannelSignatures[] }>("GET", "/api/signatures")).channels,
    saveSignature: async (channel: string, body: { id: string | null; name: string; text: string; every: number }) => (await must<{ channels: ChannelSignatures[] }>("PUT", `/api/signatures/${encodeURIComponent(channel)}`, body)).channels,
    stopSignature: async (channel: string) => (await must<{ channels: ChannelSignatures[] }>("DELETE", `/api/signatures/${encodeURIComponent(channel)}/rule`)).channels,
    deleteSignature: async (channel: string, id: string) => (await must<{ channels: ChannelSignatures[] }>("DELETE", `/api/signatures/${encodeURIComponent(channel)}/${encodeURIComponent(id)}`)).channels,
    checkAsk: (id: string, channel: string, ask: string) => must<{ words: string[]; refused: boolean }>("POST", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/ask-check`, { ask }),
    keepDraft: (id: string, channel: string, sha: string) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/keep`, { sha }),
    rewriteDraft: (id: string, channel: string, ask: string) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/rewrite`, { ask }),
    setDraftVersion: (id: string, channel: string, version: string) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/version`, { id: version }),
    approveDraft: (id: string, channel: string, body: { sha: string; on: boolean }) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/approve`, body),
    drawPicture: (id: string, channel: string, seen: { style: string; scene: string }) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/picture`, seen),
    savePicturePrompt: (id: string, channel: string, body: { style: string; scene: string; template: string | null; default: boolean | null }) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/picture-prompt`, body),
    setPicture: (id: string, channel: string, picture: string | null) => must<ArticleDetail>("PUT", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/picture`, { id: picture }),
    getPostPicture: async (id: string, picture: string) => {
      const res = await raw("GET", `/api/articles/${encodeURIComponent(id)}/pictures/${encodeURIComponent(picture)}`);
      return res.blob();
    },
    savePictureTemplate: (id: string, body: { name: string; text: string }) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/picture-templates`, body),
    deletePictureTemplate: (id: string, template: string) => must<ArticleDetail>("DELETE", `/api/articles/${encodeURIComponent(id)}/picture-templates/${encodeURIComponent(template)}`),
    repostAnnouncement: (id: string, channel: string) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/announcements/${encodeURIComponent(channel)}/repost`),
    getManualState: (articleId: string) => must<ManualState>("GET", `/api/articles/${encodeURIComponent(articleId)}/manual`),
    takeManual: async (articleId: string, channel: string) => {
      await must<unknown>("POST", `/api/articles/${encodeURIComponent(articleId)}/manual/${encodeURIComponent(channel)}/take`);
    },
    releaseManual: async (articleId: string, channel: string) => {
      await must<unknown>("POST", `/api/articles/${encodeURIComponent(articleId)}/manual/${encodeURIComponent(channel)}/release`);
    },
    getManualText: (articleId: string, channel: string) =>
      must<ManualText>("POST", `/api/articles/${encodeURIComponent(articleId)}/manual/${encodeURIComponent(channel)}/text`),
    markManualPublished: async (articleId: string, channel: string, url: string) => {
      await must<unknown>("POST", `/api/articles/${encodeURIComponent(articleId)}/manual/${encodeURIComponent(channel)}/published`, { url });
    },
    listPublished: () => must<PublishedList>("GET", "/api/published"),
    listPublishedResults: () => must<PublishedResults>("GET", "/api/published/results"),
    getArticleWorks: () => must("GET", "/api/published/works"),
    getPostResults: () => must<PostResults>("GET", "/api/site/post-results"),
    getArticleCard: (id: string) => must<ArticleCard>("GET", `/api/articles/${encodeURIComponent(id)}/card`),
    getArticleReading: (id: string) => must<ArticleReading>("GET", `/api/articles/${encodeURIComponent(id)}/reading`),
    listAuditReports: () => must<AuditReportSummary[]>("GET", "/api/audit/reports"),
    getAuditReport: (id: string) => must<AuditReportDetail>("GET", `/api/audit/reports/${encodeURIComponent(id)}`),
    checkAuditClaim: (key: string) => must<AuditClaimCheck>("POST", "/api/audit/claim/check", { key }),
    claimAuditReport: (key: string) => must<AuditClaim>("POST", "/api/audit/claim", { key }),
    getAuditPdf: async (id, scope) => {
      const path = `/api/audit/reports/${encodeURIComponent(id)}/pdf` + (scope ? `?scope=${scope}` : "");
      const res = await raw("GET", path, undefined, undefined, "application/pdf, application/json");
      if (res.headers.get("content-type")?.split(";")[0].trim() !== "application/pdf") throw new ApiRequestError("bad_response", 502);
      return res.blob();
    },
    listAiKeys: async () => normalizeAiKeyList(await must<unknown>("GET", "/api/admin/ai-keys")),
    createAiKey: async (input: AiKeyInput) => normalizeAiKey(await must<unknown>("POST", "/api/admin/ai-keys", input)),
    updateAiKey: async (id: string, patch: AiKeyPatch) => normalizeAiKey(await must<unknown>("PATCH", `/api/admin/ai-keys/${encodeURIComponent(id)}`, patch)),
    deleteAiKey: async (id: string) => {
      await call("DELETE", `/api/admin/ai-keys/${encodeURIComponent(id)}`);
    },
    checkAiKey: async (id: string) => normalizeAiKeyCheck(await must<unknown>("POST", `/api/admin/ai-keys/${encodeURIComponent(id)}/check`)),
    getAiProbe: async () => normalizeAiProbe(await must<unknown>("GET", "/api/admin/ai-probe")),
    launchAiProbe: async (input: AiProbeLaunch) => normalizeAiProbe(await must<unknown>("POST", "/api/admin/ai-probe/launch", input)),
    stopAiProbe: async () => normalizeAiProbe(await must<unknown>("PUT", "/api/admin/ai-probe/live", { enabled: false as const })),
    getAiPanel: async (id: string) => normalizeAiPanel(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel`)),
    startAiPanel: async (id: string) => normalizeAiPanel(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft`)),
    dropAiPanel: async (id: string) => normalizeAiPanel(await must<unknown>("DELETE", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft`)),
    approveAiPanel: async (id: string) => normalizeAiPanel(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft/approve`)),
    addAiPanelQuestion: async (id, text, kind) =>
      normalizeAiPanel(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft/questions`, { text, kind })),
    setAiPanelQuestion: async (id: string, key: string, text: string) =>
      normalizeAiPanel(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft/questions/${encodeURIComponent(key)}`, { text })),
    removeAiPanelQuestion: async (id: string, key: string) =>
      normalizeAiPanel(await must<unknown>("DELETE", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft/questions/${encodeURIComponent(key)}`)),
    setAiPanelBrands: async (id: string, brands: string[], keep) =>
      normalizeAiPanel(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(id)}/ai-panel/draft/aliases`, { brands, domains: keep.domains, competitors: keep.competitors })),
    getThreadsApp: async () => normalizeThreadsApp(await must<unknown>("GET", "/api/admin/threads-app")),
    setThreadsApp: async (app_id: string, secret: string) => normalizeThreadsApp(await must<unknown>("PUT", "/api/admin/threads-app", { app_id, secret })),
    removeThreadsApp: async () => normalizeThreadsApp(await must<unknown>("DELETE", "/api/admin/threads-app")),
    getEngineState: () => must<EngineState>("GET", "/api/admin/engine"),
    getPublisherGuard: async () => normalizePublisherGuard(await must<unknown>("GET", "/api/admin/publisher/guard")),
    holdPublisherGuard: async (input) => normalizePublisherGuard(await must<unknown>("POST", "/api/admin/publisher/guard/hold", input)),
    releasePublisherGuard: async (input) => normalizePublisherGuard(await must<unknown>("POST", "/api/admin/publisher/guard/release", input)),
    getDraftRewrite: () => must<DraftRewriteState>("GET", "/api/admin/draft-rewrite"),
    setDraftRewrite: (enabled: boolean) => must<DraftRewriteState>("PUT", "/api/admin/draft-rewrite", { enabled }),
    setDraftPictures: (enabled: boolean) => must<DraftRewriteState>("PUT", "/api/admin/draft-rewrite/pictures", { enabled }),
    getVkKey: async () => normalizeVkKey(await must<unknown>("GET", "/api/admin/vk-key")),
    setVkKey: async (key: string) => normalizeVkKey(await must<unknown>("PUT", "/api/admin/vk-key", { key })),
    removeVkKey: async () => normalizeVkKey(await must<unknown>("DELETE", "/api/admin/vk-key")),
    getNotifyBot: async () => normalizeNotifyBot(await must<unknown>("GET", "/api/admin/telegram-bot")),
    setNotifyBotToken: async (token: string) => normalizeNotifyBot(await must<unknown>("PUT", "/api/admin/telegram-bot", { token })),
    removeNotifyBot: async () => {
      await call("DELETE", "/api/admin/telegram-bot");
    },
    getTeamAlertChat: async () => normalizeTeamAlertChat(await must<unknown>("GET", "/api/admin/telegram-bot/team-chat")),
    issueTeamAlertCode: async () => normalizeTeamAlertCode(await must<unknown>("POST", "/api/admin/telegram-bot/team-chat/code")),
    testTeamAlertChat: async () => {
      const r = asObj(await must<unknown>("POST", "/api/admin/telegram-bot/team-chat/test"));
      return { sent: r.sent === true, topic_lost: r.topic_lost === true };
    },
    setTeamAlertTopic: async (link: string) => normalizeTeamAlertChat(await must<unknown>("PUT", "/api/admin/telegram-bot/team-chat/topic", { link })),
    unlinkTeamAlertChat: async () => {
      await call("DELETE", "/api/admin/telegram-bot/team-chat");
    },
    getBankIncome: async () => normalizeBankIncome(await must<unknown>("GET", "/api/admin/bank-income")),
    setBankToken: async (token: string) => normalizeBankIncome(await must<unknown>("PUT", "/api/admin/bank-income/token", { token })),
    setBankShowPayer: async (on: boolean) => normalizeBankIncome(await must<unknown>("PATCH", "/api/admin/bank-income", { show_payer: on })),
    setBankAccounts: async ({ keys, show, notify }: BankPick) => normalizeBankIncome(await must<unknown>("PUT", "/api/admin/bank-income/accounts", { keys, show, notify })),
    issueBankCode: async () => normalizeBankCode(await must<unknown>("POST", "/api/admin/bank-income/code")),
    setBankTopic: async (link: string) => normalizeBankIncome(await must<unknown>("PUT", "/api/admin/bank-income/topic", { link })),
    testBankChat: async () => ({ sent: asObj(await must<unknown>("POST", "/api/admin/bank-income/test")).sent === true }),
    removeBankIncome: async () => {
      await call("DELETE", "/api/admin/bank-income");
    },
    getMailNotify: async () => normalizeMailNotify(await must<unknown>("GET", "/api/notify/mail")),
    setMailNotify: async (input) => normalizeMailNotify(await must<unknown>("PUT", "/api/notify/mail", input)),
    notifyOverview: async () => normalizeNotifyOverview(await must<unknown>("GET", "/api/notify/telegram")),
    notifyNewCode: async (purpose: NotifyPurpose) => normalizeNotifyCode(await must<unknown>("POST", "/api/notify/telegram/codes", { purpose })),
    notifyPatchChat: async (id: string, patch: NotifyChatPatch) =>
      normalizeNotifyChat(await must<unknown>("PATCH", `/api/notify/telegram/chats/${encodeURIComponent(id)}`, patch)),
    notifyUnlinkChat: async (id: string) => {
      await call("DELETE", `/api/notify/telegram/chats/${encodeURIComponent(id)}`);
    },
    webmasterStatus: async () => normalizeWebmaster(await must<unknown>("GET", "/api/site/webmaster")),
    webmasterAdd: async () => normalizeWebmaster(await must<unknown>("POST", "/api/site/webmaster/add")),
    webmasterCheck: async () => normalizeWebmaster(await must<unknown>("POST", "/api/site/webmaster/check")),
    webmasterVerify: async (method: WebmasterMethod) => normalizeWebmaster(await must<unknown>("POST", "/api/site/webmaster/verify", { method })),
    getBlog: async () => normalizeBlog(await must<unknown>("GET", "/api/blog")),
    saveBlog: async (input: BlogInput) => normalizeBlog(await must<unknown>("PUT", "/api/blog", input)),
    checkBlog: async (pressed) => normalizeBlog(await must<unknown>("POST", pressed ? "/api/blog/check?pressed=true" : "/api/blog/check")),
    disableBlog: async (seen) => {
      const q = new URLSearchParams({ ...(seen.version ? { version: seen.version } : {}), verified: String(seen.ownership.verified) });
      return normalizeBlog(await must<unknown>("DELETE", `/api/blog?${q}`));
    },
    listAudit: async (q: AuditQuery = {}) => {
      const p = new URLSearchParams();
      if (q.before) p.set("before", q.before);
      if (q.action) p.set("action", q.action);
      const qs = p.toString();
      return normalizeAuditPage(await must<unknown>("GET", `/api/admin/audit${qs ? `?${qs}` : ""}`));
    },
    listSiteAudits: async () => normalizeSiteAudits(await must<unknown>("GET", "/api/admin/site-audits")),
    startSiteAudit: async (url: string, again = false) => {
      const r = asObj(await must<unknown>("POST", "/api/admin/site-audits", { url, again }));
      return { id: reqId(r.id), domain: str(r.domain), saved_at: strOrNull(r.saved_at) };
    },
    getSiteAuditPdf: async (id: string, fixes = false) => {
      const res = await raw("POST", `/api/admin/site-audits/${encodeURIComponent(id)}/pdf${fixes ? "?fixes=true" : ""}`, undefined, {}, "application/pdf, application/json");
      if (res.headers.get("content-type")?.split(";")[0].trim() !== "application/pdf") throw new ApiRequestError("not_ready", 409);
      return res.blob();
    },
    getSiteBot: async () => normalizeSiteBot(await must<unknown>("GET", "/api/admin/site-audits/bot")),
    issueSiteBotCode: async () => normalizeSiteBotCode(await must<unknown>("POST", "/api/admin/site-audits/bot/code")),
    unlinkSiteBot: async () => normalizeSiteBot(await must<unknown>("DELETE", "/api/admin/site-audits/bot")),
    listAuditLeads: async (q = {}) => {
      const p = new URLSearchParams();
      if (q.status) p.set("status", q.status);
      if (q.before) p.set("before", q.before);
      const qs = p.toString();
      return normalizeAuditLeadPage(await must<unknown>("GET", `/api/admin/audit-leads${qs ? `?${qs}` : ""}`));
    },
    revealAuditLead: async (id: string, expectedLeadAt: string) =>
      normalizeLeadContact(await must<unknown>("POST", `/api/admin/audit-leads/${encodeURIComponent(id)}/contact`, { expected_lead_at: expectedLeadAt })),
    listOrganizations: () => must("GET", "/api/admin/finance/organizations"),
    renameOrganization: (id, body) => must("PUT", "/api/admin/finance/organizations/" + encodeURIComponent(id), body),
    createOrganization: (label) => must("POST", "/api/admin/finance/organizations", { label }),
    setOrganization: (id, body) => must("PUT", "/api/admin/finance/organizations/projects/" + encodeURIComponent(id), body),
    getProfitability: (month, byArticles) => must("GET", "/api/admin/finance/profitability?month=" + encodeURIComponent(month) + "&by_articles=" + byArticles),
    getFinanceViewProfit: (month) => must("GET", "/api/admin/finance/view/profit?month=" + encodeURIComponent(month)),
    getFinanceViewAccount: (month) => must("GET", "/api/admin/finance/view/account?month=" + encodeURIComponent(month)),
    getReceipts: () => must("GET", "/api/admin/finance/receipts"),
    assignReceipt: (id, body) => must("POST", "/api/admin/finance/receipts/" + encodeURIComponent(id) + "/assign", body),
    getReceiptsWaiting: () => must("GET", "/api/admin/finance/receipts/waiting"),
    getLinkedReceipts: (limit) => must("GET", "/api/admin/finance/receipts/linked?limit=" + limit),
    undoReceipt: (id, paymentId) => must("POST", "/api/admin/finance/receipts/" + encodeURIComponent(id) + "/undo", { payment_id: paymentId }),
    recordSiteCost: (body) => must("POST", "/api/admin/finance/costs", body),
    voidSiteCost: (id) => must("POST", "/api/admin/finance/costs/" + encodeURIComponent(id) + "/void", {}),
    listLeadAttribution: () => must("GET", "/api/admin/finance/lead-credit"),
    assignLeadCredit: (body) => must("POST", "/api/admin/finance/lead-credit", body),
    getSales: (filters) => {
      const q = new URLSearchParams();
      for (const [key, value] of Object.entries(filters ?? {})) if (value) q.set(key, value);
      return must("GET", "/api/admin/sales" + (q.size ? "?" + q.toString() : ""));
    },
    getSale: (id) => must("GET", "/api/admin/sales/" + encodeURIComponent(id)),
    recordSale: (id, body) => must("POST", "/api/admin/sales/" + encodeURIComponent(id), body),
    addLead: async (body) => normalizeAuditLead(await must<unknown>("POST", "/api/admin/sales", body)),
    recheckLead: async (id, expectedLeadAt) =>
      normalizeAuditLead(await must<unknown>("POST", "/api/admin/sales/" + encodeURIComponent(id) + "/recheck", { expected_lead_at: expectedLeadAt })),
    saveSaleNote: (id, expectedLeadAt, text, noteId) => {
      const notes = "/api/admin/sales/" + encodeURIComponent(id) + "/notes";
      if (text !== null) return must(noteId ? "PUT" : "POST", noteId ? notes + "/" + encodeURIComponent(noteId) : notes, { expected_lead_at: expectedLeadAt, text });
      if (!noteId) return Promise.reject(new ApiRequestError("note_not_found", 404)); // удалять нечего: такого адреса у сервера нет
      return must("POST", notes + "/" + encodeURIComponent(noteId) + "/delete", { expected_lead_at: expectedLeadAt });
    },
    listAuditProposals: (id) => must("GET", "/api/admin/audit-leads/" + encodeURIComponent(id) + "/proposals"),
    createAuditProposal: (id, body, expectedLeadAt) => must("POST", "/api/admin/audit-leads/" + encodeURIComponent(id) + "/proposals",
      { ...body, expected_lead_at: expectedLeadAt }),
    approveAuditProposal: (id, proposalId) => must("POST", "/api/admin/audit-leads/" + encodeURIComponent(id) + "/proposals/" + encodeURIComponent(proposalId) + "/approve"),
    getAuditLeadPdf: async (id: string, expectedLeadAt: string) => {
      const res = await raw("POST", `/api/admin/audit-leads/${encodeURIComponent(id)}/pdf`, undefined, { expected_lead_at: expectedLeadAt }, "application/pdf, application/json");
      if (res.headers.get("content-type")?.split(";")[0].trim() !== "application/pdf") throw new ApiRequestError("not_ready", 409);
      return res.blob();
    },
    setAuditLeadStatus: async (id: string, status: "in_work" | "done", expectedLeadAt: string) =>
      normalizeAuditLead(await must<unknown>("POST", `/api/admin/audit-leads/${encodeURIComponent(id)}/status`, { status, expected_lead_at: expectedLeadAt })),
    eraseAuditLead: async (id: string, input: LeadEraseInput, expectedLeadAt: string) =>
      normalizeLeadErase(await must<unknown>("POST", `/api/admin/audit-leads/${encodeURIComponent(id)}/erase`, { ...input, expected_lead_at: expectedLeadAt })),
    eraseAuditLeadsByContact: async (kind: LeadContactKind, value: string, receivedOn?: string) =>
      normalizeLeadErase(await must<unknown>("POST", "/api/admin/audit-leads/erase-by-contact", { kind, value, ...(receivedOn ? { received_on: receivedOn } : {}) })),
    stopAuditLeadMail: async (email: string) => {
      const r = asObj(await must<unknown>("POST", "/api/admin/audit-leads/stop-mail", { email }));
      return { stopped: countOr0(r.stopped), unreadable: countOr0(r.unreadable) };
    },
    getAuditConsent: async () => normalizeAuditConsent(await must<unknown>("GET", "/api/admin/audit-consent")),
    setAuditConsent: async (version: string, confirmed: string[]) => normalizeAuditConsent(await must<unknown>("PUT", "/api/admin/audit-consent", { version, confirmed })),
    disableAuditConsent: async () => normalizeAuditConsent(await must<unknown>("POST", "/api/admin/audit-consent/off")),
    setClientTest: async (clientId: string, test: boolean, tag: TestTag | null = null) => {
      await must("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/test`, { test, tag });
    },
    setClientArchived: async (clientId: string, archived: boolean) => {
      await must("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/archive`, { archived });
    },
    setClientHidden: async (clientId: string, hidden: boolean) => {
      await must("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/hidden`, { hidden });
    },
    pauseClientPublishing: async (clientId: string, reason: string) => {
      await call("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/publishing/pause`, { reason });
    },
    renameClientSlug: async (clientId: string, slug: string) => {
      const r = asObj(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/slug`, { slug }));
      return { slug: str(r.slug), previous: str(r.previous) };
    },
    resumeClientPublishing: async (clientId: string) => {
      await call("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/publishing/resume`);
    },
    getClientBaseline: async (clientId: string) => normalizeAdminBaseline(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline`)),
    startClientBaseline: async (clientId: string) => normalizeAdminBaseline(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline`, {})),
    captureClientBaseline: async (clientId: string) => normalizeAdminBaseline(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline/capture`, {})),
    addClientBaselineNoData: async (clientId: string, source: BaselineSource, origin: string, subject: string, reason: string) =>
      normalizeAdminBaseline(
        await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline/items`, {
          source,
          origin,
          subject,
          reason,
          status: "unavailable",
          method: "manual",
          captured_at: new Date().toISOString(),
        }),
      ),
    setClientBaselineControl: async (clientId: string, body: { control_url: string } | { control_reason: string }) =>
      normalizeAdminBaseline(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline/control`, body)),
    sealClientBaseline: async (clientId: string) => normalizeAdminBaseline(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/baseline/seal`)),
    getClientStrategyTopics: async (clientId: string) =>
      normalizeAdminStrategyTopics(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-topics`)),
    getClientWebmasterQueries: async (clientId: string) =>
      normalizeAdminWebmasterQueries(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/webmaster-queries`)),
    getClientRepoAccess: async (clientId: string) =>
      normalizeAdminRepoAccess(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/repo-access`)),
    suggestClientRepoFormat: async (clientId: string) =>
      normalizeRepoFormatSuggestion(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/repo-access/format/suggest`)),
    setClientRepoFormat: async (clientId: string, format: AdminRepoFormat, repo?: string | null, htmlChecked = false) =>
      normalizeAdminRepoAccess(
        await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/repo-access/format`, { format, ...(repo ? { repo } : {}), ...(htmlChecked ? { html_checked: true } : {}) }),
      ),
    importClientStrategyTopics: async (clientId: string, body: unknown) =>
      normalizeAdminStrategyTopics(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-topics`, body)),
    setClientStrategyMonth: async (clientId: string, value: number | null, reason?: string) =>
      normalizeAdminStrategyTopics(
        await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-month`, value === null ? { month_articles: null } : { month_articles: value, reason }),
      ),
    reviewClientStrategyTopic: async (clientId: string, key: string, decision: "new" | "refuse", reason: string) =>
      normalizeAdminStrategyTopics(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-reviews`, { key, decision, reason })),
    unreviewClientStrategyTopic: async (clientId: string, key: string) =>
      normalizeAdminStrategyTopics(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-reviews/remove`, { key })),
    setClientStrategyYmyl: async (clientId: string, key: string, ymyl: string | null) =>
      normalizeAdminStrategyTopics(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/strategy-ymyl`, { key, ymyl })),
    getClientGenerationInput: async (clientId: string) =>
      normalizeGenerationInput(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/generation-input`)),
    exportClientGenerationInput: async (clientId: string, ymyl: Record<string, string>, planSha: string) =>
      (await raw("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/generation-input`, undefined, { ymyl, plan_sha: planSha })).blob(),
    getClientTopicsInput: async (clientId: string) =>
      normalizeTopicsInput(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/topics-input`)),
    exportClientTopicsInput: async (clientId: string, briefSha: string) =>
      (await raw("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/topics-input`, undefined, { brief_sha: briefSha })).blob(),
    getClientBriefPublic: async (clientId: string) =>
      normalizeBriefPublic(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/brief-public`)),
    approveClientBriefPublic: async (clientId: string, sha: string) =>
      normalizeBriefPublic(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/brief-public/approve`, { sha })),
    exportClientBriefPublic: async (clientId: string, sha: string, recipient: BriefRecipient) =>
      normalizeBriefPublic(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/brief-public/export`, { sha, recipient })),
    getClientBriefExports: async (clientId: string) =>
      normalizeBriefExports(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/brief-exports`)),
    markBriefCopyDeleted: async (exportId: string) =>
      normalizeBriefExports(await must<unknown>("POST", `/api/admin/brief-exports/${encodeURIComponent(exportId)}/copy-deleted`)),
    getBriefExportsByRef: async (clientRef: string) =>
      normalizeBriefExports(await must<unknown>("GET", `/api/admin/brief-exports?client_ref=${encodeURIComponent(clientRef)}`)),
    listClients: async (query = {}) => {
      const p = new URLSearchParams();
      if (query.offset && query.offset > 0) p.set("offset", String(Math.floor(query.offset)));
      if (query.q?.trim()) p.set("q", query.q.trim().slice(0, 100));
      if (query.view && query.view !== "all") p.set("view", query.view);
      if (query.stage) p.set("stage", query.stage);
      if (query.problem) p.set("problem", "true");
      if (query.noEmail) p.set("no_email", "true");
      if (query.dup) p.set("dup", "true");
      if (query.reason) p.set("reason", query.reason);
      if (query.sort) p.set("sort", query.sort);
      if (query.dir) p.set("dir", query.dir);
      const qs = p.toString();
      return normalizeAdminClients(await must<unknown>("GET", `/api/admin/clients${qs ? `?${qs}` : ""}`));
    },
    getAdminCompanyProfile: async (clientId) => normalizeAdminCompanyProfile(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/company-profile`)),
    getProjectHandoff: (id) => must("GET", `/api/admin/clients/${encodeURIComponent(id)}/handoff`),
    handoffProject: (id, body) => must("POST", `/api/admin/clients/${encodeURIComponent(id)}/handoff`, body),
    getDomainMove: (id) => must("GET", `/api/admin/clients/${encodeURIComponent(id)}/domain-move`),
    prepareDomainMove: (id, body) => must("POST", `/api/admin/clients/${encodeURIComponent(id)}/domain-move`, body),
    activateDomainMove: (id, body) => must("POST", `/api/admin/clients/${encodeURIComponent(id)}/domain-move/activate`, body),
    cancelDomainMove: (id, body) => must("POST", `/api/admin/clients/${encodeURIComponent(id)}/domain-move/cancel`, body),
    getClientOverview: async (clientId) => normalizeClientCard(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(clientId)}/overview`)),
    getAiPlaces: async (id) => {
      const read = (what: string) => must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(id)}/ai-insights/${what}`);
      return normalizeAiPlaces(...await Promise.all([read("sources"), read("gaps"), read("services").catch(() => null)]));
    },
    getClientAsks: async (id) => normalizeClientAsks(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(id)}/asks`)),
    getIndexGate: async (id) => normalizeIndexGate(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(id)}/index-gate`)),
    setIndexGate: async (id, input) => normalizeIndexGate(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(id)}/index-gate`, input)),
    getGoogleCheck: async (id) => normalizeGoogleCheck(await must<unknown>("GET", `/api/admin/clients/${encodeURIComponent(id)}/google-check`)),
    markGoogleCheck: async (id, result, note = "") => {
      const r = await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(id)}/google-check`, { result, note });
      return { ...normalizeGoogleCheck(r), paused_now: asObj(r).paused_now === true };
    },
    clientAsksPdf: async (id, codes, version) => {
      const q = new URLSearchParams({ version });
      for (const code of codes) q.append("codes", code);
      return (await raw("GET", `/api/admin/clients/${encodeURIComponent(id)}/asks.pdf?${q}`, undefined, undefined, "application/pdf, application/json")).blob();
    },
    sendClientAsks: async (id, chatId, codes, version) => ({
      result: asObj(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(id)}/asks/telegram`, { chat_id: chatId, codes, version })).result === "sent" ? "sent" : "unknown",
    }),
    findClientBySite: (site) => must("GET", `/api/admin/client-add/exists?site=${encodeURIComponent(site)}`),
    getClientForm: (sale) => must("GET", `/api/admin/client-add${sale ? `?sale=${encodeURIComponent(sale)}` : ""}`),
    addClient: (input) => must("POST", "/api/admin/client-add", input),
    openClientLogin: async (clientId, email) => clientLogin(await must<unknown>("POST", `/api/admin/clients/${encodeURIComponent(clientId)}/login`, { email })),
    closeClientLogin: async (clientId, userId) => clientLogin(await must<unknown>("DELETE", `/api/admin/clients/${encodeURIComponent(clientId)}/login/${encodeURIComponent(userId)}`)),
    setClientContacts: async (clientId, patch) => {
      const r = asObj(await must<unknown>("PUT", `/api/admin/clients/${encodeURIComponent(clientId)}/contacts`, patch));
      return { contacts: normalizeContacts(r.contacts), changed: r.changed === true };
    },
    listPaymentClients: async (offset = 0) => normalizeFinClients(await must<unknown>("GET", `/api/admin/finance/clients${offset > 0 ? `?offset=${Math.floor(offset)}` : ""}`)),
    getPaymentClient: async (clientId: string) => normalizeFinClientCard(await must<unknown>("GET", `/api/admin/finance/clients/${encodeURIComponent(clientId)}`)),
    setClientStatus: async (clientId: string, status: ClientStatus) => {
      await call("POST", `/api/admin/finance/clients/${encodeURIComponent(clientId)}/status`, { status });
    },
    addClientPayment: async (clientId: string, input: PaymentInput) =>
      normalizeClientPayment(await must<unknown>("POST", `/api/admin/finance/clients/${encodeURIComponent(clientId)}/payments`, input)),
    voidClientPayment: async (paymentId: string, reason: string) =>
      normalizeClientPayment(await must<unknown>("POST", `/api/admin/finance/payments/${encodeURIComponent(paymentId)}/void`, { reason })),
    linkClientPayment: async (paymentId: string, transactionId: string) =>
      normalizeClientPayment(await must<unknown>("POST", `/api/admin/finance/payments/${encodeURIComponent(paymentId)}/link`, { transaction_id: transactionId })),
    getReconciliation: async () => normalizeReconciliation(await must<unknown>("GET", "/api/admin/finance/reconciliation")),
    getFinanceOverview: async () => normalizeOverview(await must<unknown>("GET", "/api/admin/finance")),
    createFinAccount: async (input: FinAccountInput) => normalizeFinAccount(await must<unknown>("POST", "/api/admin/finance/accounts", input)),
    updateFinAccount: async (accountId: string, patch: FinAccountPatch) =>
      normalizeFinAccount(await must<unknown>("POST", `/api/admin/finance/accounts/${encodeURIComponent(accountId)}`, patch)),
    removeFinAccount: async (accountId: string) => {
      await must<unknown>("POST", `/api/admin/finance/accounts/${encodeURIComponent(accountId)}/remove`);
    },
    listFinCategories: async () => {
      const r = await must<{ items?: unknown }>("GET", "/api/admin/finance/categories");
      if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
      return r.items.map(normalizeFinCategory);
    },
    createFinCategory: async (input: FinCategoryInput) => normalizeFinCategory(await must<unknown>("POST", "/api/admin/finance/categories", input)),
    updateFinCategory: async (categoryId: string, patch: FinCategoryPatch) =>
      normalizeFinCategory(await must<unknown>("POST", `/api/admin/finance/categories/${encodeURIComponent(categoryId)}`, patch)),
    seedFinCategories: async () => {
      const r = await must<{ items?: unknown }>("POST", "/api/admin/finance/categories/seed");
      if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
      return r.items.map(normalizeFinCategory);
    },
    listLedger: async (filters: LedgerFilters, offset = 0) =>
      normalizeLedgerPage(await must<unknown>("GET", `/api/admin/finance/transactions${ledgerQuery({ ...filters }, offset > 0 ? { offset: Math.floor(offset) } : {})}`)),
    labelLedger: async (ids: string[], input: LabelInput) => {
      const r = await must<{ updated?: unknown }>("POST", "/api/admin/finance/transactions/label", { ids, ...input });
      return typeof r.updated === "number" ? r.updated : 0;
    },
    exportLedgerCsv: async (filters: LedgerFilters) => (await raw("GET", `/api/admin/finance/transactions.csv${ledgerQuery({ ...filters })}`)).blob(),
    getDds: async (period?: string) => normalizeDds(await must<unknown>("GET", `/api/admin/finance/dds${period ? `?period=${encodeURIComponent(period)}` : ""}`)),
    getIncome: async (year?: number) => normalizeIncome(await must<unknown>("GET", `/api/admin/finance/income${year ? `?year=${Math.floor(year)}` : ""}`)),
    listFinImports: async () => {
      const r = await must<{ items?: unknown }>("GET", "/api/admin/finance/imports");
      if (!Array.isArray(r.items)) throw new ApiRequestError("bad_response", 502);
      return r.items.map(normalizeFinImport);
    },
    uploadStatement: async (accountId: string, file: Blob, filename: string, period: { from: string; to: string } | null) => {
      const q = ledgerQuery({ account_id: accountId, filename, period_from: period?.from, period_to: period?.to });
      return normalizeFinImportPreview(await (await raw("POST", `/api/admin/finance/imports${q}`, file)).json());
    },
    confirmFinImport: async (importId: string) => normalizeFinImport(await must<unknown>("POST", `/api/admin/finance/imports/${encodeURIComponent(importId)}/confirm`)),
    rejectFinImport: async (importId: string) => normalizeFinImport(await must<unknown>("POST", `/api/admin/finance/imports/${encodeURIComponent(importId)}/reject`)),
    getStatementTemplate: async () => (await raw("GET", "/api/admin/finance/template")).blob(),
    listAdmins: async () => normalizeAdminTeam(await must<unknown>("GET", "/api/admin/admins")),
    grantAdmin: async (login: string) => normalizeAdminGrant(await must<unknown>("POST", "/api/admin/admins", { login: login })),
    setAdminSections: async (userId: string, sections: string[]) => normalizeAdminUser(await must<unknown>("PUT", `/api/admin/admins/${encodeURIComponent(userId)}/sections`, { sections })),
    setAdminDisabled: async (userId: string, disabled: boolean) =>
      normalizeAdminUser(await must<unknown>("POST", `/api/admin/admins/${encodeURIComponent(userId)}/${disabled ? "disable" : "enable"}`)),
    revokeAdmin: async (userId: string, keep: string[]) => {
      const q = new URLSearchParams();
      for (const id of keep) q.append("keep", id);
      await call("DELETE", `/api/admin/admins/${encodeURIComponent(userId)}${q.size ? `?${q}` : ""}`);
    },
    cancelAdminInvite: async (inviteId: string) => {
      await call("DELETE", `/api/admin/admin-invites/${encodeURIComponent(inviteId)}`);
    },
    prepareClient: async (input: Parameters<Api["prepareClient"]>[0]) => preparedClient(await must<unknown>("POST", "/api/admin/client-invites/prepare", input)),
    listClientInvites: async () => normalizeClientInviteList(await must<unknown>("GET", "/api/admin/client-invites")),
    createClientInvite: async (input: ClientInviteInput) =>
      normalizeClientInvite(asObj(await must<unknown>("POST", "/api/admin/client-invites", input)).item),
    resendClientInvite: async (inviteId: string) =>
      normalizeClientInvite(asObj(await must<unknown>("POST", `/api/admin/client-invites/${encodeURIComponent(inviteId)}/resend`)).item),
    cancelClientInvite: async (inviteId: string) => {
      await call("DELETE", `/api/admin/client-invites/${encodeURIComponent(inviteId)}`);
    },
    resetAdminTotp: async (userId: string) => normalizeAdminUser(await must<unknown>("POST", `/api/admin/admins/${encodeURIComponent(userId)}/totp/reset`)),
    totpState: async () => normalizeTotpState(await must<unknown>("GET", "/api/account/totp")),
    totpSetup: async () => normalizeTotpSetup(await must<unknown>("POST", "/api/account/totp/setup")),
    totpConfirm: async (code: string) => normalizeRecoveryCodes(await must<unknown>("POST", "/api/account/totp/confirm", { code })),
    totpVerify: async (code: string) => normalizeTotpVerify(await must<unknown>("POST", "/api/account/totp/verify", { code })),
    totpRecovery: async () => normalizeRecoveryCodes(await must<unknown>("POST", "/api/account/totp/recovery")),
    totpDisable: async (code: string) => {
      await must<unknown>("POST", "/api/account/totp/disable", { code });
    },
    getSignup: async () => normalizeSignup(await must<unknown>("GET", "/api/admin/signup")),
    setSignupMode: async (mode: SignupMode) => normalizeSignup(await must<unknown>("PUT", "/api/admin/signup", { mode })),
    addSignupLogin: async (login: string) => normalizeSignupItem(await must<unknown>("POST", "/api/admin/signup/allowlist", { login: login })),
    removeSignupLogin: async (id: string) => {
      await call("DELETE", `/api/admin/signup/allowlist/${encodeURIComponent(id)}`);
    },
  };
}
