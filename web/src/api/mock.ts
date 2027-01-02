// Демо-API: выдуманная компания «ВентПром» (ventprom.example). Не боевой код: в боевой сборке не попадает в бандл.
// Сценарий выбирается параметром ?mock=<имя> и хранится в sessionStorage:
//   fresh (по умолчанию) | connected | failing (Метрика не ответила) | empty (счетчиков и сайтов нет) | admin (суперадмин) | staff (обычный админ) | member (не владелец)
//   | expired (доступ к Яндексу перестал работать: плашка «Подключить заново», Issue #111)
// «О компании» (решение 935): ?mock_company=off (по умолчанию, прежняя анкета) | researching | ready | unavailable | browser_site | changes | price_conflict.
// Google (Issue #333): по умолчанию настроен и не подключен; ?mock_google=0 выключает его (кнопки нет, как на сервере без ключей),
//   connected (уже подключен), partial (выдан только Search Console), expired (нужно действие), denied (отказ в согласии),
//   failing (GA4 не ответил), empty (сайтов и ресурсов нет), unconfirmed (Google не подтвердил отзыв при отключении),
//   add (сервер сам добавляет сайт в Search Console, Issue #357: код Google вставляет человек, вторая проверка успешна),
//   gsc (сервер предлагает только Search Console, как при ECHO_GOOGLE_SCOPES=gsc: google_offered ["gsc"], GA4 в discover not_offered).
// Вход по почте: код в демо всегда 123456. ?mock_email=0 выключает вход по почте (как переключатель на сервере).
// Адрес с «ratelimited» дает 429, «taken@» при привязке дает merge_needs_support, «merge@» объединяет аккаунты.
// Ключи ИИ (админка) работают только в сценарии admin; остальные получают 403 admin_only.
// Ключи ИИ (админка): admin и staff читают и проверяют, менять может только admin (staff получает 403 super_admin_only); остальные получают 403 admin_only.
// «Команда» работает только в сценарии admin; остальные получают 403 super_admin_only.
// Логины для проб: existing.user (пользователь уже есть: права выдаются сразу), disabled.user (учетная запись отключена), любой другой верный логин дает приглашение.
// ?mock_reauth=1 включает «нужен повторный вход» (изменения дают 403 reauth_required), ?mock_reauth=0 или новый вход выключает.
// Сами ключи в демо не хранятся и не возвращаются: остается только маска из последних четырех знаков.
import { siteHost } from "../screens/siteSearch";
import type { ClientForm, StaffName } from "../admin/clientAddTypes";
import type { SaleDetail, SaleEvent, SaleNote } from "../admin/salesTypes";
import type { ReceiptAssigned, ReceiptItem } from "../admin/receiptTypes";
import { expectedSite } from "../expectedSite";
import { TELEGRAM_CONSENT_VERSION } from "../tgChannel";
import { THREADS_CONSENT_VERSION } from "../threadsChannel";
import { VK_CONSENT_VERSION, vkName, vkPage } from "../vkChannel";
import { activeProject } from "./project";
import { ALL_FIELDS, textLength } from "../brief-fields";
import { APP_AUTO_MERGE_VERSION, APP_CONSENT_VERSION, AUTO_MERGE_VERSION, CONSENT_VERSION } from "../repoAccess";
import { createLedgerMock } from "./mockLedger";
import { demoPageEditApi, demoPageImprove } from "./mockPageEdit";
import { demoOldPostsApi, demoOldTexts } from "./mockOldPosts";
import { demoAiPlaces } from "./mockAiInsights";
import { demoAiProbeApi } from "./mockAiProbe";
import { demoPageMergeApi } from "./mockPageMerge";
import { demoPageWatch, type DemoPageWatch } from "./mockPageWatch";
import { demoWebmasterDetails } from "./mockWebmasterDetails";
import { demoPostResults } from "./mockPostResults";
import { demoArticlesAi, demoContribution, demoInsights, demoMarkers, demoFresh, demoPeriods, demoSeries, demoSitePages, demoTrafficSources } from "./mockAnalytics";
import { demoMonthlyReport, demoMonthlyReports, demoSearchSplit } from "./mockMonthly";
import { demoWeeklyReport, demoWeeklyReports } from "./mockWeekly";
import { demoHomeResults } from "./mockHome";
import { companyDemoMode, demoAdminFacts, demoCompanyProfile, demoCompanySource, demoConfirmed, demoDecide, demoGet, demoPendingChanges, demoWrite, isCompanyDemoMode, setCompanyDemoKind } from "./mockCompanyProfile";
import { GA4_SCOPE, GSC_SCOPE } from "../google";
import {
  type AnalysisStage,
  type DzenSetup,
  type AnalysisState,
  ApiRequestError,
  type AdminBaseline,
  type BaselineItem,
  type BaselineSource,
  type ClientPayment,
  type AdminAttention,
  type AdminAttentionPublication,
  type AdminOldPrices,
  type AttentionOutcome,
  type BlogFileOutcome,
  type AdminDeletion,
  type AdminDeletionList,
  type ClientStatus,
  type DeletionState,
  type DeletionStatus,
  type FinClient,
  type FinClientCard,
  type FinClientList,
  type FinCommerce,
  type PaymentInput,
  type PaymentState,
  type Reconciliation,
  type AdminGrantResult,
  type AdminInvite,
  type ClientInvite,
  type ClientLogin,
  type ClientInviteInput,
  type ClientInviteList,
  type AdminTeam,
  type AdminSection,
  type AdminUser,
  type AiKey,
  type AiKeyCheck,
  type AiKeyInput,
  type AiKeyPatch,
  type Api,
  type AuditProposal,
  type AuditProposalSource,
  type ArticleDecision,
  type ArticleDetail,
  type ManualRow,
  type ManualState,
  type ManualText,
  type ArticleCard,
  type ArticleReading,
  type ReadingShares,
  type ReadingWeek,
  type ArticleCardBlock,
  type PublishedList,
  type YandexWindow,
  type PublishedResultItem,
  type PublishedResults,
  type ResultSpan,
  type ResultWindow,
  type AuditCheck,
  type AuditReportDetail,
  type AuditReportSummary,
  type Brief,
  type BriefData,
  type CompanyConfirmBody,
  type CompanyDraftOp,
  type BriefField,
  type BriefExportItem,
  type BriefExports,
  type BriefPublic,
  type BriefRecipient,
  BRIEF_RECIPIENTS,
  type Connection,
  type DiscoverResponse,
  type Ga4Property,
  type GoogleCapabilities,
  type GoogleDiscoverResponse,
  type GoogleSiteInput,
  type GscSite,
  type Me,
  type Project,
  type NotifyBot,
  type VkKeyState,
  type DraftRewriteState,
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
  type NotifyPurpose,
  type BlogPlace,
  type Site,
  type LeadGoalsList,
  type SiteHealth,
  type AiQuestionAnswers,
  type AiBots,
  type AiResults,
  type TrafficAi,
  type OptimizationPlan,
  type SiteEditItem,
  type SiteEditProposal,
  type SiteEditState,
  type GoogleSiteAdd,
  type SiteSetup,
  type SiteSetupOp,
  type SitePlanState,
  type AdminStrategyStep,
  type AdminStrategyTopics,
  type AdminRepoAccess,
  type AdminRepoFormat,
  type AdminRepoFormatSuggestion,
  type AdminWebmasterQueries,
  type PackageHistoryItem,
  type AssignPackageBody,
  type PackageEvent,
  type PackageInfo,
  type PackageMonth,
  type PackageView,
  type ServicePlan,
  type GenerationInputPreview,
  type TopicsInputPreview,
  type StrategyPlanItem, StrategyPlanView,
  type StrategyState,
  type StrategyTopic,
  type SiteInput,
  type SiteProbe,
  type SignupAllowItem,
  type SignupMode,
  type SignupSettings,
  type WebmasterMethod,
  type RepoAccess,
  type RepoAccessCheck,
  type RepoAccessInput,
  type WordPressAccess,
  type WordPressInput,
  type WebmasterStatus,
  type AuditConsent,
  type BlogInput,
  type BlogView,
  type AuditEntry,
  type AuditLead,
  type AuditLeadPage,
  type LeadContactKind,
  type SiteAudit,
  type AuditPage,
  type AuditQuery,
  type AdminClient,
  type ManualMark,
  type TestTag,
  type AdminClientCard,
  type AdminClientStall,
  type ClientAsk,
  type ClientAsks,
  type GoogleCheck,
  type IndexGate,
  type ClientContacts,
  type ClientProgress,
  type ClientProgressStep,
  type AdminClientList,
  type PublishingState,
  type SiteGroup,
  type SiteOff,
  type SiteServiceState,
  type SiteConnection,
  type SiteReportChat,
  type SiteSummary,
  type TotpSetup,
  type TotpState,
  type TotpVerifyResult,
  type PublishConnection,
  type IndexStop,
  type ReleaseStop,
  type PublishConnectionCheck,
  type PublishHandoff,
  type AdminCompanyProfile,
  type PublisherGuard,
} from "./types";

export type MockScenario = "fresh" | "connected" | "failing" | "empty" | "admin" | "staff" | "member" | "expired";
const SCENARIOS: MockScenario[] = ["fresh", "connected", "failing", "empty", "admin", "staff", "member", "expired"];
const KEY = "echo-mock-state-v1";
let pausedAt: PublishingState["paused"] = null;
let siteOff: SiteOff = null; // отключение сайта владельцем (решение 917): в демо только в памяти страницы
// Заявка на удаление данных (Issue #195): в демо только состояние в памяти страницы, ничего не удаляется.
const DEMO_REPO_FORMAT: AdminRepoFormat = {
  generator: "astro", dir: "src/content/blog", file: "{slug}.md", url: "https://example.com/blog/{slug}/",
  fields: { title: "title", description: "description", date: "pubDate" }, date_format: "date", static: { draft: false }, body: "markdown",
};
let demoRepoAccess: AdminRepoAccess = { status: "no_format", reason: null, repo: "example/site", checked_at: null, format: null, proposal: null };
const demoRepoSuggestion = (): AdminRepoFormatSuggestion => ({
  repo: demoRepoAccess.repo ?? "",
  format: { ...DEMO_REPO_FORMAT },
  warnings: ["unfilled_keys", "no_deploy_workflow"],
  evidence: {
    branch: "main", dir: DEMO_REPO_FORMAT.dir, dirs: [{ dir: DEMO_REPO_FORMAT.dir, count: 12 }], files: { md: 12 }, samples: 3,
    unfilled_keys: ["heroImage"], url_confirmed: true, deploy_workflows: [], workflows_read: 1, workflows_total: 1, any_branch_workflows: [], unparsed_workflows: [], product_signs: [],
  },
});
const demoFormats = (): AdminAttention["formats"] =>
  demoRepoAccess.status === "no_format" ? [{ client_id: "c2", client_name: "Кухни на заказ (демо)", site_url: "https://kitchens.example", reasons: ["unfilled_keys", "no_deploy_workflow"], has_format: true, since: "2026-12-15T10:00:00Z" }] : [];
let demoHelpNumber = 17;
let demoDeletion: DeletionState["request"] = null;
const demoDeletionState = (): DeletionState => ({ request: demoDeletion, response_working_days: 10, backup_retention_days: 56 });
const ALL_HOLD = ["publisher", "site_edit", "indexnow", "generation", "import", "metrika", "webmaster", "google", "article_results", "token_health", "notify", "reports"] as const;
let demoAdminDeletions: AdminDeletion[] = [
  { id: "d1", number: "3f9a1c27", client_id: "c2", client_name: "ВентПром (демо)", status: "new", created_at: "2026-12-11T09:00:00Z", due_on: "2026-12-25", overdue: false, decided_at: null, note: null, client_ref: "c2", brief_copies: 0, overdue_from: "2026-12-26", decision_due_on: "2026-12-29", delete_by: null, delete_near: false, hold: { reason: "deletion_request", level: "light", stopped: ["publisher", "site_edit", "indexnow", "generation", "import"], running: ["metrika", "webmaster", "google", "article_results", "token_health", "notify", "reports"] } },
  { id: "d2", number: "b04e7d15", client_id: "c1", client_name: "Echo AI (демо)", status: "declined", created_at: "2026-12-01T09:00:00Z", due_on: "2026-12-15", overdue: false, decided_at: "2026-12-02T09:00:00Z", note: "Заявку подал не владелец", client_ref: "c1", brief_copies: 0, overdue_from: null, decision_due_on: null, delete_by: null, delete_near: false, hold: null },
];
// «Ждет решения» (Issue #621): вымышленные клиенты, действия только в памяти страницы.
let demoManualMarks: ManualMark[] = [{ id: "mm1", title: "Как выбрать кухню: таблица размеров", channel: "site", url: "https://example.ru/kak-vybrat-kuhnyu/", published_at: "2026-12-24T09:00:00+00:00" }];
let demoOldPrices: AdminOldPrices[] = [
  { id: "op1", client_id: "c2", client_name: "Кухни на заказ (демо)", site_url: "https://kitchens.example", title: "Сколько стоит кухня под ключ: расчет по метражу", url: "https://kitchens.example/blog/skolko-stoit-kuhnya/", since: "2026-12-15T10:00:00Z", places: ["Кухня под ключ стоит от 150 000 рублей."], brief_prices: ["Кухня от 170 000 руб.", "Замер бесплатно"], prices: "e".repeat(64) },
];
let demoAttentionPubs: AdminAttentionPublication[] = [
  { id: "p1", client_id: "c2", client_name: "Кухни на заказ (демо)", client_slug: "c-3f9a1b2c", site_url: "https://kitchens.example", article_id: "a1", article_slug: "kak-vybrat-stoleshnicu", title: "Как выбрать столешницу для кухни: материалы и цены", channel: "site", status: "unknown", reason: "stale_publishing", needs_human: true, maybe_posted: true, attempts: 2, attempt_started_at: "2026-12-14T09:00:00Z", updated_at: "2026-12-14T09:20:00Z", url: "https://github.com/kitchens-example/site/pull/7", actions: ["published", "not_published", "failed", "retry_confirmed"] },
  { id: "p2", client_id: "c2", client_name: "Кухни на заказ (демо)", client_slug: "c-3f9a1b2c", site_url: "https://kitchens.example", article_id: "a2", article_slug: "razmery-kuhonnogo-ugolka", title: "Размеры кухонного уголка: таблица по метражу", channel: "tg", status: "failed", reason: "telegram: пост не принят к отправке: чат не найден", needs_human: true, maybe_posted: false, attempts: 3, attempt_started_at: null, updated_at: "2026-12-15T11:00:00Z", url: null, actions: ["retry", "failed"] },
  { id: "p3", client_id: "c1", client_name: "Мастерская света (демо)", client_slug: "c-77aa10de", site_url: null, article_id: "a3", article_slug: "svet-dlya-prihozhey", title: "Свет для прихожей: расчет количества светильников", channel: "site", status: "awaiting", reason: "pr_open_7d", needs_human: true, maybe_posted: false, attempts: 1, attempt_started_at: "2026-12-10T08:00:00Z", updated_at: "2026-12-10T08:05:00Z", url: "https://github.com/light-example/site/pull/3", actions: ["published", "failed"] },
];
const demoAttentionArticles: AdminAttention["articles"] = [
  { id: "a4", client_id: "c2", client_name: "Кухни на заказ (демо)", client_slug: "c-3f9a1b2c", slug: "ceny-na-fasady", title: "Цены на фасады для кухни", status: "revision_requested", comment: "Уберите абзац про рассрочку.\nИ поправьте цену на МДФ.", comment_pii: [], content_sha256: "a".repeat(64), updated_at: "2026-12-15T09:00:00Z" },
  { id: "a5", client_id: "c1", client_name: "Мастерская света (демо)", client_slug: "c-77aa10de", slug: "led-lenta", title: "Светодиодная лента: как подобрать", status: "rejected", comment: "Не подходит. Звоните на 8 900 000-00-00.", comment_pii: ["phone"], content_sha256: "b".repeat(64), updated_at: "2026-12-14T09:00:00Z" },
];
// Файлы блога, которые держит выкладка (решение 895, часть 5в): вымышленный репозиторий.
let demoBlogFiles: AdminAttention["files"] = [
  { id: "f1", client_id: "c1", client_name: "Мастерская света (демо)", client_slug: "c-77aa10de", repo: "light-example/blog", path: "blog/svet-v-vannoy.md", kind: "new", base_sha: "", blob_sha: "c".repeat(40), first_seen_at: "2026-12-15T10:00:00Z", last_seen_at: "2026-12-15T10:15:00Z", history_url: "https://github.com/light-example/blog/commits/main/blog/svet-v-vannoy.md" },
  { id: "f2", client_id: "c1", client_name: "Мастерская света (демо)", client_slug: "c-77aa10de", repo: "light-example/blog", path: "blog/led-lenta.md", kind: "delete", base_sha: "d".repeat(40), blob_sha: "", first_seen_at: "2026-12-15T11:00:00Z", last_seen_at: "2026-12-15T11:15:00Z", history_url: "https://github.com/light-example/blog/commits/main/blog/led-lenta.md" },
];
const publishingView = (): PublishingState => ({
  site: { url: "https://echo-ai.tech", engine: "unknown" },
  paused: pausedAt,
  limits: { site_per_day: 2, channel_per_day: 1 },
  channels: [{ channel: "site", counts: { published: 1, pending: 2 } }],
});
const WP_EMPTY: WordPressAccess = { status: "not_connected", site_url: null, username: null, can_reconcile: false, can_retire: false, app_password_confirmed: false, reason: null, checked_at: null, updated_at: null };
/** Демо-доступ к WordPress: в памяти, пароль нигде не хранится. */
/** Демо: раздел «Статьи» нашли сами. */
const WP_SECTIONS: Pick<WordPressAccess, "section" | "sections"> = {
  section: { source: "auto", id: 7, name: "Статьи" },
  sections: [{ id: 7, name: "Статьи", count: 43 }, { id: 9, name: "Новости", count: 12 }, { id: 1, name: "Без рубрики", count: 0 }],
};
let wpAccess: WordPressAccess = WP_EMPTY;
const REPO_VERSION = CONSENT_VERSION;
/** Как на сервере: новое подключение включает автослияние, выключенное у подключенного остается выключенным. */
const mergeOnConnect = () => repoAccess.status === "none" || repoAccess.auto_merge;
const REPO_EMPTY: RepoAccess = { status: "none", reason: null, repo: null, token_mask: null, expires_at: null, checked_at: null, format: null, format_source: null, proposal: null, consent_version: REPO_VERSION, consent_current: true, auto_merge: false, auto_merge_outdated: false, auto_merge_version: AUTO_MERGE_VERSION, method: null, app_available: true, app_consent_version: APP_CONSENT_VERSION, app_page: "https://github.com/apps/echo-ai-clients" };
/** Приложение GitHub в демо (?mock_github=...): on, 0 (не настроено), choose (несколько репозиториев при возврате), denied (клиент не разрешил). */
let githubMode: "on" | "off" | "choose" | "denied" = "on";
const GITHUB_CHOICES = [
  { installation_id: 101, repository_id: 1001, repo: "echo-demo/site", account: "echo-demo" },
  { installation_id: 101, repository_id: 1002, repo: "echo-demo/docs", account: "echo-demo" },
];
const withApp = (r: RepoAccess): RepoAccess => ({ ...r, app_available: githubMode !== "off" });
/** Демо-доступ к репозиторию сайта: в памяти, токен нигде не хранится (решение 131). ?mock_repo=none|no_format|active|needs_action|app задает готовое состояние (app: через приложение GitHub); ?mock_github=0|choose|denied задает ответ приложения GitHub. */
let repoAccess: RepoAccess = REPO_EMPTY;
const REPO_DEMO_FORMAT = { dir: "src/content/blog", url: "https://echo-ai.tech/blog/{slug}/" };

/** Демо безопасной правки: в памяти, сайт не вызывается. Две «наши» записи, правка и откат работают как на сервере. */
const DEMO_POSTS = [
  { publication_id: "pub-1", post_id: 10, url: "https://ventprom.example/kak-vybrat-kuhnyu/", article_title: "Как выбрать кухню" },
];
let editEnabled = false;
let oldPosts = false;
let editItems: SiteEditItem[] = [];
let editJournal: SiteEditState["journal"] = [];
const editNote = "Безопасная правка меняет только заголовок и краткое описание записей, опубликованных Echo AI, и только после вашего согласия на каждую правку, кроме заголовков слабых записей, если вы отдельно разрешили менять их нам самим.";
const editView = (): SiteEditState => ({
  available: true,
  reason: null,
  enabled: editEnabled,
  site_url: "https://ventprom.example",
  note: editNote,
  limits: { per_day: 5, used_today: editItems.filter((e) => e.status === "verified" || e.status === "rolled_back").length, title_max: 200, excerpt_max: 500 },
  posts: DEMO_POSTS,
  edits: editItems,
  journal: editJournal,
  old: { open: true, enabled: oldPosts, allowed: oldPosts, auto: oldPosts, text: oldPosts, retire: oldPosts ? null : "permission_off", current: oldPosts },
});
const editLog = (edit_id: string | null, action: string, outcome = "ok") => {
  editJournal = [{ at: "2026-12-08T12:00:00Z", edit_id, actor: "client", action, outcome }, ...editJournal];
};
const setEdit = (id: string, patch: Partial<SiteEditItem>): SiteEditItem => {
  const cur = editItems.find((e) => e.id === id);
  if (!cur) throw new ApiRequestError("not_found", 404);
  const next = { ...cur, ...patch };
  editItems = editItems.map((e) => (e.id === id ? next : e));
  return next;
};

/** Демо настройки сайта (Issue #1207): в памяти, сайт и Яндекс не вызываются. Запуск создает счетчик, первая проверка ждет код или плагин, вторая видит данные. */
/** ?mock_google=add: сервер сам добавляет сайт в Search Console (Issue #357). Код вставляет человек, вторая проверка успешна. */
let googleAddDemo = 0;
function googleAddView(mode: GoogleMode, g: Connection | null, site: Site | null): GoogleSiteAdd {
  const on = mode === "add" && g?.status === "connected" && site !== null;
  const status = !on ? "off" : site.gsc_site_url ? "done" : "active";
  return {
    status, need: status === "active" ? "install_code" : null, busy: false, can_start: false, by_link: false, version: "demo",
    tag: status === "active" ? '<meta name="google-site-verification" content="DemoDemoDemoDemoDemoDemo" />' : null,
    site: site?.url ?? null, channel: "tilda", checked_at: status === "active" ? NOW : null,
  };
}

interface SetupDemo { status: SiteSetup["status"]; actions: string[]; checks: number; journal: SiteSetupOp[]; }
let setupDemo: SetupDemo = { status: "off", actions: [], checks: 0, journal: [] };
const SETUP_VERSION = "demo.1";
const SETUP_TEXT: Record<string, string> = {
  counter_create: "Создать счетчик Метрики в подключенном аккаунте Яндекса, если подходящего нет. Вебвизор будет выключен.",
  webmaster_add: "Добавить сайт в Вебмастер подключенного аккаунта Яндекса, подтвердить права на него, отправлять туда карту сайта и просить Яндекс зайти на новые и исправленные страницы.",
  install_wordpress: "Передать номер счетчика и код подтверждения плагину Echo AI на вашем WordPress.",
};
const setupOp = (action: string, status: SiteSetupOp["status"], resource: string | null = null): SiteSetupOp => ({
  id: `setup-${setupDemo.journal.length + 1}`, action, status, error: null, resource, url: null, undo_pull: null, at: "2026-12-08T12:00:00Z", undone_at: null, can_undo: action.startsWith("install_") && status === "done",
});
function setupView(site: Site | null, yandex: boolean, link = false): SiteSetup | null {
  if (!site) return null;
  const wp = site.engine === "wordpress";
  const on = setupDemo.status !== "off";
  const data = setupDemo.status === "done";
  const code = data || (on && setupDemo.checks > 0);
  const actions = ["counter_create", "webmaster_add", ...(wp ? ["install_wordpress"] : [])].filter((a) => a !== "counter_create" || !site.metrika_counter_id);
  const need = (c: string): SiteSetup["needs"][number] => ({ code: c, reason: null, counters: [], url: null, connected: false, link: false });
  return {
    site: site.url,
    host: googleHost(site.url),
    status: setupDemo.status,
    busy: false,
    held: false,
    yandex,
    channel: site.engine === "wordpress" || site.engine === "tilda" || site.engine === "bitrix" || site.engine === "static" ? site.engine : "other",
    consent: on ? { at: "2026-12-08T12:00:00Z", version: SETUP_VERSION, actions: setupDemo.actions, source: "owner" } : null,
    offer: { version: SETUP_VERSION, actions: actions.map((a) => ({ code: a, text: SETUP_TEXT[a], separate: false })) },
    steps: { counter: Boolean(site.metrika_counter_id), webmaster: data || Boolean(site.webmaster_host_id), code, data },
    needs: !on || code ? [] : yandex ? [need(wp ? "install_plugin" : "install_code")] : [{ ...need("connect_yandex"), link }],
    values: {
      counter_id: site.metrika_counter_id,
      counter_code: site.metrika_counter_id ? `<script>/* счетчик ${site.metrika_counter_id} */</script>` : null,
      verification_code: "a1b2c3d4e5f60718",
      verification_tag: '<meta name="yandex-verification" content="a1b2c3d4e5f60718" />',
      google_tag: null,
    },
    checked_at: on ? "2026-12-08T12:00:00Z" : null,
    next_at: null,
    deadline_at: on ? "2027-01-07T12:00:00Z" : null,
    journal: setupDemo.journal,
  };
}

const delay = (ms = 220) => new Promise((r) => setTimeout(r, ms));

/** Режим демо-Google (?mock_google=...): off, on и особые случаи из шапки файла. */
type GoogleMode = "off" | "on" | "add" | "partial" | "denied" | "failing" | "empty" | "unconfirmed" | "shared" | "gsc";
const GOOGLE_MODES: GoogleMode[] = ["off", "on", "add", "partial", "denied", "failing", "empty", "unconfirmed", "shared", "gsc"];

interface State {
  signedIn: boolean;
  /** Подключение Google клиента (Issue #333). null = такой строки у клиента нет. */
  google: Connection | null;
  pageWatch?: DemoPageWatch;
  googleMode: GoogleMode;
  /** «О компании» (решение 935): выбранный вид демо, ?mock_company=; нет значения: выключено, прежняя анкета. */
  companyMode?: import("./mockCompanyProfile").CompanyDemoMode;
  probe: SiteProbe | null;
  /** План оптимизации сайта (демо): появляется после «Проверить сайт». */
  plan: OptimizationPlan | null;
  scenario: MockScenario;
  connection: Connection;
  site: Site | null;
  brief: Brief;
  articles: ArticleDetail[];
  /** Ручная публикация (демо): строки сайта по id статьи, пока статья не вышла или вышла вручную. */
  manual: Record<string, MockManual>;
  /** Отчеты аудита этого клиента (демо). */
  audit: AuditReportDetail[];
  aiKeys: AiKey[];
  reauth: boolean;
  /** Кто вошел: почта (если привязана) и привязан ли Яндекс ID. */
  account: { email: string | null; yandexLinked: boolean; password?: string | null; passwordAt?: string | null };
  /** Другие сеансы демо (Issue #889): завершенные убираются. */
  otherSessions?: string[];
  /** Адрес, на который «отправлен» код, и сколько попыток осталось. */
  pendingEmail: { email: string; attempts: number; account: boolean } | null;
  admins: AdminUser[];
  invites: AdminInvite[];
  signup: Omit<SignupSettings, "fresh_until">;
  /** Бот Telegram: настроен ли, имя и маска токена (сам токен в демо нигде не хранится). */
  notifyBot: { bot: string; key_hint: string; status: NotifyBot["status"]; updated_at: string } | null;
  /** Чат оповещений команды (демо): привязан ли и сколько раз после выдачи кода опрошено состояние (после двух «привязался»). */
  teamAlert?: { linked_at: string | null; polls: number | null; topic?: number | null };
  bankIncome?: BankIncome;
  notifyChats: NotifyChat[];
  /** Отправленные из списка отчеты по сайтам. */
  siteReports?: Record<string, { weekly: boolean; monthly: boolean; sent: string | null; thread_id?: number | null }>;
  /** Группы отчета по сайтам: сколько раз спросили о ссылке (после двух «подключилась»), on, off (отвязана). */
  reportGroups?: Record<string, number | "on" | "off">;
  /** Выданный код: через два обновления списка демо «привязывает» чат. */
  notifyPending: { purpose: NotifyPurpose; polls: number } | null;
  /** Дополнительные проекты (демо, решение 107): данные экранов в демо одни на все проекты, различаются название и сайт. */
  teamId?: string | null;
  /** Стартовая страница сотрудника; нет: по открытым разделам. */
  startPage?: string | null;
  /** Демо сайта, который ведет другой администратор (?mock_led=1). */
  led?: boolean;
  extraProjects: { id: string; name: string; site_url: string | null }[];
  /** Выбранный проект: MAIN_ID это «ВентПром», остальные из extraProjects. */
  currentProject: string;
  /** Переименованный первый проект. */
  projectNames?: { c1?: string };
}
/** Строка сайта в демо: автоматика (auto) или ручная публикация (manual); textShown закрывает возврат автоматике. */
interface MockManual { mode: "auto" | "manual"; published: boolean; url: string | null; at: string | null; textShown: boolean }
const DEMO_CODE = "123456";
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const MOCK_MODELS = ["gpt-4o-mini", "gpt-4o", "deepseek-chat", "llama-3.3-70b-instruct", "qwen2.5-72b-instruct"];
const aiKeysInitial = (): AiKey[] => [
  {
    id: "k1",
    name: "Шлюз ИИ",
    base_url: "https://llm.gateway.example/v1",
    model: "gpt-4o-mini",
    key_hint: "…a1b2",
    is_primary: true,
    status: "ok",
    check_error: null,
    checked_at: NOW,
    models_count: MOCK_MODELS.length,
    model_found: true,
    updated_at: NOW,
    updated_by: "Иван Петров",
  },
];
/** Каталог разделов админки, как отдает сервер (тексты label и hint приходят с сервера). Порядок важен. */
const SECTION_CATALOG: AdminSection[] = [
  { key: "clients", label: "Клиенты", hint: "Сопровождение клиентов: список, статусы, оплаты", default_for_admin: true, grantable: true },
  { key: "articles", label: "Статьи", hint: "Статьи клиентов на проверке и в публикации", default_for_admin: true, grantable: true },
  { key: "ai_keys", label: "Ключи ИИ", hint: "Только просмотр и проверка; менять может только суперадмин", default_for_admin: false, grantable: true },
  { key: "service_packages", label: "Тарифы и автопубликация", hint: "Назначить клиенту тариф, продлить, приостановить, снять. Вместе с разделом «Клиенты». Цены видны, суммы оплат и расходы нет", default_for_admin: false, grantable: true },
  { key: "tariffs", label: "Создание тарифов", hint: "Список тарифов: добавить, изменить цену и условия, убрать в архив", default_for_admin: false, grantable: true },
  { key: "finance", label: "ДДС и финансы", hint: "Счета, выписки, движение денег", default_for_admin: false, grantable: true },
  { key: "finance_view", label: "Прибыль и счет Echo AI", hint: "Прибыль по клиентам и движение по счету Echo AI, только просмотр. Видны расходы и вывод владельцу", default_for_admin: false, grantable: true },
  { key: "receipts", label: "Поступления", hint: "Приходы на счет Echo AI без клиента: указать, чей платеж, и отметить оплаченный период. Видны плательщик, назначение и все клиенты: сайт, первый неоплаченный день, при совпадении периодов даты прежних оплат. Расходов, остатка и прибыли нет", default_for_admin: false, grantable: true },
  { key: "api", label: "API и интеграции", hint: "Ключи и подключения внешних сервисов компании", default_for_admin: false, grantable: true },
  { key: "audit", label: "Журнал действий", hint: "Кто что менял в админке", default_for_admin: false, grantable: true },
  { key: "leads", label: "Продажи", hint: "Заявки: контакт, результат разговора, заметки, предложение, удаление", default_for_admin: false, grantable: true },
  { key: "settings", label: "Настройки платформы", hint: "Общие настройки кабинета", default_for_admin: false, grantable: true },
  { key: "team", label: "Команда", hint: "Люди, роли, доступы и регистрация: только суперадмин", default_for_admin: false, grantable: false },
];
const ALL_SECTIONS = SECTION_CATALOG.map((x) => x.key);
/** Открытые разделы сценария staff (админ без прав суперадмина). */
const STAFF_SECTIONS = ["clients", "articles", "ai_keys"];
const adminsInitial = (): AdminUser[] => [
  { id: "u1", login: "ivan.petrov", display_name: "Иван Петров", platform_role: "super_admin", last_login_at: "2026-12-09T08:30:00Z", is_me: true, disabled: false, totp: true, sections: [...ALL_SECTIONS], projects: [] },
  { id: "u2", login: "anna.sidorova", display_name: "Анна Сидорова", platform_role: "admin", last_login_at: "2026-12-07T14:10:00Z", is_me: false, disabled: false, totp: true, sections: ["clients", "articles"], projects: [] },
  { id: "u3", login: "maksim.kuznetsov", display_name: "Максим Кузнецов", platform_role: "admin", last_login_at: null, is_me: false, disabled: false, totp: false, sections: ["clients", "articles", "ai_keys", "finance"], projects: [{ id: "c2", name: "ВентПром (демо)", url: "https://ventprom.example" }] },
];
const invitesInitial = (): AdminInvite[] => [{ id: "i1", login: "olga.novikova", created_at: "2026-12-08T09:00:00Z", expires_at: "2026-12-15T09:00:00Z" }];
const signupInitial = (): State["signup"] => ({
  mode: "allowlist",
  mode_source: "server",
  server_allowlist_count: 2,
  allowlist: [
    { id: "s1", login: "vent.client", created_at: "2026-12-05T10:00:00Z", used_at: "2026-12-06T11:20:00Z" },
    { id: "s2", login: "stroy.partner", created_at: "2026-12-08T10:00:00Z", used_at: null },
  ],
});
/** Как на сервере: без регистра, без @yandex.ru и @ya.ru; пустой результат или лишние знаки = неверный логин. */
/** Ключ для сравнения, как на сервере: регистр не важен, точка равна дефису, @yandex.ru и @ya.ru сводятся к логину. */
function mockTopic(link: string): number | null {
  const found = /^(?:https:\/\/)?t\.me\/(?:c\/\d+|[A-Za-z]\w+)\/(\d+)/.exec(link.trim());
  if (link.trim() && !found) throw new ApiRequestError("topic_link_bad", 409);
  return found ? Number(found[1]) : null;
}
const bankOff = (): BankIncome => ({
  server_ip: "159.194.252.11", configured: false, key_hint: "", linked: false, group: false, topic: null, code_pending: false, show_payer: false, error: null, ok_at: null, missed_since: null, accounts: [],
});
function canon(raw: string): string {
  const v = raw.trim().toLowerCase();
  if (/^[^@\s]+@[a-z0-9.-]+\.[a-z]{2,}$/.test(v) && !/@(yandex\.ru|ya\.ru)$/.test(v)) return `email:${v}`;
  const login = v.replace(/@(yandex\.ru|ya\.ru)$/, "").replace(/\./g, "-");
  if (!/^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$/.test(login)) throw new ApiRequestError("invalid_login", 400);
  return `ya:${login}`;
}

/** Демо-проверка по имени хоста: каждый случай из check_error виден на экране. */
function mockCheck(k: AiKey): AiKeyCheck {
  const host = k.base_url.replace(/^https:\/\//, "").replace(/[/?#:].*$/, "");
  const fail = (code: string): AiKeyCheck => ({
    item: { ...k, status: "failed", check_error: code, checked_at: new Date().toISOString(), models_count: null, model_found: null },
    models: [],
  });
  if (/ratelimited/.test(host)) throw new ApiRequestError("rate_limited", 429);
  if (/badkey/.test(host)) return fail("unauthorized");
  if (/notfound/.test(host)) return fail("not_found");
  if (/unreachable/.test(host)) return fail("unreachable");
  if (/timeout/.test(host)) return fail("timeout");
  const found = MOCK_MODELS.includes(k.model);
  return {
    item: { ...k, status: "ok", check_error: null, checked_at: new Date().toISOString(), models_count: MOCK_MODELS.length, model_found: found },
    models: [...MOCK_MODELS],
  };
}
const goodBaseUrl = (u: string) => {
  try {
    const x = new URL(u);
    return x.protocol === "https:" && x.hostname.includes(".") && !x.username && !x.password && (x.port === "" || x.port === "443") && !/^\d+(\.\d+){3}$/.test(x.hostname);
  } catch {
    return false;
  }
};
const hintOf = (key: string) => (key.length >= 20 ? `…${key.slice(-4)}` : ""); // как HINT_MIN_LEN на сервере

const NOW = "2026-12-08T12:00:00Z";
const scopes = ["login:info", "metrika:read", "webmaster:hostinfo"];

// Облачный бриф в демо: тот же порядок и заголовки, что в app/echo_api/brief.py (PUBLIC_SECTIONS); хеш условный.
const DEMO_BRIEF: BriefData = { company: "ВентПром, вентиляция для складов и цехов", services: "Монтаж и обслуживание приточной вентиляции", regions: "Челябинск, Екатеринбург" };
const DEMO_SECTIONS: [BriefField, string][] = [
  ["company", "Компания"], ["services", "Услуги и товары"], ["price_note", "Цены"], ["experience", "Опыт компании"],
  ["sources", "Разрешенные источники фактов"], ["topic", "Тематика"], ["audience", "Клиенты"], ["regions", "Регионы"],
  ["competitors", "Конкуренты"], ["goal", "Цель"], ["tone", "Тон текстов"], ["banned_words", "Запретные слова и обещания"],
  ["facts", "Факты и ограничения"],
];
let demoBriefMeta: { approved_sha: string | null; approved_at: string | null; exported_sha: string | null; exported_at: string | null } = {
  approved_sha: null, approved_at: null, exported_sha: null, exported_at: null,
};
const DEMO_RECIPIENTS: BriefExports["recipients"] = [
  { id: "ech-content", label: "закрытый репозиторий содержимого клиентов ech-content (GitHub)" },
  { id: "ech", label: "публичный репозиторий ech (GitHub), только собственный клиент Echo AI" },
];
let demoExports: BriefExportItem[] = [];
function demoExportsView(): BriefExports {
  return { can_mark: true, schema_version: 2, recipients: DEMO_RECIPIENTS, outstanding: demoExports.filter((x) => !x.copy_deleted_at).length, items: demoExports };
}
function demoBriefPublic(data: BriefData, meta = demoBriefMeta): BriefPublic {
  let text = "# Облачный бриф\n\n";
  const chans = (data.channels ?? "").split(/[\s,;]+/).filter((c) => ["tg", "max", "vk", "ok", "dzen"].includes(c));
  if (chans.length) text += `channels: site, ${["tg", "max", "vk", "ok", "dzen"].filter((c) => chans.includes(c)).join(", ")}\n\n`;
  for (const [k, title] of DEMO_SECTIONS) if ((data[k] ?? "").trim()) text += `## ${title}\n\n${(data[k] ?? "").trim()}\n\n`;
  let h = 0;
  for (const ch of text) h = (h * 31 + ch.codePointAt(0)!) >>> 0;
  const sha = h.toString(16).padStart(8, "0") + "0000";
  const full = sha.padEnd(64, "0");
  const missing = (["company", "services", "regions"] as BriefField[]).filter((k) => !(data[k] ?? "").trim());
  return { text: text.trimEnd() + "\n", sha, full_sha: full, findings: [], missing, ready: missing.length === 0, approved: meta.approved_sha === full, approved_at: meta.approved_sha === full ? meta.approved_at : null, exported_sha: meta.exported_sha, exported_at: meta.exported_at, deletion_pending: false, schema_version: 2, path: "content/demo/brief-public.md" };
}

function articles(): ArticleDetail[] {
  const mk = (id: string, slug: string, title: string, status: ArticleDetail["status"], publish_at: string | null, extra: Partial<ArticleDetail> = {}): ArticleDetail => ({
    id,
    slug,
    title,
    status,
    publish_at,
    updated_at: NOW,
    meta_description: "Как выбрать приточную вентиляцию для склада: расчет воздухообмена, шаблон таблицы и частые ошибки.",
    client_comment: null,
    content_sha256: `mock-${id}-v1`,
    cover: null,
    blocks: [
      { type: "p", text: "Демо-текст статьи. Реальные факты в статьях берутся только из брифа клиента, цены только из цен брифа клиента." },
      { type: "h2", text: "Как посчитать воздухообмен" },
      { type: "p", text: "Объем помещения умножаем на кратность воздухообмена. Таблица кратностей приложена к статье как шаблон." },
      { type: "ul", text: ["Складские помещения без людей: 1–2 обмена в час", "Рабочие зоны: по нормам для вашего вида деятельности"] },
      { type: "table", header: true, rows: [["Помещение", "Кратность, обменов в час"], ["Склад без людей", "1–2"], ["Цех", "по нормам (https://example.org/norms)"]] },
    ],
    ...extra,
  });
  return [
    mk("a1", "raschet-vozdukhoobmena-sklada", "Расчет воздухообмена склада: таблица и пример", "in_review", null),
    mk("a2", "kak-vybrat-pritochnuyu-ventilyaciyu", "Как выбрать приточную вентиляцию для цеха", "in_review", null, {
      cover: { name: "cover.webp", alt: "Приточная вентиляция в цехе с воздуховодами под потолком", width: 1200, height: 630 },
      blocks: [
        { type: "p", text: "Демо-статья с картинкой: подпись нужна и поиску, и людям." },
        { type: "image", name: "scheme.webp", alt: "Схема подачи воздуха в цехе: приток сверху, вытяжка у пола", width: 1000, height: 600 },
        { type: "p", text: "Текст после картинки." },
      ],
    }),
    mk("a3", "shablon-tz-na-ventilyaciyu", "Шаблон технического задания на вентиляцию", "revision_requested", null, { client_comment: "Уточните единицы измерения в таблице." }),
    mk("a4", "kogda-menyat-filtry", "Когда менять фильтры вентиляции: график обслуживания", "scheduled", "2026-12-15T09:00:00Z", { publish_target: { ready: true, kind: "wordpress", reason: null } }),
    mk("a5", "zvukoizolyaciya-ventilyatsii", "Шум вентиляции: как снизить без замены оборудования", "published", "2026-12-01T09:00:00Z"),
    mk("a6", "kak-proverit-ventilyaciyu-sklada", "Как проверить вентиляцию склада самостоятельно: чек-лист", "approved", null, { publish_target: { ready: false, kind: "wordpress", reason: "no_access" } }),
  ];
}

/** Ключ демо-отчета: «на лендинге» посетитель получил бы такой (43 знака). В демо привязывается именно он. */
export const MOCK_AUDIT_KEY = "demo-audit-key-0000000000000000000000000000";
const AUDIT_CHECKS: AuditCheck[] = [
  { id: "robots", group: "site", title: "robots.txt", status: "problem", summary: "Сайт закрыт от индексации в robots.txt", detail: "В robots.txt есть правило Disallow: / для всех роботов.", fix: "Уберите правило Disallow: / или ограничьте его служебными разделами." },
  { id: "noindex", group: "site", title: "Запрет индексации на главной", status: "ok", summary: "Главная не закрыта от индексации", detail: "Метатег robots и заголовок X-Robots-Tag запрета не содержат.", fix: "Действий не требуется." },
  { id: "sitemap", group: "site", title: "Карта сайта", status: "problem", summary: "Карта сайта sitemap.xml не найдена", detail: "По адресам /sitemap.xml и из robots.txt карта не открылась.", fix: "Создайте sitemap.xml и укажите ее в robots.txt." },
  { id: "metrika", group: "site", title: "Яндекс Метрика", status: "no_data", summary: "Счетчик в коде главной не найден", detail: "Счетчик мог быть подключен через тег-менеджер: такие скрипты проверка не видит.", fix: "Проверьте счетчик в кабинете Метрики." },
];
/** Второй демо-ключ: отчет, по которому контакт уже оставлен, поэтому открыт полностью. */
export const MOCK_AUDIT_KEY_FULL = "demo-audit-full-000000000000000000000000000";
function mockAuditReport(unlocked: boolean): AuditReportDetail {
  const totals = { checks: 4, ok: 1, problems: 2, no_data: 1 };
  const teaser = AUDIT_CHECKS.slice(0, 3).map(({ detail: _d, fix: _f, ...c }) => c);
  return {
    id: unlocked ? "r2" : "r1", domain: "ventprom.example", domain_display: "ventprom.example", status: "done", site_status: "ok",
    created_at: "2026-12-10T09:00:00Z", checked_at: "2026-12-10T09:00:20Z", claimed_at: null, error: null,
    locked: !unlocked, lead: { open: true },
    summary: {
      scores: { seo: { value: 72, basis: "site+pages", explain: ["Проверок сайта с данными: 3 из 4, проблем: 2 (снижение на 21)", "Проверено страниц: 30, видов проблем на страницах: 2 (снижение на 7, не больше 40)", "Проверки без данных в оценку не входят"] }, geo: { value: null, basis: null, explain: ["Нет данных: проверок GEO с данными меньше трех"] } },
      counts: { errors: 3, warnings: 2, info: 0 },
      top_problems: [{ id: "robots", title: "robots.txt", severity: "error" }, { id: "sitemap", title: "Карта сайта", severity: "warning" }],
      note: "Оценка Echo AI по перечню проверок, не оценка Google или Яндекса и не прогноз позиций в поиске",
      final: true,
    },
    pages: {
      status: "ok", reason: null, stop: null, scope: unlocked ? "all" : "first_10", checked: unlocked ? 30 : 10, total: 30, partial: false,
      issues: unlocked
        ? [{ id: "no_title", title: "Нет title", severity: "error", count: 3, of: 30, pages: ["/catalog/", "/about/", "/contacts/"], fix: "Добавьте тег title длиной 30-60 знаков." }, { id: "no_alt", title: "У картинок нет alt", severity: "warning", count: 12, of: 30, pages: ["/catalog/"], fix: "Опишите картинки в атрибуте alt." }]
        : [{ id: "no_title", title: "Нет title", severity: "error", count: 1, of: 10 }],
    },
    progress: null,
    preview: unlocked ? null : { checks: teaser, totals: { ...totals, shown: 3, hidden: 1 } },
    full: unlocked ? { checks: AUDIT_CHECKS, pending: [], totals } : null,
  };
}
/** Карточка статьи для демо (GET /api/articles/{id}/card). Числа демонстрационные: в боевой сборке mock не подключается. */
function buildArticleCard(a: ArticleDetail, item: PublishedResultItem | null, scenario: string): ArticleCard {
  const published = a.status === "published" && item !== null;
  const block = (source: string, values: Record<string, number | null>, site: Record<string, number | null>, from: string, to: string): ArticleCardBlock => ({
    source, status: "ok", reason: null, from, to, fetched_at: `${to}T06:00:00Z`, stale: false, values, site,
    share: Object.fromEntries(Object.keys(values).map((k) => [k, values[k] !== null && site[k] ? Math.round(((values[k] as number) * 1000) / (site[k] as number)) / 10 : null])), last_error: null,
  });
  const day = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString().slice(0, 10);
  const noData = (reason: string) => ({ status: "no_data" as const, reason });
  const periods: ArticleCard["periods"] = {};
  if (published && item) {
    const days: Record<"28" | "90", number> = { "28": 28, "90": 90 };
    for (const p of ["28", "90"] as const) {
      const from = day(days[p] + 4), to = day(5);
      const late = item.published_on > to;
      periods[p] = {
        period: p, from, to, reason: null,
        google: late ? noData("published_after_period") : block("Google Search Console", { impressions: p === "28" ? 640 : 1810, clicks: p === "28" ? 31 : 96 }, { impressions: 9800, clicks: 410 }, from, to),
        metrika: late ? noData("published_after_period") : { ...block("Яндекс Метрика", { visits: p === "28" ? 22 : 70, leads: scenario === "connected" ? null : 2 }, { visits: 380, leads: null }, from, to), ...(scenario === "connected" ? { leads_reason: "not_chosen" as const } : {}) },
      };
    }
    periods.start = { period: "start", from: day(60), to: day(5), reason: null, google: noData("start_unknown"), metrika: noData("start_unknown") };
  }
  const history: ArticleCard["history"] = [{ at: `${a.updated_at.slice(0, 10)}T09:00:00Z`, kind: "article_imported", by: "echo", text: "Статья подготовлена" }];
  if (a.status === "approved" || published) history.unshift({ at: `${a.updated_at.slice(0, 10)}T12:00:00Z`, kind: "article_approved", by: "client", text: "Статья утверждена" });
  if (published && item) history.unshift({ at: `${item.published_on}T09:00:00Z`, kind: "published", by: "echo", text: "Вышла: Сайт" });
  const age = item?.age_days ?? null;
  const status = a.status === "withdrawn" ? "out_of_scope" : age === null || age < 28 ? "observe" : "no_data";
  const reason = a.status === "withdrawn" ? { code: "withdrawn", text: "статья снята с публикации" } : age === null ? { code: "age_unknown", text: "дата выхода статьи неизвестна или неверна" } : age < 28 ? { code: "too_young", text: "статья младше 28 дней: рано судить" } : { code: "not_collected", text: "источник еще не собирается" };
  return {
    article_id: a.id, title: a.title, status: a.status, withdrawn: a.status === "withdrawn",
    published: published && item ? [{ channel: "site", title: "Сайт", url: item.url, published_at: `${item.published_on}T09:00:00Z`, status: "published" }] : [],
    published_on: item?.published_on ?? null, age_days: age, url: published && item ? item.url : null,
    results: { google: "ok", yandex: "ok", min_age_days: 14, reason: published ? (item ? null : "not_in_collection") : "not_published", item: published ? item : null },
    periods, history,
    recommendation: { inputs: "age_only", rules_version: 1, status, status_text: { out_of_scope: "Вне охвата", observe: "Наблюдение продолжается", no_data: "Нет данных" }[status], reason, action: null, competing: null, limitations: [] },
    optimizations: { status: "none_recorded", items: [] },
    reading: { status: "not_collected" },
  };
}

/** Чтение статьи для демо (GET /api/articles/{id}/reading): три закрытые недели, числа демонстрационные. */
function buildArticleReading(a: ArticleDetail, item: PublishedResultItem | null, scenario: string): ArticleReading {
  const base = { publication_id: `pub-${a.id}`, title: a.title, source: "Яндекс Метрика, контентная аналитика", boundary_confirmed: false, min_base: 30 };
  const emptyWindow: ArticleReading["window"] = { series: null, weeks_total: 0, weeks_with_data: 0, weeks_without_rows: 0, complete: false, views: null, full_scroll: null, full_read: null, seconds: null, shares: null, other_series: [] };
  if (a.status !== "published" || !item) return { ...base, url: null, published_on: null, status: "no_data", reason: "not_published", weeks: [], window: emptyWindow, goals: null };
  if (scenario === "fresh" || scenario === "empty" || scenario === "failing") return { ...base, url: item.url, published_on: item.published_on, status: "no_data", reason: "not_collected_yet", weeks: [], window: emptyWindow, goals: null };
  const monday = (n: number) => {
    const d = new Date(Date.now() - 3 * 86_400_000);
    d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7) - 7 * n);
    return d.toISOString().slice(0, 10);
  };
  const plus = (iso: string, n: number) => new Date(Date.parse(iso) + n * 86_400_000).toISOString().slice(0, 10);
  const share = (key: string, part: number, whole: number, text: string, basis: string) => ({ key, percent: Math.round((part * 1000) / whole) / 10, label: text.replace("%s", String(Math.round((part * 1000) / whole) / 10).replace(".", ",")), basis, base: whole, reason: null });
  const shares = (v: number, sc: number, rd: number, sec: number): ReadingShares => ({
    scrolled_of_views: share("scrolled_of_views", sc, v, "Долистали до конца %s% от всех просмотров", "от всех просмотров"),
    read_of_scrolled: share("read_of_scrolled", rd, sc, "Дочитали %s% из долиставших до конца", "из долиставших до конца"),
    read_of_views: share("read_of_views", rd, v, "Дочитали %s% от всех просмотров", "от всех просмотров"),
    seconds_per_view: { key: "seconds_per_view", value: Math.round((sec * 10) / v) / 10, base: v, reason: null, label: `${Math.round((sec * 10) / v) / 10} с активности на просмотр`.replace(".", ","), basis: "сумма секунд активности, деленная на число просмотров; это не среднее время Метрики" },
  });
  const data = [{ v: 64, sc: 26, rd: 11, sec: 4900, u: 52, mv: 9 }, { v: 88, sc: 33, rd: 15, sec: 7100, u: 70, mv: 14 }];
  const weeks: ReadingWeek[] = data.map((d, i) => {
    const start = monday(data.length - i);
    return { week_start: start, week_end: plus(start, 6), state: "ok", first_week: i === 0, markup: "echo_v2", tz: "Europe/Moscow", error: null, views: d.v, full_scroll: d.sc, full_read: d.rd, seconds: d.sec, users: d.u, recirculated: d.mv, time_state: "ok", recirc_state: "ok", shares: shares(d.v, d.sc, d.rd, d.sec), recirculation: share("recirculated_of_users", d.mv, d.u, "Перешли к другим материалам %s% читателей статьи", "от посетителей этой статьи за неделю") };
  });
  const v = data.reduce((x, d) => x + d.v, 0), sc = data.reduce((x, d) => x + d.sc, 0), rd = data.reduce((x, d) => x + d.rd, 0), sec = data.reduce((x, d) => x + d.sec, 0);
  return {
    ...base, url: item.url, published_on: item.published_on, status: "ok", reason: null, weeks,
    window: { series: { markup: "echo_v2", tz: "Europe/Moscow", from: weeks[0].week_start, to: weeks[weeks.length - 1].week_end }, weeks_total: weeks.length, weeks_with_data: weeks.length, weeks_without_rows: 0, complete: true, views: v, full_scroll: sc, full_read: rd, seconds: sec, shares: shares(v, sc, rd, sec), other_series: [] },
    goals: null,
  };
}

const auditSummary = ({ error: _e, full, preview, summary, pages: _pg, progress: _pr, locked: _l, lead: _ld, poll_after_ms: _p, ...s }: AuditReportDetail): AuditReportSummary => ({ ...s, totals: (full ?? preview)?.totals ?? null, scores: summary?.scores ?? null });

function notifyChatsInitial(scenario: MockScenario): NotifyChat[] {
  if (scenario === "fresh" || scenario === "empty") return [];
  return [
    {
      id: "n1",
      chat_type: "supergroup",
      title: "ВентПром: маркетинг",
      status: "active",
      status_reason: null,
      needs_relink: false,
      frequency: "daily1",
      kinds: ["published", "awaiting"],
      consent_at: NOW,
      paused: false,
      linked_at: NOW,
      last_sent_at: "2026-12-08T07:00:00Z",
    },
  ];
}
const NOTIFY_KINDS: NotifyKind[] = ["published", "awaiting", "connections", "weekly_report", "monthly_report"];
const NOTIFY_FREQS: NotifyFrequency[] = ["daily1", "daily2", "daily3", "weekly"];
const TG_TOKEN_RE = /^\d{5,}:[A-Za-z0-9_-]{30,}$/;

/** Как у сервера (site_health.ENGINE_TEXT). */
const ENGINE_TEXT: Record<string, string> = { wordpress: "WordPress", tilda: "Tilda", bitrix: "Битрикс", unknown: "Не определился" };

/** Как у сервера (site_health._probe_source): совпадает ли счетчик в коде главной с выбранным в кабинете. */
function metrikaInCode(probe: SiteProbe, site: Site): string | null {
  const kind = probe.counters.status;
  if (kind === "found") {
    const ids = probe.counters.ids ?? [];
    const chosen = site.metrika_counter_id ? String(site.metrika_counter_id) : null;
    return chosen && ids.includes(chosen) ? "Счетчик в коде главной совпадает с выбранным" : chosen ? "В коде главной другой счетчик" : "Счетчик найден, в кабинете не выбран";
  }
  if (kind === "not_in_html") return "В коде главной не найден (скрипты и теги-менеджеры не читались)";
  if (kind === "not_determined") return "Определить не удалось (тег-менеджер или страница прочитана не полностью)";
  return null;
}

/** Демо здоровья сайта: все числа вымышленные. Показывает разные статусы, чтобы проверить экран. */
function healthFor(scenario: MockScenario, site: Site | null, probe: SiteProbe | null, state_conn: Connection["status"], googleConn: Connection | null = null): SiteHealth {
  const item = (key: string, label: string, value: number | null, unit = "", text: string | null = null) => ({ key, label, value, text, unit });
  const src = (key: string, title: string, origin: string, status: SiteHealth["sources"][number]["status"], over: Partial<SiteHealth["sources"][number]> = {}) => ({
    key, title, origin, status, reason: null, note: null, observed_at: null, period: null, items: [], ...over,
  });
  const gen = new Date().toISOString();
  if (!site) {
    const miss = (key: string, title: string, origin: string) => src(key, title, origin, "no_data", { reason: "site_missing" });
    return {
      generated_at: gen,
      site: null,
      sources: [
        miss("probe", "Проверка сайта", "Проба Echo AI"),
        // как у сервера: подключение показывается независимо от сайта, ежедневной проверки еще не было
        src("connection", "Подключение Яндекса", "Echo AI", "no_data", { reason: "not_checked_yet", items: [{ key: "access", label: "Доступ к Метрике и Вебмастеру", value: null, text: "Подключено", unit: "" }] }),
        miss("webmaster", "Права на сайт в Вебмастере", "Яндекс Вебмастер"),
        miss("indexing", "Индексация статей", "Яндекс Вебмастер"),
        miss("search", "Показы и клики в Яндексе", "Яндекс Вебмастер"),
        miss("goals", "Цели и визиты", "Яндекс Метрика"),
        miss("google_search", "Показы и клики в Google", "Google Search Console"),
        miss("google_genai", "Показы и клики в генеративном поиске Google", "Google Search Console, генеративный поиск"),
        miss("google_traffic", "Визиты по данным Google Analytics 4", "Google Analytics 4"),
        miss("speed", "Скорость главной страницы", "Google PageSpeed Insights"),
      ],
    };
  }
  const expired = scenario === "expired";
  const revoked = state_conn === "revoked";
  // как у сервера: доступ отозван, числа Яндекса не показываются (ни Вебмастер, ни Метрика), скорость от Яндекса не зависит
  const gone = (key: string, title: string, origin: string) => src(key, title, origin, "not_connected");
  const period = { from: "2026-11-05T00:00:00Z", to: "2026-12-03T00:00:00Z" };
  // Google как у сервера (site_health._google_gate): отдельные источники, нет подключения, права или выбора это «нет данных»
  const googleSrc = (key: string, title: string, origin: string, scope: string, selected: string | null | undefined, notSelected: string, items: ReturnType<typeof item>[], note: string | null = null) => {
    if (!googleConn || googleConn.status === "revoked" || googleConn.status === "not_connected") return src(key, title, origin, "no_data", { reason: "google_not_connected" });
    if (googleConn.status === "action_required") return src(key, title, origin, "action_required", { reason: `google_${googleConn.reason ?? "unknown"}`, observed_at: googleConn.checked_at ?? null });
    if (!googleConn.scopes.includes(scope)) return src(key, title, origin, "no_data", { reason: "google_scope_not_granted" });
    if (!selected) return src(key, title, origin, "no_data", { reason: notSelected });
    return src(key, title, origin, "ok", { observed_at: "2026-12-14T03:00:00Z", period: { from: "2026-11-16T00:00:00Z", to: "2026-12-11T00:00:00Z" }, items, note });
  };
  return {
    generated_at: gen,
    site: site.url,
    sources: [
      probe
        ? src("probe", "Проверка сайта", "Проба Echo AI", probe.status === "ok" ? "ok" : "no_data", {
            observed_at: probe.checked_at,
            reason: probe.status === "ok" ? null : "site_unreachable",
            note: probe.reason,
            items: probe.status !== "ok" ? [] : [
              item("engine", "Платформа сайта", null, "", probe.engine ? ENGINE_TEXT[probe.engine] ?? null : null),
              item("metrika_in_code", "Метрика в коде главной", null, "", metrikaInCode(probe, site)),
            ],
          })
        : src("probe", "Проверка сайта", "Проба Echo AI", "no_data", { reason: "not_checked_yet" }),
      revoked
        ? gone("connection", "Подключение Яндекса", "Echo AI")
        : expired
        ? src("connection", "Подключение Яндекса", "Echo AI", "action_required", { reason: "refresh_rejected", observed_at: NOW })
        : src("connection", "Подключение Яндекса", "Echo AI", "ok", { observed_at: NOW, items: [{ key: "access", label: "Доступ к Метрике и Вебмастеру", value: null, text: "Подключено", unit: "" }] }),
      revoked
        ? gone("webmaster", "Права на сайт в Вебмастере", "Яндекс Вебмастер")
        : src("webmaster", "Права на сайт в Вебмастере", "Яндекс Вебмастер", "ok", { observed_at: NOW, items: [{ key: "verified", label: "Права на сайт", value: null, text: "Подтверждены", unit: "" }] }),
      revoked
        ? gone("indexing", "Индексация статей", "Яндекс Вебмастер")
        : src("indexing", "Индексация статей", "Яндекс Вебмастер", expired ? "action_required" : "stale", {
        reason: expired ? "refresh_rejected" : null,
        observed_at: "2026-12-01T03:00:00Z",
        items: [item("articles_published", "Статей опубликовано", 10, "шт."), item("articles_in_search", "Из них в поиске", 7, "шт."), item("articles_not_in_search_14d", "Не в поиске дольше 14 дней", 2, "шт."), item("pages_in_search", "Страниц сайта в поиске", null, "шт.")],
      }),
      revoked
        ? gone("search", "Показы и клики в Яндексе", "Яндекс Вебмастер")
        : src("search", "Показы и клики в Яндексе", "Яндекс Вебмастер", expired ? "action_required" : "ok", {
        reason: expired ? "refresh_rejected" : null,
        observed_at: "2026-12-04T03:00:00Z",
        period,
        items: [item("impressions", "Показы", 1200, "шт."), item("clicks", "Клики", 34, "шт."), item("avg_position", "Средняя позиция по данным Вебмастера", 12.4)],
      }),
      revoked
        ? gone("goals", "Цели и визиты", "Яндекс Метрика")
        : src("goals", "Цели и визиты", "Яндекс Метрика", "error", {
            reason: "yandex_unavailable",
            observed_at: "2026-12-02T03:00:00Z",
            period,
            items: [
              item("visits_no_robots", "Визиты на сайт без роботов (все источники трафика)", 462, "шт."),
              item("visits", "Все визиты на сайт без фильтра роботов (все источники трафика)", 480, "шт."),
              (site.lead_goal_ids ?? []).length > 0 ? item("leads", "Заявки (достижения целей, отмеченных заявками)", 9, "шт.") : { ...item("leads", "Заявки (достижения целей, отмеченных заявками)", null, "шт."), text: "Цели заявок не выбраны" },
            ],
          }),
      googleSrc("google_search", "Показы и клики в Google", "Google Search Console", GSC_SCOPE, site.gsc_site_url, "gsc_not_selected", [
        item("impressions", "Показы", 2300, "шт."), item("clicks", "Клики", 61, "шт."), item("ctr", "CTR (доля кликов от показов)", 2.65, "%"), item("avg_position", "Средняя позиция по данным Search Console", 14.2),
      ]),
      // как у сервера: отдельный замер, без средней позиции, с общими показателями Google не складывается
      googleSrc("google_genai", "Показы и клики в генеративном поиске Google", "Google Search Console, генеративный поиск", GSC_SCOPE, site.gsc_site_url, "gsc_not_selected", [
        item("impressions", "Показы в генеративном поиске", 180, "шт."), item("clicks", "Клики из генеративного поиска", 5, "шт."), item("ctr", "CTR (доля кликов от показов)", 2.78, "%"),
      ], "Отдельный замер генеративного поиска Google: с показами и кликами поиска выше он не складывается. Средней позиции и разреза по запросам Google в этом режиме не дает."),
      googleSrc("google_traffic", "Визиты по данным Google Analytics 4", "Google Analytics 4", GA4_SCOPE, site.ga4_property_id, "ga4_not_selected", [
        item("sessions", "Сеансы (визиты) на сайт, все источники", 410, "шт."), item("users", "Пользователи", 352, "шт."),
      ]),
      src("speed", "Скорость главной страницы", "Google PageSpeed Insights", "no_data", { reason: "not_collected_yet" }),
    ],
  };
}

/** Демо-план: придуманные примеры, чтобы показать вид экрана. Реальный план строит сервер по сайту клиента. */
function demoPlan(url: string): OptimizationPlan {
  const src = { name: "Обход сайта Echo AI", kind: "crawl", checked_at: NOW };
  const fixBy = (r: ("client" | "developer" | "hosting")[]) => r;
  return {
    status: "ok",
    reason: null,
    site_url: url,
    engine: "wordpress",
    checked_at: NOW,
    built_at: NOW,
    crawl: { checked: 24, found: 24, stop: null, partial: false, skipped_by_robots: 0 },
    items: [
      {
        id: "broken_links",
        group: "links",
        kind: "problem",
        priority: "high",
        title: "Внутренние ссылки ведут на несуществующие страницы",
        what: "Внутренние ссылки ведут на несуществующие страницы: 1 из 23 адресов, на которые ведут ссылки. Внешние ссылки не проверяются",
        where: ["/uslugi/staraya-stranitsa (страницы нет, код 404), ссылки с /, /uslugi"],
        count: 1,
        of: 23,
        why: "Ссылки на несуществующие страницы ведут посетителей и роботов в тупик.",
        fix: "Исправить ссылку или вернуть страницу; с удаленной страницы поставить постоянную переадресацию (301) на близкую.",
        fix_by: fixBy(["client"]),
        adapter: { fits: false, available: false, note: null },
        source: src,
      },
      {
        id: "title_duplicate",
        group: "metadata",
        kind: "problem",
        priority: "medium",
        title: "Одинаковые заголовки (title) у разных страниц",
        what: "Одинаковые заголовки (title) у разных страниц: 3 из 24 страниц",
        where: ["/uslugi/montazh", "/uslugi/obsluzhivanie", "/uslugi/proektirovanie"],
        count: 3,
        of: 24,
        why: "Одинаковые заголовки у разных страниц мешают поиску отличить их друг от друга и людям выбрать нужную.",
        fix: "Сделать заголовок каждой страницы уникальным: поиск не отличает такие страницы друг от друга.",
        fix_by: fixBy(["client"]),
        adapter: { fits: true, available: false, note: "Безопасная правка через адаптер движка (Issue #365) еще не включена. После включения она сможет менять только материалы, опубликованные нами, и только по вашему разрешению; остальное исправляете вы или разработчик сайта." },
        source: src,
      },
      {
        id: "structured_org",
        group: "structured_data",
        kind: "recommendation",
        priority: "low",
        title: "На главной нет разметки организации (рекомендация)",
        what: "На главной: разметки нет",
        where: ["/"],
        count: 1,
        of: 1,
        why: "Разметка Organization или LocalBusiness сообщает роботам название, адрес и контакты компании. Это рекомендация, а не ошибка.",
        fix: "Добавить на главную JSON-LD с типом Organization или LocalBusiness: название, адрес, телефон, ссылки на профили.",
        fix_by: fixBy(["developer", "client"]),
        adapter: { fits: true, available: false, note: null },
        source: src,
      },
    ],
    coverage: [
      { id: "robots", title: "Сайт открыт для поисковых роботов (robots.txt)", group: "indexing", status: "ok", reason: null, source: src },
      { id: "sitemap", title: "Карта сайта (sitemap)", group: "indexing", status: "ok", reason: null, source: src },
      { id: "orphans", title: "Страницы без входящих ссылок с других страниц сайта", group: "links", status: "ok", reason: null, source: src },
      { id: "speed_pagespeed", title: "Низкая скорость по замеру PageSpeed Insights", group: "speed", status: "no_data", reason: "источник не подключен или данных пока нет", source: null },
    ],
    totals: { items: 3, high: 1, medium: 1, low: 1, checks: 4, ok: 3, no_data: 1 },
    groups: { indexing: "Индексация", metadata: "Заголовки и описания", structured_data: "Разметка для поиска", links: "Внутренние ссылки", speed: "Скорость", duplicates: "Дубли адресов", data: "Данные источников" },
    note: "План составлен по тому, что робот Echo AI увидел на сайте за один обход с нашего сервера. Сайт только читается, ничего на нем не меняется. План не обещает ни позиций, ни трафика, ни попадания в ответы нейросетей.",
  };
}

/** Демо-стратегия (Issue #452): в памяти, как доступ WordPress; темы набора заданы заранее, сборка считает только отклонения. */
let strategyDemo: { auto: boolean; version: number; approvedVersion: number | null; vetoes: Record<string, string>; builtVetoes: string; notes: Record<string, string> } = {
  auto: true,
  version: 0,
  approvedVersion: null,
  vetoes: {},
  builtVetoes: "",
  notes: {},
};

// демо: выдуманные запросы, не данные клиента (Issue #679)
const demoWebmasterQueries: AdminWebmasterQueries = {
  sent: { count: 12, at: "2026-12-16T06:10:00Z" },
  status: "ok",
  reason: null,
  reason_text: null,
  period_from: "2026-11-16",
  period_to: "2026-12-13",
  fetched_at: "2026-12-16T05:10:00Z",
  stale: false,
  total: 3,
  dropped_pii: 0,
  enabled: true,
  rows: [
    { query: "кухонный уголок", shows: 320, clicks: 14, position: 6.2 },
    { query: "шкаф купе на заказ", shows: 110, clicks: null, position: 9.4 },
    { query: "диван раскладной", shows: 40, clicks: 1, position: 12.1 },
  ],
  candidates: {
    status: "ok",
    reason: null,
    reason_text: null,
    fetched_at: "2026-12-16T05:10:00Z",
    min_shows: 20,
    max_words: 3,
    per_band: 3,
    total: 10,
    bands: [
      { band: "top3", from: 4, to: 6, text: "рядом с первой тройкой" },
      { band: "page1", from: 11, to: 20, text: "рядом с первой страницей" },
    ],
    items: [
      { query: "кухонный уголок", band: "top3", shows: 320, clicks: 14, queries: 1, position: 6.2 },
      { query: "диван раскладной", band: "page1", shows: 40, clicks: 1, queries: 1, position: 12.1 },
    ],
  },
};

let demoAdminStrategy: AdminStrategyTopics = {
  site: "https://ventprom.example",
  topic_set: null,
  month_articles: null,
  month_articles_source: "none",
  month_tariff: null,
  month_override: null,
  brief_sha: "d".repeat(64),
  review: {
    version: 1,
    stale: [],
    pages: { complete: false, total: 431, read: 100, unreadable: 0, pending: 331, sitemap_state: "complete", running: false },
    topics: [
      {
        key: "чистк дымоход",
        query: "чистка дымохода",
        cluster: "Обслуживание",
        decision: "check",
        rule_decision: "check",
        decision_reason: "список страниц сайта неполный (прочитано 100 из 431 адресов карты сайта и ссылок, еще не прочитаны 331: их прочитает следующий запуск плана оптимизации): своей страницы среди прочитанных нет, но она может быть среди остальных",
        nearest: null,
        review: null,
      },
    ],
  },
  steps: [],
  current: null,
  plan_topics: [{ key: "kuhonnyj-ugolok", query: "кухонный уголок", ymyl: "нет", ymyl_source: "default" }],
};

/** Шаги экрана «Стратегия» в демо (PR #833): тот же порядок и смысл, что у сервера (strategy_steps.py), проще расчет. */
function withDemoSteps(v: AdminStrategyTopics): AdminStrategyTopics {
  const left = v.review.topics.filter((t) => t.rule_decision === "check" && !t.review).length;
  const raw: Omit<AdminStrategyStep, "state">[] = [
    v.month_articles_source === "none"
      ? { key: "tariff", title: "Тариф и объем", done: false, who: "admin", text: "Нет тарифа: план не строится. Назначьте его в «Действиях» карточки клиента.", action: "month_override", at: null }
      : { key: "tariff", title: "Тариф и объем", done: true, who: null, text: `${v.month_articles} статей в месяц.`, action: "month_override", at: null },
    { key: "brief", title: "Сведения о компании", done: true, who: null, text: "Сведения о компании подтверждены.", action: null, at: null },
    { key: "site", title: "Анализ сайта", done: true, who: null, text: "Список страниц сайта собран.", action: null, at: null },
    v.topic_set
      ? { key: "topics", title: "Набор тем", done: true, who: null, text: "Набор тем загружен.", action: null, at: v.topic_set.imported_at }
      : { key: "topics", title: "Набор тем", done: false, who: "admin", text: "Набора тем нет: его готовит исполнитель по брифу и страницам сайта.", action: "topics_input", at: null },
    left
      ? { key: "review", title: "Темы «нужна проверка»", done: false, who: "admin", text: `Тем без решения: ${left}. Решите по каждой ниже.`, action: "review", at: null }
      : { key: "review", title: "Темы «нужна проверка»", done: true, who: null, text: "По всем темам «нужна проверка» есть решение.", action: null, at: null },
    { key: "plan", title: "План месяца согласован", done: true, who: null, text: "План версии 1 согласован.", action: null, at: null },
    { key: "ymyl", title: "Передача плана в генерацию", done: true, who: null, text: "Темы готовы к передаче в генерацию.", action: null, at: null },
  ];
  const current = raw.find((x) => !x.done)?.key ?? null;
  return { ...v, current, steps: raw.map((x) => ({ ...x, state: x.done ? "done" : x.key === current ? "current" : "pending" })) };
}

function demoTopics(): StrategyTopic[] {
  const base = (over: Partial<StrategyTopic>): StrategyTopic => ({
    key: "",
    cluster: "Вентиляция складов",
    query: "",
    intent: "обучение",
    intent_text: "Узнать или научиться",
    asset: null,
    reason_external: null,
    demand: null,
    nearest: null,
    decision: "new",
    decision_reason: "своей страницы под этот запрос не нашли",
    priority: "medium",
    reasons: ["спрос: нет данных", "намерение: узнать или научиться", "связана с услугами из анкеты"],
    vetoed_now: null,
    page_check: "ok",
    pages_checked: 24,
    ...over,
  });
  return [
    base({ key: "вентиляц расчет склад", query: "расчет вентиляции склада", intent: "сравнение", intent_text: "Сравнить и выбрать", asset: "калькулятор воздухообмена", priority: "high",
      demand: { count: 880, month: "2026-11", region: "Челябинск", checked_at: "2026-12-09", source: "wordstat", phrase: "расчет вентиляции склада" },
      reasons: ["спрос 880 в месяц (Яндекс Вордстат, 2026-11, Челябинск, снято 2026-12-09)", "намерение: сравнить и выбрать", "связана с услугами из анкеты"] }),
    base({ key: "обслуживан приточн установк", query: "обслуживание приточной установки", asset: "чек-лист сезонного обслуживания" }),
    base({ key: "монтаж приточн вентиляц", query: "монтаж приточной вентиляции", intent: "покупка", intent_text: "Купить или заказать", asset: "таблица сроков монтажа", decision: "update",
      decision_reason: "есть своя страница под этот запрос: обновить ее, а не делать новую", nearest: { url: "https://ventprom.example/montazh", slug: null, title: "Монтаж вентиляции", kind: "page" } }),
    base({ key: "вентиляц цех", query: "вентиляция цеха", decision: "refuse", decision_reason: "не будем писать: пока нечем сделать статью полезнее других (нет таблицы, расчета или образца)", priority: "low" }),
  ];
}

/** Статьи демо по темам плана (?mock_plan=1): план уже собран и согласован. Без параметра статей по нему еще нет. */
const DEMO_PLAN_ARTICLES: Record<string, string> = { "вентиляц расчет склад": "a1", "обслуживан приточн установк": "a6" };

/** Демо плана месяца: даты не раньше чем через 7 дней, по одной в 7 дней (4 статьи в месяц); резерва нет. */
function demoPlanView(keys: string[], approved: boolean, card: (key: string) => Partial<StrategyPlanItem>): StrategyPlanView {
  const first = new Date(Date.now() + 7 * 86400000);
  const day = (i: number) => new Date(first.getTime() + i * 7 * 86400000).toISOString().slice(0, 10);
  return {
    schedule: { status: "ok", reason: null, basis: approved ? "approved" : "preview", from: day(0), per_month: 4, window_days: 31, lead_days: 7 },
    items: keys.map((key, i) => ({ key, stage: approved ? "queued" : "topic", date: day(i), date_kind: "plan", late: false, article_id: null, url: null, ...(approved ? card(key) : {}) })),
    reserve: [],
    swap: false,
  };
}

function demoStrategy(site: string | null, card: (key: string) => Partial<StrategyPlanItem>): StrategyState {
  const d = strategyDemo;
  const vetoes = Object.entries(d.vetoes).map(([key, reason]) => ({ key, query: demoTopics().find((t) => t.key === key)?.query ?? key, reason: reason || null, rejected_at: NOW }));
  if (!site || d.version === 0) {
    return { site, auto_approve: d.auto, strategy: null, versions: [], topic_set: site ? { source: "manual", count: 4, imported_at: NOW } : null, vetoes, stale: [], builds_left: 30, demand_shown: true };
  }
  const topics = demoTopics().map((t) => ({ ...t, vetoed_now: t.key in d.vetoes ? { reason: d.vetoes[t.key] || null, at: NOW } : null, note: t.key in d.notes ? { text: d.notes[t.key], at: NOW } : null }));
  const built = JSON.parse(d.builtVetoes || "{}") as Record<string, string>;
  const admitted = topics.filter((t) => (t.decision === "new" || t.decision === "update") && !(t.key in built));
  const versions = Array.from({ length: d.version }, (_, i) => ({ version: d.version - i, built_at: NOW, approved_at: d.approvedVersion === d.version - i ? NOW : null }));
  return {
    site,
    auto_approve: d.auto,
    strategy: {
      version: d.version,
      built_at: NOW,
      plan_sha: `demo-${d.version}`,
      approved: d.approvedVersion === d.version,
      approved_at: d.approvedVersion === d.version ? NOW : null,
      generation: d.approvedVersion === d.version ? { state: "waiting", handed_at: null } : null,
      plan: demoPlanView(admitted.map((t) => t.key), d.approvedVersion === d.version, card),
      result: {
        built_at: NOW,
        site_url: site,
        goals: {
          goal: { label: "Цель продвижения", value: null, reason: "в анкете не заполнено" },
          services: { label: "Услуги и товары", value: "Монтаж и обслуживание приточной вентиляции", reason: null },
          regions: { label: "Регионы", value: "Челябинск, Екатеринбург", reason: null },
        },
        state: [
          { key: "search", title: "Показы и клики в Яндексе", origin: "Яндекс Вебмастер", status: "no_data", reason: "not_collected_yet", observed_at: null, items: [] },
          { key: "goals", title: "Цели и визиты", origin: "Яндекс Метрика", status: "no_data", reason: "not_collected_yet", observed_at: null, items: [] },
          { key: "gsc", title: "Показы и клики в Google", origin: "Google", status: "not_connected", reason: null, observed_at: null, items: [] },
        ],
        site_actions: { status: "ok", reason: null, built_at: NOW, items: [{ id: "broken_links", title: "Внутренние ссылки ведут на несуществующие страницы", priority: "high", count: 1, of: 23 }] },
        pages: { status: "ok", checked: 24, index: null },
        clusters: [{ name: "Вентиляция складов", priority: "high", topics: topics.map((t) => t.key), admitted: admitted.length, reason: `допущено тем: ${admitted.length} из ${topics.length}` }],
        topics,
        month_plan: admitted.length
          ? { status: "ok", reason: null, month_articles: 4, topics: admitted.map((t) => t.key) }
          : { status: "no_data", reason: "нет допущенных тем", month_articles: 4, topics: [] },
        topic_set: { source: "manual", generator: "сотрудник Echo AI", imported_at: NOW, count: 4, brief_match: true },
        note: "Стратегия собрана правилами из анкеты, данных подключенных сервисов, плана оптимизации и набора тем. Она не обещает ни позиций, ни трафика, ни попадания в ответы нейросетей. Где данных нет, так и написано.",
      },
    },
    versions,
    topic_set: { source: "manual", count: 4, imported_at: NOW },
    vetoes,
    stale: JSON.stringify(d.vetoes) !== d.builtVetoes ? ["vetoes_changed"] : [],
    builds_left: 30 - d.version,
    demand_shown: true,
  };
}

function initial(scenario: MockScenario): State {
  const connected = scenario === "connected" || scenario === "admin" || scenario === "staff" || scenario === "member" || scenario === "expired";
  return {
    signedIn: false,
    google: null,
    googleMode: "on",
    probe: null,
    plan: null,
    scenario,
    connection:
      scenario === "expired"
        ? { provider: "yandex", status: "action_required", scopes, updated_at: NOW, reason: "refresh_rejected", checked_at: NOW }
        : { provider: "yandex", status: "connected", scopes, updated_at: NOW },
    site: connected ? { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "10000001", webmaster_host_id: "https:ventprom.example:443" } : null,
    brief: connected
      ? { data: { company: "ВентПром, вентиляция для складов и цехов", services: "Монтаж и обслуживание приточной вентиляции", regions: "Челябинск, Екатеринбург" }, updated_at: NOW }
      : { data: {}, updated_at: null },
    articles: articles(),
    manual: {},
    audit: [],
    aiKeys: scenario === "admin" || scenario === "staff" ? aiKeysInitial() : [],
    reauth: false,
    account: { email: null, yandexLinked: true },
    pendingEmail: null,
    admins: adminsInitial(),
    invites: invitesInitial(),
    signup: signupInitial(),
    notifyBot: { bot: "@echo_demo_bot", key_hint: "…a1b2", status: "ok", updated_at: NOW },
    notifyChats: notifyChatsInitial(scenario),
    notifyPending: null,
    extraProjects: [],
    currentProject: MAIN_ID,
  };
}

function discoverFor(s: MockScenario, site: Site | null): DiscoverResponse {
  if (s === "empty") return { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } };
  // fits и selected как на сервере (Issue #494): подходит ресурс, чей адрес совпадает с адресом сайта клиента.
  const wanted = site ? googleHost(site.url) : "";
  const fits = (url: string) => wanted !== "" && googleHost(url) === wanted;
  const hosts = [
    { id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true },
    { id: "https:old-ventprom.example:443", url: "https://old-ventprom.example", verified: false },
  ].map((h) => ({ ...h, fits: fits(h.url), selected: site?.webmaster_host_id === h.id }));
  if (s === "failing") {
    return { metrika: { status: "error", error: "unavailable", items: [] }, webmaster: { status: "ok", items: hosts } };
  }
  const counters = [
    { id: "10000001", name: "Сайт ВентПром", site: "ventprom.example" },
    { id: "10000002", name: "Старый сайт", site: "old-ventprom.example" },
  ];
  return {
    metrika: {
      status: "ok",
      items: counters.map((c) => ({ ...c, fits: fits(c.site), in_other_project: null, selected: site?.metrika_counter_id === c.id })),
    },
    webmaster: { status: "ok", items: hosts },
  };
}

/** Возможности по выданным правам (как /api/me на сервере): ступень 2 пока всегда false. */
function googleCapabilities(g: Connection | null): GoogleCapabilities {
  const live = g !== null && (g.status === "connected" || g.status === "action_required");
  return { gsc_read: live && g.scopes.includes(GSC_SCOPE), ga4_read: live && g.scopes.includes(GA4_SCOPE), gsc_write: false, site_verify: false, ga4_edit: false };
}

const googleHost = (u: string) => u.replace(/^sc-domain:/, "").replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[/?#:].*$/, "").toLowerCase();

/** Демо-ответ Google на сайте клиента: свойство домена, адрес-префикс, неподтвержденный сайт; ресурсы GA4 с потоками и без. */
function googleDiscoverFor(g: Connection, mode: GoogleMode, site: Site | null): GoogleDiscoverResponse {
  const wanted = site ? googleHost(site.url) : "";
  const has = (scope: string) => g.scopes.includes(scope);
  // Сервер предлагает только Search Console: GA4 без выданного права отвечает not_offered (не not_granted и не ошибка), как при ECHO_GOOGLE_SCOPES=gsc.
  const ga4Off: GoogleDiscoverResponse["analytics"] = { status: "not_offered", items: [] };
  if (mode === "empty" || (mode === "add" && !site?.gsc_site_url)) {
    return { search_console: has(GSC_SCOPE) ? { status: "none", items: [] } : { status: "not_granted", items: [] }, analytics: has(GA4_SCOPE) ? { status: "none", items: [] } : { status: "not_granted", items: [] } };
  }
  const sc = (url: string, verified: boolean): GscSite => ({
    site_url: url,
    permission: verified ? "siteOwner" : "siteUnverifiedUser",
    verified,
    suggested: verified && wanted !== "" && (googleHost(url) === wanted || (url.startsWith("sc-domain:") && wanted.endsWith(`.${googleHost(url)}`))),
    fits: wanted !== "" && (googleHost(url) === wanted || (url.startsWith("sc-domain:") && wanted.endsWith(`.${googleHost(url)}`))),
    selected: site?.gsc_site_url === url,
  });
  const prop = (id: string, name: string, account: string, uri: string | null): Ga4Property => ({
    property_id: id,
    name,
    account,
    streams: uri === null ? null : uri === "" ? [] : [{ measurement_id: "G-DEMO0001", uri }],
    suggested: uri ? googleHost(uri) === wanted && wanted !== "" : false,
    // Потоки не читали: проверить нельзя (null), а не «не подходит»; веб-поток есть, но пустой: другой сайт.
    fits: uri === null ? null : uri ? googleHost(uri) === wanted && wanted !== "" : false,
    in_other_project: null,
    selected: site?.ga4_property_id === id,
  });
  const search_console: GoogleDiscoverResponse["search_console"] = !has(GSC_SCOPE)
    ? { status: "not_granted", items: [] }
    : { status: "ok", items: [sc("sc-domain:ventprom.example", true), sc("https://old-ventprom.example/", true), sc("https://unverified.example/", false)] };
  // как сервер (_search/_skipped): not_offered только без права на GA4; выданное раньше читается и при настройке `gsc`
  const analytics: GoogleDiscoverResponse["analytics"] = mode === "gsc" && !has(GA4_SCOPE)
    ? ga4Off
    : !has(GA4_SCOPE)
    ? { status: "not_granted", items: [] }
    : mode === "failing"
      ? { status: "error", error: "unavailable", items: [] }
      : {
          status: "ok",
          items: [
            prop("123456789", "ВентПром, сайт", "ВентПром", "https://ventprom.example"),
            prop("987654321", "Старый сайт", "ВентПром", "https://old-ventprom.example"),
            prop("555000111", "Ресурс без веб-потока", "Другой аккаунт", ""),
            prop("555000222", "Потоки не читали", "Другой аккаунт", null),
          ],
        };
  return { search_console, analytics };
}

/** Демо-проба по имени сайта: каждый домен показывает один из случаев мастера. Боевой сервер отвечает такой же формой. */
function probeFor(url: string): SiteProbe {
  const host = url.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[/?#].*$/, "");
  const base = { url: `https://${host}`, checked_at: "2026-12-09T10:00:00Z", reason: null };
  const ok = (engine: SiteProbe["engine"], counters: SiteProbe["counters"]): SiteProbe => ({ ...base, status: "ok", engine, counters });
  if (host === "ventprom.example") return ok("wordpress", { status: "found", ids: ["10000001"] }); // счетчик есть и на аккаунте
  if (host === "foreign.example") return ok("wordpress", { status: "found", ids: ["77777777"] }); // счетчик чужого аккаунта
  if (host === "nocounter.example") return ok("tilda", { status: "not_in_html", ids: [] }); // на сайте счетчика нет
  if (host === "unknown.example") return ok("unknown", { status: "not_in_html", ids: [] }); // движок не определился
  // сайт на Astro с блогом в разделе (как lida-ai.ru): проба узнает генератор и раздел /blog/
  if (host === "astro.example") return { ...ok("static", { status: "found", ids: ["10000001"] }), generator: "astro", blog: { status: "found", url: "https://astro.example/blog/", via: "link" } };
  if (host === "tagmanager.example") return ok("bitrix", { status: "not_determined", ids: [] }); // счетчик может быть в тег-менеджере
  // «Что мы нашли» (#496, #498): домен и блог в пробе. Хосты ниже показывают случаи экрана; у остальных демо-хостов этих полей нет (старая проба).
  const dns = foundDemo(host);
  if (dns) return { ...ok("tilda", { status: "found", ids: ["10000001"] }), ga4: { status: "not_in_html", ids: [] }, verification: { google: false, yandex: true }, ...dns };
  return { ...base, status: "no_data", reason: "Сайт не отвечает или закрыт проверкой от ботов", engine: null, counters: { status: "no_data", ids: [] } };
}

/** Демо домена и блога для экрана «Что мы нашли». Боевой сервер отвечает такой же формой (ProbeDomain, ProbeBlog). */
function foundDemo(host: string): Pick<SiteProbe, "domain" | "blog"> | null {
  const d = (provider: NonNullable<SiteProbe["domain"]>["provider"], zone: string | null, extra: Partial<NonNullable<SiteProbe["domain"]>> = {}): NonNullable<SiteProbe["domain"]> => ({
    provider, ns: [], zone, legacy: false, reason: null, domain_connect: { status: "not_found", value: null }, ...extra,
  });
  const none = { status: "none", url: null, via: null } as const;
  switch (host) {
    case "beget.example":
      return { domain: d("beget", "beget.example"), blog: none };
    case "cloudflare.example":
      return { domain: d("cloudflare", "cloudflare.example"), blog: { status: "found", url: "https://cloudflare.example/blog/", via: "link" } };
    case "timeweb.example":
      return { domain: d("timeweb", "timeweb.example"), blog: none };
    case "reghosting.example":
      return { domain: d("regru_hosting", "reghosting.example"), blog: none };
    case "selectel.example":
      return { domain: d("selectel", "selectel.example", { legacy: true }), blog: none };
    case "dnsunknown.example":
      return { domain: d("unknown", "dnsunknown.example", { ns: ["ns1.neizvestno.example"] }), blog: none };
    case "dnsnodata.example":
      return { domain: d("no_data", null, { reason: "dns_unavailable" }), blog: { status: "no_data", url: null, via: null } };
    case "client.tilda.ws":
      return { domain: d("cloudflare", "tilda.ws"), blog: none };
    default:
      return null;
  }
}

const DEMO_TODAY = "2026-12-11";
/** Демо оплат: одна действующая оплата у «ВентПром», у «Echo AI (демо)» оплат нет (состояние «нет данных»). */
function demoFinance() {
  const clients: Omit<FinClient, "payment">[] = [
    { id: "c2", name: "ВентПром (демо)", site_url: "https://ventprom.example", status: "active", status_changed_at: "2026-12-09T09:00:00Z", created_at: "2026-12-09T09:00:00Z", last_login_at: "2026-12-11T08:30:00Z" },
    { id: "c1", name: "Echo AI (демо)", site_url: "https://echo-ai.tech", status: null, status_changed_at: null, created_at: "2026-12-08T09:00:00Z", last_login_at: null },
  ];
  const payments: ClientPayment[] = [
    {
      id: "pay-1",
      client_id: "c2",
      amount_minor: 4500000,
      currency: "RUB",
      paid_on: "2026-12-01",
      period_from: "2026-12-01",
      period_to: "2027-02-28",
      product_label: "демо: продвижение",
      note: "",
      created_at: "2026-12-01T10:00:00Z",
      voided_at: null,
      void_reason: null,
      monthly: [
        { from: "2026-12-01", to: "2026-12-31", amount_minor: 1500000 },
        { from: "2027-01-01", to: "2027-01-31", amount_minor: 1500000 },
        { from: "2027-02-01", to: "2027-02-28", amount_minor: 1500000 },
      ],
      link: "none",
      transaction: null,
    },
  ];
  return { clients, payments };
}

/** ?mock_google=...: режим демо-Google и, для connected, partial и expired, готовое подключение (чтобы экран можно было открыть сразу). */
function applyMockGoogle(state: State, ask: string | null) {
  if (ask === null) return;
  const full = [GSC_SCOPE, GA4_SCOPE];
  state.googleMode = ask === "0" ? "off" : (GOOGLE_MODES as string[]).includes(ask) ? (ask as GoogleMode) : "on";
  if (ask === "connected") state.google = { provider: "google", status: "connected", scopes: full, updated_at: NOW, reason: null, checked_at: null };
  else if (ask === "partial") state.google = null; // подключение появится после «Подключить Google»
  else if (ask === "expired") state.google = { provider: "google", status: "action_required", scopes: full, updated_at: NOW, reason: "refresh_rejected", checked_at: null };
  else if (ask === "0" || ask === "1") state.google = null;
}

// Раздел «Нейросети» (Issue #610): выдуманные замеры двух систем. В боевой сборке их нет: клиенту приходят только
// настоящие замеры live с сервера.
const AI_GENERAL = [
  "Какие компании в Москве делают монтаж вентиляции под ключ?",
  "Как выбрать приточно-вытяжную установку для офиса?",
  "Сколько стоит проект вентиляции для склада?",
  "Кто обслуживает системы вентиляции в Москве?",
  "Как понять, что вентиляция в квартире работает плохо?",
  "Где заказать чистку воздуховодов в ресторане?",
  "Какая вентиляция нужна для производственного цеха?",
  "Как часто нужно обслуживать вентиляцию в офисе?",
  "Что лучше для дома: рекуператор или приточный клапан?",
  "Какие требования к вентиляции в медицинском кабинете?",
  "Как рассчитать воздухообмен для помещения?",
  "Кто делает пусконаладку вентиляции?",
  "Как снизить шум от вентиляции?",
  "Какие фильтры ставить в приточную установку?",
  "Как согласовать проект вентиляции в торговом центре?",
];
const AI_BRANDED = [
  "Что известно о компании ВентПром?",
  "ВентПром: отзывы и опыт работы",
  "Какие услуги оказывает ВентПром?",
  "ventprom.example: что это за сайт?",
  "Стоит ли заказывать вентиляцию в ВентПром?",
];
const aiKey = (kind: "g" | "b", i: number) => `${kind}${String(i + 1).padStart(2, "0")}`;
/** Демо-признаки: alice упоминает в 6 из 14 полных ответов, perplexity в 3 из 9 (малая выборка). */
function aiDemoFlag(system: string, i: number, branded: boolean) {
  if (branded) return { status: "ok" as const, mentioned: true, linked: system === "alice" ? i < 3 : i < 1 };
  const answered = system === "alice" ? i < 14 : i < 9;
  if (!answered) return { status: "no_answer" as const, mentioned: null, linked: null };
  return { status: "ok" as const, mentioned: system === "alice" ? i % 2 === 0 && i < 12 : i < 3, linked: system === "alice" ? i < 2 : false };
}
function aiDemoResults(scenario: MockScenario): AiResults {
  if (scenario === "fresh" || scenario === "expired") return { panel_version: null, next_planned: null, systems: [], questions: [] };
  const questions = [
    ...AI_GENERAL.map((text, i) => ({ key: aiKey("g", i), kind: "general" as const, text, i, branded: false })),
    ...AI_BRANDED.map((text, i) => ({ key: aiKey("b", i), kind: "branded" as const, text, i, branded: true })),
  ];
  if (scenario === "empty") {
    return { panel_version: 1, next_planned: null, systems: [], questions: questions.map(({ key, kind, text }) => ({ key, kind, text, answers: [] })) };
  }
  const systems = ["alice", "perplexity"];
  return {
    panel_version: 1,
    next_planned: "2027-01-01",
    systems: [
      {
        system: "alice", kind: "search", model: "demo-model", model_version: null, region_applied: "Москва",
        history: [
          { planned_for: "2026-12-16", measured_on: "2026-12-16", status: "done", panel_version: 1, conclusion: true, mention_share: 0.43, link_share: 0.14, note: null, general_total: 15, general_answered: 14, branded: { total: 5, answered: 5, linked: 3 }, series_break: false },
          { planned_for: "2026-12-01", measured_on: "2026-12-01", status: "done", panel_version: 1, conclusion: true, mention_share: 0.36, link_share: 0.07, note: null, general_total: 15, general_answered: 14, branded: { total: 5, answered: 5, linked: 2 }, series_break: false },
        ],
      },
      {
        system: "perplexity", kind: "search", model: "demo-model", model_version: null, region_applied: null,
        history: [
          { planned_for: "2026-12-16", measured_on: "2026-12-16", status: "done", panel_version: 1, conclusion: false, mention_share: null, link_share: null, note: "small_sample", general_total: 15, general_answered: 9, branded: { total: 5, answered: 5, linked: 1 }, series_break: false },
        ],
      },
    ],
    questions: questions.map(({ key, kind, text, i, branded }) => ({
      key, kind, text,
      answers: systems.map((system) => ({ system, kind: "search" as const, ...aiDemoFlag(system, i, branded) })),
    })),
  };
}
/** Демо-заходы роботов ИИ (Issue #611): числа выдуманы, как весь демо-кабинет. Нет блога у нас: «нет данных», не ноль. */
function aiBotsDemo(scenario: MockScenario): AiBots {
  const base: AiBots = { state: "unknown", days: 30, since: "2026-11-17", until: "2026-12-16", host: null, fresh: null, flushed_at: null, classes: [], families: [], fake_hits: 0, top_paths: [] };
  if (scenario === "fresh" || scenario === "empty") return { ...base, state: "no_blog" };
  if (scenario === "expired") return { ...base, state: "blog_not_live", host: "ventprom.b.echo-ai.tech" };
  if (scenario === "failing") return { ...base, state: "no_collector", host: "ventprom.b.echo-ai.tech" };
  return {
    ...base,
    state: "ok",
    host: "ventprom.b.echo-ai.tech",
    fresh: true,
    flushed_at: "2026-12-16T20:00:00+00:00",
    classes: [
      { class: "search", label: "Поисковые системы", hits: 120, confirmed: 96 },
      { class: "ai_training", label: "Собирают тексты для обучения нейросетей", hits: 41, confirmed: 30 },
      { class: "ai_search", label: "Собирают страницы для ответов нейросетей", hits: 18, confirmed: 18 },
      { class: "ai_user", label: "Нейросеть открыла страницу по вопросу человека", hits: 3, confirmed: 3 },
    ],
    families: [
      { family: "Googlebot", publisher: "Google", class: "search", hits: 120 },
      { family: "GPTBot", publisher: "OpenAI", class: "ai_training", hits: 41 },
      { family: "OAI-SearchBot", publisher: "OpenAI", class: "ai_search", hits: 18 },
      { family: "ChatGPT-User", publisher: "OpenAI", class: "ai_user", hits: 3 },
    ],
    fake_hits: 2,
    top_paths: [
      { path: "/montazh-ventilyacii-ofisa/", hits: 14 },
      { path: "/raschet-vozduhoobmena/", hits: 9 },
    ],
  };
}

/** Демо-переходы людей из нейросетей (Issue #613). Нет данных = null и причина, не ноль. */
function trafficAiDemo(scenario: MockScenario): TrafficAi {
  const none: TrafficAi = { status: "no_data", reason: null, days: 28, period: null, previous_period: null, data_from: null, fetched_at: null, leads: null, leads_text: null, total: null, systems: [], notes: [] };
  if (scenario === "fresh") return { ...none, status: "not_connected" };
  if (scenario === "empty") return { ...none, reason: "counter_not_selected" };
  if (scenario === "failing") return { ...none, status: "error", reason: "yandex_unavailable" };
  if (scenario === "expired") return { ...none, status: "action_required", reason: "refresh_rejected" };
  return {
    ...none,
    status: "ok",
    period: { from: "2026-11-19", to: "2026-12-16" },
    previous_period: { from: "2026-10-22", to: "2026-11-18" },
    fetched_at: "2026-12-16T06:00:00+00:00",
    leads: "ok",
    total: { key: "ai", label: "Нейросети (переход по ссылке из ответа)", visits: 37, leads: 3, previous: { visits: 22, leads: 1 } },
    systems: [
      { key: "chatgpt", label: "ChatGPT", visits: 25, leads: 2, previous: { visits: 15, leads: 1 } },
      { key: "perplexity", label: "Perplexity", visits: 12, leads: 1, previous: { visits: 7, leads: 0 } },
    ],
    notes: ["Нейросети: только переходы по ссылке из ответа, у которых видно, с какого сайта пришел человек, а если сайт не виден, в ссылке есть метка нейросети."],
  };
}

function aiDemoAnswers(scenario: MockScenario, key: string): AiQuestionAnswers {
  const q = aiDemoResults(scenario).questions.find((x) => x.key === key);
  if (!q) throw new ApiRequestError("question_not_found", 404);
  return {
    key,
    text: q.text,
    answers: q.answers.map((a) => {
      const has = a.status === "ok";
      return {
        ...a,
        planned_for: "2026-12-16",
        measured_on: "2026-12-16",
        model: "demo-model",
        text: has ? `Демо-ответ системы ${a.system}. ${a.mentioned ? "Среди компаний, которые этим занимаются, называют ВентПром (ventprom.example). " : "Называют несколько компаний и общие советы. "}Это пример, а не настоящий замер.` : null,
        purged: false,
        sources: has ? (a.linked ? ["https://ventprom.example/uslugi", "https://example.org/obzor"] : ["https://example.org/obzor"]) : [],
      };
    }),
  };
}

/** ?mock_repo=...: сайт из репозитория (движок static) и готовое состояние доступа; статья a4 тогда ждет слияния запроса. */
function applyMockRepo(state: State, mode: string | null, github: string | null = null) {
  githubMode = github === "0" ? "off" : github === "choose" || github === "denied" ? github : "on";
  if (!mode || !["none", "no_format", "active", "needs_action", "app"].includes(mode)) return;
  const viaApp = mode === "app";
  if (viaApp) mode = "active";
  if (state.site) state.site = { ...state.site, engine: "static" };
  const status = mode as RepoAccess["status"];
  repoAccess =
    status === "none"
      ? REPO_EMPTY
      : {
          ...REPO_EMPTY,
          status,
          reason: status === "needs_action" ? (viaApp ? "app_removed" : "token_invalid") : null,
          repo: "echo-demo/site",
          token_mask: viaApp ? null : "…a1b2",
          checked_at: "2026-12-16T09:00:00Z",
          expires_at: viaApp ? null : "2027-06-01T00:00:00Z",
          method: viaApp ? "app" : "token",
          consent_version: viaApp ? APP_CONSENT_VERSION : REPO_VERSION,
          auto_merge_version: viaApp ? APP_AUTO_MERGE_VERSION : AUTO_MERGE_VERSION,
          format: status === "active" ? REPO_DEMO_FORMAT : null,
        };
  state.articles = state.articles.map((a) =>
    a.id === "a4" && status === "active" ? { ...a, status: "awaiting_merge", publish_target: null, site_state: { kind: "awaiting", merged: false, pr_url: "https://github.com/echo-demo/site/pull/7" } } : a,
  );
}

/** Как в projects.listing, участник получает только общий признак остановки выбранного проекта. */
/** Строка сводки «Мои сайты»: три последних состояния это Яндекс, Google и публикация, соцсети подключены там, где сайт работает. */
function demoSite(group: SiteGroup, code: string, yandex: SiteServiceState, google: SiteServiceState, site: SiteServiceState, count: number | null = null): Omit<SiteSummary, "id"> {
  return {
    group,
    next: { code, who: group === "wait" ? "client" : code === "ok" ? "none" : "me", reason: null, count, date: null },
    package: null, visits: null, report: { auto: false, sent_at: null, problem: null },
    services: { yandex, google, site, telegram: group === "run" ? "on" : "off", vk: "off", threads: "off" },
    articles: { published: code === "ok" ? 4 : 0, in_review: count ?? 0 },
  };
}

/** Тариф и визиты для строки сводки: дни считаются от сегодня, чтобы стенд не устаревал. */
function demoFacts(site: Omit<SiteSummary, "id">, left: number | null, visits: number | null = null, pct: number | null = null): Omit<SiteSummary, "id"> {
  const day = (shift: number) => new Date(Date.now() + shift * 86_400_000).toISOString().slice(0, 10);
  const monday = -((new Date().getUTCDay() + 6) % 7) - 7;
  return {
    ...site,
    package: left === null ? null : { title: "Старт", kind: "paid", started_on: day(left - 90), ends_on: day(left - 1), days_left: left, renew: left <= 14 },
    report: { auto: site.group === "run", sent_at: site.group === "run" ? `${day(monday + 7)}T07:00:00+00:00` : null, problem: null },
    visits: visits === null ? null : { week_start: day(monday), count: visits, before: pct === null ? 6 : Math.round(visits / (1 + pct / 100)), pct },
  };
}

// Вымышленные состояния по кругу: на стенде видны все виды строк.
const DEMO_SITES: Omit<SiteSummary, "id">[] = [
  { ...demoFacts(demoSite("act", "ask_access", "off", "off", "off"), null), gaps: [{ code: "approve_brief", who: "me", count: null }] },
  demoFacts(demoSite("wait", "wait_access", "off", "off", "off"), 88),
  demoFacts(demoSite("act", "review_articles", "on", "on", "on", 3), 41, 1240, 12.4),
  demoFacts(demoSite("act", "publish_action_required", "on", "off", "off"), 63, 9),
  demoFacts(demoSite("run", "ok", "on", "on", "on"), 57, 486, -8.1),
  demoFacts(demoSite("act", "renew_package", "on", "on", "on"), 6, 312, 3.6),
  demoFacts(demoSite("stopped", "paused", "on", "off", "on"), 30, 150, 0),
];

/** Свой проект демо-кабинета: тот же «ВентПром», что в списке клиентов. */
const MAIN_ID = "c2";

function demoPromotion(state: string | null, role: Project["role"], current: boolean): Project["promotion"] {
  if (state === "enabled" || state === "finishing") return role === "owner" ? state : undefined;
  if (state === "scheduled" || state === "paused" || state === "setup" || state === "awaiting_payment" || state === "completed") {
    if (role === "owner") return state;
    if (current) return "paused";
  }
  return undefined;
}

export function createMockApi(storage: Storage = sessionStorage, search: string = location.search): Api {
  const telegramStates = new Map<string, import("./types").TelegramAccess>();
  const TELEGRAM_BOT = "echo_ai_demo_bot";
  const telegramEmpty = (): import("./types").TelegramAccess => ({
    status: "none", reason: null, bot: TELEGRAM_BOT, add_url: `https://t.me/${TELEGRAM_BOT}?startchannel&admin=post_messages`,
    channel: null, channel_title: null, checked_at: null, pending: null, autopost: false, autopost_version: null, site: null, consent_version: TELEGRAM_CONSENT_VERSION, problem: null,
  });
  let demoAutoAccept = false;
  const demoMarks: Record<string, Pick<AdminClient, "test" | "test_tag" | "archived" | "hidden">> = {};
  const dzenUrls = new Map<string, string>();
  const dzenSetups = new Map<string, DzenSetup>();
  const dzenSetup = (): DzenSetup => dzenSetups.get(telegramKey()) ?? { site: "blog.example.ru", via: "blog", tag: null, tag_seen_at: null, site_confirmed: false, subscribers: null, status: null, status_at: null };
  const dzenView = () => ({ url: dzenUrls.get(telegramKey()) ?? null, telegram: telegramStates.get(telegramKey())?.channel ?? null, setup: dzenSetup() });
  const vkStates = new Map<string, import("./types").VkAccess>();
  const vkEmpty = (): import("./types").VkAccess => ({
    status: "none", reason: null, group: null, group_url: null, checked_at: null, autopost: false, available: true, consent_version: VK_CONSENT_VERSION, problem: null,
  });
  const threadsStates = new Map<string, import("./types").ThreadsAccess>();
  const threadsEmpty = (): import("./types").ThreadsAccess => ({
    status: "none", reason: null, profile: null, profile_url: null, checked_at: null, autopost: false, available: true, ready: true, consent_version: THREADS_CONSENT_VERSION, problem: null,
  });
  const threadsNow = () => ({ ...(threadsStates.get(telegramKey()) ?? threadsEmpty()) });
  const telegramKey = () => activeProject() ?? "default";
  const declinedAnnouncements = new Set<string>();
  /** offer: новый вариант ждет решения, здесь то, к чему вернет «Оставить текущий». kept: статья вернулась к нетронутой. */
  type DemoDraft = { list: { id: string; ask: string; extra: string }[]; at: number; approved: boolean; kept?: boolean; offer?: { at: number; approved: boolean; status: import("./types").ArticleStatus; sha: string } };
  const demoDrafts = new Map<string, DemoDraft>(); // версии черновика: ключ «статья/канал»
  const demoPictures = new Map<string, { list: { id: string; ask: string }[]; current: string | null }>(); // картинки: ключ «статья/канал»
  const demoTemplates: import("./types").PictureTemplate[] = [{ id: "t1", name: "Светлый фон, один предмет", text: "Один предмет крупно на светлом фоне, без людей" }];
  const demoPrompts = new Map<string, { style: string; scene: string }>(); // промпты картинок: ключ «статья/канал»
  const demoNoWords = (t: string) => !/\p{L}/u.test(t.replace(/(https?:\/\/|www\.)?[\p{L}\d-]+(\.[\p{L}\d-]+)+\S*/gu, " ")); // один адрес сайта: рисовать нечего
  const demoStyles = new Map<string, string>(); // стиль площадки: канал и шаблон
  const demoLeft = () => 30 - [...demoDrafts.values()].reduce((n, x) => n + x.list.length - 1, 0) - [...demoPictures.values()].reduce((n, x) => n + x.list.length, 0);
  const demoPicture = (key: string, original: string | null): import("./types").PostPictures => ({ can_draw: true, left: demoLeft(), current: demoPictures.get(key)?.current ?? null, original, busy: false, versions: demoPictures.get(key)?.list ?? [], prompt: demoPrompts.get(key) ?? null, default: demoStyles.get(key.split("/")[1]) ?? null });
  /** Картинка сменилась: пост или статья снова ждет «Утвердить». */
  const demoRepaint = (a: import("./types").ArticleDetail, channel: string, current: string | null) => {
    const key = `${a.id}/${channel}`, p = demoPictures.get(key);
    if (p) p.current = current;
    const dr = demoDrafts.get(key) ?? { list: [{ id: "v0", ask: "", extra: "" }], at: 0, approved: false };
    return demoShow(a, channel, dr, dr.at);
  };
  const demoDraft = (id: string, channel: string): import("./types").PostDraft => {
    const dr = demoDrafts.get(`${id}/${channel}`);
    return { sha: dr ? `demo-${id}-${channel}-${dr.at}` : null, edited: !!dr && !dr.kept, approved: !!dr?.approved, can_rewrite: true, left: demoLeft(), busy: false,
      versions: (dr?.list ?? []).map((v, n) => ({ id: v.id, ask: v.ask, current: n === dr?.at, note: null })) };
  };
  const postCalls = new Map<string, string>(); // свои подписи постов: ключ «статья/канал», пусто: без подписи
  const fed = search.includes("mock_dzen=feed"); // Дзен принял ленту сайта
  const demoSigns: import("./types").ChannelSignatures[] = ["site", ...(fed ? ["dzen"] : []), "tg", "vk"].map((channel) => ({ channel, on: true, to_dzen: channel === "tg" && search.includes("mock_posts=all") && !fed, templates: [], rule: null }));
  /** Номер поста по плану: порядок невышедших статей. */
  const demoCall = (id: string, channel: string): import("./types").AnnouncementCall => {
    const rule = demoSigns.find((c) => c.channel === channel)?.rule ?? null, own = postCalls.get(`${id}/${channel}`);
    const number = state.articles.filter((x) => ["in_review", "approved", "scheduled"].includes(x.status)).findIndex((x) => x.id === id) + 1;
    return { text: own ?? (rule && number % rule.every === 0 ? rule.text : ""), fits: true, common: rule?.text ?? "", every: rule?.every ?? 0, own: own !== undefined, number, last: "" };
  };
  const demoSign = (text: string, channel: string) => { // демо проверяет только скидку и пустоту: правила держит сервер
    const call = text.trim().replace(/\s+/g, " ");
    if (/скидк/i.test(call)) throw new ApiRequestError(channel === "site" ? "call_deal" : "call_sale", 400);
    return call;
  };
  const withAnnouncements = (a: import("./types").ArticleDetail): import("./types").ArticleDetail => {
    const open = ["in_review", "approved", "scheduled"].includes(a.status);
    const extra = demoDrafts.get(`${a.id}/site`);
    const card = { ...a, picture_templates: [...demoTemplates], to_dzen: open && fed, site_calls: open ? demoSigns.filter((c) => c.channel === "site" || c.channel === "dzen").map((c) => ({ ...demoCall(a.id, c.channel), channel: c.channel, open: true, plugin: false })) : [], blocks: extra?.at ? [{ type: "p" as const, text: extra.list[extra.at].extra.trim() }, ...a.blocks] : a.blocks, site_draft: open ? { ...demoDraft(a.id, "site"), approved: !!extra && !extra.kept && a.status !== "in_review", offer: extra?.offer && a.status === "in_review" ? { title: a.title, blocks: extra.offer.at ? [{ type: "p" as const, text: extra.list[extra.offer.at].extra.trim() }, ...a.blocks] : a.blocks } : null } : null, site_picture: open ? demoPicture(`${a.id}/site`, a.cover?.alt ?? null) : null };
    if (declinedAnnouncements.has(a.id)) return { ...card, announcements: [{ channel: "tg", state: "declined", body: null, url: null, waits_channel: false }] };
    const all = params.get("mock_posts") === "all"; // все сети сразу: вкладки каналов в карточке статьи
    if (!open || !(telegramStates.get(telegramKey())?.autopost || params.get("mock_posts") === "1" || all)) return { ...card, announcements: [] };
    return { ...card, announcements: (all ? ["tg", "vk", "threads"] : ["tg"]).map((channel) => {
      const tg = channel === "tg", dr = demoDrafts.get(`${a.id}/${channel}`), link = tg ? "[Читать статью]({{article_url}})" : "Читать статью: {{article_url}}";
      const lead = tg ? `**${a.title}**` : channel === "vk" ? "Мы начинаем с одного вопроса: сколько воздуха нужно на самом деле" : "На складе душно? Проверьте расчет, а не мощность";
      const text = (extra: string) => `${lead}\n\n${extra}Разбираем расчет по шагам: какие данные собрать, что проверить на месте и где чаще всего ошибаются.${tg ? "\n\n**В статье**\n- Что подготовить до расчета\n- Таблица расчета" : ""}`;
      const call = demoCall(a.id, channel);
      const body = [text(dr?.list[dr.at].extra ?? ""), call.text, link].filter(Boolean).join("\n\n");
      return { channel, state: "planned" as const, body, url: null, waits_channel: false, to_dzen: all && tg && !fed, call, size: { now: body.replace(/\*\*|\(?\{\{article_url\}\}\)?/g, "").length, max: channel === "threads" ? 500 : 1000 }, draft: { ...demoDraft(a.id, channel), offer: dr?.offer ? { before: [text(dr.list[dr.offer.at].extra), link].join("\n\n") } : null }, picture: tg ? demoPicture(`${a.id}/tg`, "Расчет воздухообмена") : null, cover: tg && !demoPictures.get(`${a.id}/tg`)?.current ? "Расчет воздухообмена" : null };
    }) };
  };
  const demoDraftArticle = async (id: string, channel: string) => {
    need();
    await delay();
    if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
    const a = state.articles.find((x) => x.id === id);
    if (!a || !["site", "tg", "vk", "threads"].includes(channel)) throw new ApiRequestError("not_found", 404);
    const shown = withAnnouncements(a);
    if (channel === "site" ? !shown.site_draft : shown.announcements?.find((p) => p.channel === channel)?.state !== "planned") throw new ApiRequestError("not_decidable", 409);
    return a;
  };
  /** Другая версия черновика. Текст статьи другой: прежнее «Утвердить» к нему не относится. */
  const demoShow = (a: import("./types").ArticleDetail, channel: string, dr: DemoDraft, at: number) => {
    demoDrafts.set(`${a.id}/${channel}`, { ...dr, at, approved: false, kept: false });
    if (channel === "site") { a.content_sha256 = `demo-${a.id}-site-${at}`; a.status = "in_review"; save(); }
    return withAnnouncements(a);
  };
  /** Метки каналов: то же, что во вкладках карточки. */
  const demoMarksOf = (a: import("./types").ArticleDetail): import("./types").PlanChannel[] => {
    if (!["in_review", "approved", "scheduled"].includes(a.status)) return [];
    const site = a.status !== "in_review" ? "approved" as const : demoAutoAccept ? "auto" as const : "waits" as const;
    return [{ channel: "site", state: site, to_dzen: fed }, ...(withAnnouncements(a).announcements ?? []).filter((p) => p.state === "planned")
      .map((p) => ({ channel: p.channel, state: !p.draft?.edited ? "auto" as const : p.draft.approved ? "approved" as const : "waits" as const, to_dzen: !!p.to_dzen }))];
  };
  /** Статья темы в плане. */
  const demoPlanCard = (key: string): Partial<StrategyPlanItem> => {
    const a = params.get("mock_plan") === "1" ? state.articles.find((x) => x.id === DEMO_PLAN_ARTICLES[key]) : undefined;
    if (!a) return {};
    return { stage: a.status === "in_review" ? "review" : "approved", article_id: a.id, title: a.title, needs_client: a.status === "in_review", channels: demoMarksOf(a) };
  };
  const handedOver = new Set<string>();
  const accessLinks = new Map<string, import("./types").AccessLink>();
  const params = new URLSearchParams(search);
  if (params.get("mock_plan") === "1") strategyDemo = { auto: true, version: 1, approvedVersion: 1, vetoes: {}, builtVetoes: "{}", notes: {} };
  const asked = params.get("mock") as MockScenario | null;
  let state: State;
  // Как на сервере (allow_discover): один поиск Google в 15 секунд.
  let lastGoogleDiscover = 0;
  let mailOn = false; // письма о действиях (Issue #626): в демо только в памяти
  let mailReportsOn = false; // письма об отчете (Issue #1461)
  let mailAsked = params.get("mock_mail_ask") !== "1"; // вопрос о письмах на «Обзоре»: в демо только по ?mock_mail_ask=1
  try {
    state = JSON.parse(storage.getItem(KEY) ?? "null") as State;
  } catch {
    state = null as unknown as State;
  }
  if (!state || (asked && SCENARIOS.includes(asked) && asked !== state.scenario)) {
    state = initial(asked && SCENARIOS.includes(asked) ? asked : "fresh");
  }
  state.audit ??= [];
  state.manual ??= {};
  state.aiKeys ??= state.scenario === "admin" || state.scenario === "staff" ? aiKeysInitial() : [];
  state.admins ??= adminsInitial();
  // Состояние из старой сессии без разделов: берем набор по умолчанию.
  for (const u of state.admins) u.sections ??= u.platform_role === "super_admin" ? [...ALL_SECTIONS] : SECTION_CATALOG.filter((x) => x.default_for_admin).map((x) => x.key);
  for (const u of state.admins) u.projects ??= [];
  state.invites ??= invitesInitial();
  state.signup ??= signupInitial();
  state.notifyBot ??= { bot: "@echo_demo_bot", key_hint: "…a1b2", status: "ok", updated_at: NOW };
  state.notifyChats ??= notifyChatsInitial(state.scenario);
  state.notifyPending ??= null;
  state.extraProjects ??= [];
  if (params.get("mock_many") === "1" && !state.extraProjects.length)
    state.extraProjects.push({ id: "p2", name: "Второй сайт", site_url: "https://second.example" });
  // Сотрудник ведет много клиентов (Issue #1316)
  if (params.get("mock_many") === "agency" && !state.extraProjects.length)
    ["dental", "windows", "stroy", "mebel", "avto", "kofe", "yurist"].forEach((name, i) =>
      state.extraProjects.push({ id: `p${i + 2}`, name: `${name}.example`, site_url: `https://${name}.example` }));
  // Демо экрана кода: до верного кода админ видит только его (admin_mfa verify).
  let codeNeeded = params.get("mock_mfa") === "verify";
  if (params.get("mock_team") === "1") state.teamId = "team-demo";
  if (params.get("mock_led") === "1") state.led = true;
  state.currentProject ??= MAIN_ID;
  state.account ??= { email: null, yandexLinked: true };
  state.pendingEmail ??= null;
  state.google ??= null;
  state.googleMode ??= "on";
  applyMockGoogle(state, params.get("mock_google"));
  applyMockRepo(state, params.get("mock_repo"), params.get("mock_github"));
  // ?mock_company=off|researching|ready|unavailable|browser_site|changes|price_conflict: «О компании» (решение 935).
  // Выбор помнится в демо-состоянии вкладки: после перезагрузки страницы без параметра вид тот же.
  const mockCompany = params.get("mock_company");
  if (isCompanyDemoMode(mockCompany)) {
    state.companyMode = mockCompany;
    setCompanyDemoKind(mockCompany);
  } else if (state.companyMode && state.companyMode !== companyDemoMode()) setCompanyDemoKind(state.companyMode);
  // ?mock_site=astro.example: сайт клиента с этим адресом, движок не указан, проба уже есть (как Лида до подключения блога)
  const mockSite = params.get("mock_site");
  if (mockSite && /^[a-z0-9.-]+$/.test(mockSite) && state.site && !state.site.url.includes(mockSite)) {
    state.site = { ...state.site, url: `https://${mockSite}`, engine: "unknown", blog_place: null, blog_url: null };
    state.probe = probeFor(mockSite);
  }
  if (params.get("mock_reauth") === "1") state.reauth = true;
  if (params.get("mock_reauth") === "0") state.reauth = false;
  if (params.get("mock_login") === "1") {
    // Новый вход дает свежую сессию: повторный вход для изменений больше не нужен.
    if (params.get("mock_reauth") !== "1") state.reauth = false;
    // Новый вход через Яндекс выдает права заново, но только если входили не мы в этой же сессии.
    // Сценарий expired показывает плашку и после входа (на сервере вход того же аккаунта подключение лечит).
    if (!state.signedIn) state.account = { email: null, yandexLinked: true };
    if (!state.signedIn && state.scenario !== "expired") state.connection = { provider: "yandex", status: "connected", scopes, updated_at: NOW };
    state.signedIn = true;
  }
  if (params.get("mock_login") === "0") state.signedIn = false;
  const save = () => storage.setItem(KEY, JSON.stringify(state));
  const manualOf = (a: ArticleDetail): MockManual => (state.manual[a.id] ??= { mode: "auto", published: a.status === "published", url: null, at: null, textShown: false });
  /** Общие проверки ручных действий демо: только владелец, только строка сайта, статья согласована. */
  const manualGuard = (articleId: string, channel: string): MockManual => {
    const a = state.articles.find((x) => x.id === articleId);
    if (!a || channel !== "site") throw new ApiRequestError("not_found", 404);
    if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
    if (a.status !== "approved" && a.status !== "scheduled") throw new ApiRequestError("not_approved", 409);
    return manualOf(a);
  };
  // Заявки бесплатного аудита (Issue #202): демо-данные только в памяти страницы, настоящих контактов здесь нет.
  const demoLeads: (AuditLead & { value: string; email?: string })[] = [
    { id: "l2", domain: "ventprom.example", lead_at: "2026-12-10T09:20:00Z", expires_at: "2027-12-10T09:20:00Z", status: "new", contact_kind: "telegram", contact_masked: "@de***", contact_readable: true, consent_version: "2026-12-10", report_status: "done", site_status: "ok", can_recheck: false, checked_at: "2026-12-10T09:15:00Z", claimed: false, page: "Продвижение B2B", test: false, mail: { masked: "de***@pochta.example", report: "sent", news: "on" }, value: "@demo_contact", email: "demo@pochta.example" },
    { id: "l1", domain: "old-ventprom.example", lead_at: "2026-12-08T14:00:00Z", expires_at: "2027-12-08T14:00:00Z", status: "in_work", contact_kind: "phone", contact_masked: "+7********00", contact_readable: true, consent_version: "2026-12-10", report_status: "done", site_status: "ok", can_recheck: false, checked_at: "2026-12-08T13:50:00Z", claimed: false, page: "Главная страница", test: false, mail: null, value: "+79990000000" },
    { id: "l3", domain: "parket.example", lead_at: "2026-12-07T10:00:00Z", expires_at: "2027-12-07T10:00:00Z", status: "in_work", contact_kind: "telegram", contact_masked: "@de***", contact_readable: true, consent_version: "manual", report_status: "done", site_status: "unavailable", can_recheck: true, checked_at: "2026-12-07T10:02:00Z", claimed: false, page: null, test: false, mail: null, value: "@demo_parket" },
    { id: "l4", domain: "klen.example", lead_at: "2026-12-04T11:00:00Z", expires_at: "2027-12-04T11:00:00Z", status: "done", contact_kind: "phone", contact_masked: "+7********03", contact_readable: true, consent_version: "manual", report_status: "done", site_status: "ok", can_recheck: false, checked_at: "2026-12-04T11:05:00Z", claimed: false, page: null, test: false, mail: null, value: "+79990000003" },
  ];
  // Аудит для продаж: проверка в демо «идет» до второго обновления списка, файла в демо нет.
  const demoSiteAudits: SiteAudit[] = [
    { id: "s1", domain: "ventprom.example", status: "done", site_status: "ok", by: "Анна", created_at: "2026-12-10T09:10:00Z", checked_at: "2026-12-10T09:11:00Z", pages_checked: null, pages_total: null, error: null, pdf: true },
    { id: "s0", domain: "closed-site.example", status: "done", site_status: "unavailable", by: "Анна", created_at: "2026-12-10T08:00:00Z", checked_at: "2026-12-10T08:01:00Z", pages_checked: null, pages_total: null, error: null, pdf: false },
  ];
  let demoThreadsApp: import("./types").ThreadsAppState = { configured: false, app_id: null, updated_at: null, redirect_uri: "https://api.echo-ai.tech/auth/threads/callback" };
  let demoVkKey: VkKeyState = { configured: false, key_hint: "", updated_at: null };
  const demoRewrite: DraftRewriteState = { enabled: true, has_key: true, month_kop: 41260, asks: 118, clients: 9, client_cap_kop: 30000, client_asks: 30, pictures: { enabled: true, kop: 672 } };
  let demoSiteBot = { linked: false, code_pending: false, bot: "echo_demo_bot" };
  const leadCounts = () => ({
    new: demoLeads.filter((l) => l.status === "new").length,
    in_work: demoLeads.filter((l) => l.status === "in_work").length,
    done: demoLeads.filter((l) => l.status === "done").length,
    total: demoLeads.length,
  });
  function currentDemoLead(id: string, expectedLeadAt: string) {
    const lead = demoLeads.find((item) => item.id === id);
    if (!lead) throw new ApiRequestError("not_found", 404);
    if (!expectedLeadAt || lead.lead_at !== expectedLeadAt) throw new ApiRequestError("lead_changed", 409);
    return lead;
  }
  const publicLead = ({ value: _value, email: _email, ...l }: AuditLead & { value: string; email?: string }): AuditLead => ({ ...l });
  // Изолированный пример для проверки печати в демо. Утверждение и содержимое живут до перезагрузки.
  const salesOn = params.get("mock_sales") !== "off";
  // В двух вкладках демо разделяем только признак отзыва тестовой заявки, без текста и контакта.
  const revokeKey = salesOn && params.get("mock_proposal_tabs") === "1" ? "echo.demo.proposal.revoked" : null;
  const initialRevocation = revokeKey && localStorage.getItem(revokeKey);
  const moveExample = params.get("mock_domain_move") === "1";
  let moveTarget: { id: string; url: string } | null = null;
  const versions: AuditProposal[] = [];
  function demoEvidence(id: string): AuditProposalSource {
    needSuper();
    if (revokeKey && localStorage.getItem(revokeKey) !== initialRevocation) {
      const index = demoLeads.findIndex((item) => item.id === id && item.contact_kind === "phone");
      if (index >= 0) demoLeads.splice(index, 1);
    }
    const lead = demoLeads.find((item) => item.id === id && item.status === "in_work");
    if (!salesOn || !lead) throw new ApiRequestError("not_found", 404);
    return { site: lead.domain, checked_at: lead.checked_at, page_sample: 2,
      findings: [{ title: "Карта сайта", status: "problem", summary: "Файл sitemap.xml", area: "search" }],
      limits: ["Демонстрационные данные без внешних измерений."] };
  }
  const DEMO_STAFF: Record<string, string> = { demo: "Анна", demo2: "Кирилл" };
  const saleEvent = (revision: string, at: string, kind: SaleEvent["kind"], more: Partial<SaleEvent> = {}): SaleEvent => ({
    revision, at, kind, actor_id: "demo", owner_id: "demo", next_on: null, step: null, source: null, result: null, reason: null, ...more });
  const saleEvents: Record<string, SaleEvent[]> = {
    l1: [saleEvent("11", "2026-12-09T09:00:00Z", "plan", { next_on: DEMO_TODAY, step: "Позвонить после 14:00" }), saleEvent("10", "2026-12-09T08:00:00Z", "start")],
    l3: [saleEvent("21", "2026-12-08T12:00:00Z", "contact", { owner_id: "demo2", actor_id: "demo2", result: "interested", next_on: "2026-12-10", step: "Уточнить сроки запуска", source: "referral" }),
      saleEvent("20", "2026-12-07T10:00:00Z", "start", { source: "referral" })],
    l4: [saleEvent("31", "2026-12-05T11:00:00Z", "contact", { result: "declined", reason: "no_need", source: "call" }), saleEvent("30", "2026-12-04T11:00:00Z", "start", { source: "call" })],
  };
  const demoNotes: Record<string, SaleNote[]> = {
    l1: [{ id: "n1", author_id: "demo", at: "2026-12-09T09:05:00Z", edited_at: null, text: "Открывают вторую студию. Обсудить продвижение в двух районах.", mine: true }],
    l3: [{ id: "n2", author_id: "demo2", at: "2026-12-08T12:05:00Z", edited_at: null, text: "Сайт на Tilda, правки делает подрядчик.", mine: false }],
    l4: [{ id: "n3", author_id: "demo", at: "2026-12-05T11:01:00Z", edited_at: null, text: "Пока продвигают сайт сами.", mine: true }],
  };
  let demoSaleSeq = 100;
  function demoSale(id: string, expectedLeadAt?: string) {
    needAdmin();
    const lead = expectedLeadAt === undefined ? demoLeads.find((item) => item.id === id) : currentDemoLead(id, expectedLeadAt);
    if (!salesOn || !lead?.lead_at || (lead.status !== "in_work" && lead.status !== "done")) throw new ApiRequestError("not_found", 404);
    return lead;
  }
  function demoSaleView(id: string): SaleDetail {
    const lead = demoSale(id);
    return structuredClone({ lead_at: lead.lead_at ?? "", status: lead.status as "in_work" | "done", events: saleEvents[id] ?? [], notes: demoNotes[id] ?? [],
      staff: Object.keys(DEMO_STAFF), names: DEMO_STAFF, can_link: true, project_id: null, projects: [{ id: "c2", domain: "ventprom.example" }] });
  }
  function pushSale(id: string, kind: SaleEvent["kind"], change: Partial<SaleEvent>) {
    const old = saleEvents[id] ?? [];
    saleEvents[id] = [{ ...(old[0] ?? saleEvent("", NOW, kind)), ...change, kind, actor_id: "demo", at: new Date().toISOString(), revision: String(++demoSaleSeq) }, ...old];
  }
  const demoConsent = { enabled: false, version: null as string | null, retention: true };
  const consentView = (): AuditConsent => ({
    enabled: demoConsent.enabled,
    version: demoConsent.version,
    source: demoConsent.enabled ? "setting" : "none",
    env_ignored: false,
    key_ready: true,
    retention_days: 365,
    retention_last_run: demoConsent.retention ? NOW : null,
    retention_fresh: demoConsent.retention,
    checklist: [
      { key: "consent_text", text: "Текст согласия и политика утверждены владельцем и называют телефон, имя в Telegram и почту, версия равна consent.version сайта" },
      { key: "operator", text: "Уведомление РКН подано, реквизиты оператора опубликованы на сайте" },
      { key: "caddy_log", text: "Журнал ошибок Caddy не содержит ключ отчета (проверено на сервере)" },
      { key: "revocation", text: "Назначен тот, кто за 10 рабочих дней удаляет данные по отзыву («Продажи», «Настройки и отзыв согласия»)" },
    ],
    counts: leadCounts(),
    fresh_until: freshUntil(),
    can_edit: state.scenario === "admin",
  });
  save();

  const need = () => {
    if (!state.signedIn) throw new ApiRequestError("unauthorized", 401);
  };
  const needAdmin = () => {
    need();
    if (state.scenario !== "admin" && state.scenario !== "staff") throw new ApiRequestError("admin_only", 403);
  };
  // Клиенты демо (Issue #457): slug переименовывается, пока не привязан (у демо-клиента «Echo AI» это наш сайт, slug закрыт).
  // подробности значков источников (решение 946) у демо-клиентов без подключений: причин и дат нет
  const NO_DETAILS: AdminClient["source_details"] = {
    metrika: { reason: null, checked_at: null, checked: null, fresh_visits: null },
    webmaster: { reason: null, checked_at: null, checked: null },
    gsc: { reason: null, checked_at: null, checked: null },
    ga4: { reason: null, checked_at: null, checked: null },
  };
  const demoClients: AdminClient[] = [
    { id: "c2", name: "ВентПром (демо)", slug: "c-3f9a1b2c", slug_locked: null, site_url: "https://ventprom.example", created_at: "2026-12-09T09:00:00Z", last_login_at: "2026-12-11T08:30:00Z", yandex: "connected", publishing_paused: null, baseline: { state: "none", waiting: 1 },
      owner: { name: null, email: "director@ventprom.example", email_state: "verified", yandex_email: null, login_methods: ["email"], is_staff: false, members: 2 }, last_activity_at: "2026-12-11T08:30:00Z", plan: { title: "Старт" }, stage: "analytics_connected",
      // решение 946: Метрика проверена, визитов в окне анализа нет, а в последних днях есть; GA4 не выбран (необязателен)
      sources: { metrika: "no_visits", webmaster: "ok", gsc: "ok", ga4: "todo" },
      source_details: {
        metrika: { reason: "metrika_no_visits", checked_at: "2026-12-18T13:40:00Z", checked: "data", fresh_visits: true },
        webmaster: { reason: null, checked_at: "2026-12-18T08:44:00Z", checked: "data" },
        gsc: { reason: "google_chosen", checked_at: "2026-12-18T09:00:00Z", checked: "access" },
        ga4: { reason: "ga4_not_selected", checked_at: null, checked: null },
      },
      publish: "action_required", ready: false, problem: false, owner_state: "verified", duplicates: [] },
    { id: "c1", name: "Echo AI (демо)", slug: "echo-ai", slug_locked: "slug_public_repo", site_url: "https://echo-ai.tech", created_at: "2026-12-08T09:00:00Z", last_login_at: null, yandex: null, publishing_paused: { at: "2026-12-10T10:00:00Z", reason: "демо: проверка", by: "admin" }, baseline: { state: "late", waiting: 0 },
      owner: { name: "Иван Петров", email: null, email_state: "no_email", yandex_email: null, login_methods: ["yandex"], is_staff: true, members: 1 }, last_activity_at: null, plan: null, stage: "site_added",
      sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" }, source_details: NO_DETAILS, publish: null, ready: false, problem: false, owner_state: "no_email", duplicates: [] },
    // возможный дубль (решение 949): тот же сайт во втором аккаунте, вход по почте; адрес в демо выдуманный
    { id: "c3", name: "owner.check", slug: "c-7d21e0aa", slug_locked: null, site_url: "https://www.flowers.example", created_at: "2026-12-10T12:00:00Z", last_login_at: "2026-12-17T15:42:00Z", yandex: "connected", publishing_paused: null, baseline: { state: "none", waiting: 0 },
      owner: { name: null, email: "owner.check@example.com", email_state: "verified", yandex_email: null, login_methods: ["email"], is_staff: false, members: 1 }, last_activity_at: "2026-12-17T15:42:00Z", plan: null, stage: "connecting",
      sources: { metrika: "waiting", webmaster: "ok", gsc: "ok", ga4: "off" }, source_details: NO_DETAILS, publish: "manual", ready: false, problem: false, owner_state: "verified", duplicates: ["c5"] },
    // состояния почты владельца (решение 949): ждет кода из письма и адрес только из Яндекс ID
    { id: "c4", name: "Пекарня (демо)", slug: "c-51b0c9de", slug_locked: null, site_url: null, created_at: "2026-12-16T10:00:00Z", last_login_at: "2026-12-18T09:00:00Z", yandex: null, publishing_paused: null, baseline: { state: "none", waiting: 0 },
      owner: { name: "Мария", email: null, email_state: "pending", yandex_email: null, login_methods: ["yandex"], is_staff: false, members: 1 }, last_activity_at: "2026-12-18T09:00:00Z", plan: null, stage: "registered",
      sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" }, source_details: NO_DETAILS, publish: null, ready: false, problem: false, owner_state: "pending", duplicates: [] },
    { id: "c5", name: "Цветы (демо)", slug: "c-62c1dae0", slug_locked: null, site_url: "https://flowers.example", created_at: "2026-12-17T10:00:00Z", last_login_at: "2026-12-18T08:00:00Z", yandex: null, publishing_paused: null, baseline: { state: "none", waiting: 0 },
      owner: { name: "Олег", email: null, email_state: "yandex_only", yandex_email: "oleg.flowers@yandex.example", login_methods: ["yandex"], is_staff: false, members: 1 }, last_activity_at: "2026-12-18T08:00:00Z", plan: null, stage: "site_added",
      sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" }, source_details: NO_DETAILS, publish: null, ready: false, problem: false, owner_state: "yandex_only", duplicates: ["c3"] },
  ];
  /** Что стоит у клиентов: самое давнее первым. */
  const DEMO_STALLS: Record<string, AdminClientStall[]> = {
    c3: [
      { step: "published", title: "Согласовать статью", text: "Статьи ждут согласования клиента.", who: "client", hours: 96 },
      { step: "topics", title: "Подготовить стратегию", text: "Подберите темы статей.", who: "team", hours: 30 },
    ],
    c2: [{ step: "strategy", title: "Собрать стратегию в кабинете", text: "Стратегия ждет ответа клиента.", who: "client", hours: 20 }],
  };
  // Тексты сервера: app/echo_api/client_asks.py
  const DEMO_ASKS: Record<string, ClientAsk[]> = {
    c2: [
      {
        code: "sitemap", title: "На сайте нет карты сайта", why: "Это список страниц для поисковиков. Без него новые страницы дольше попадают в поиск.",
        steps: ["Войдите в управление сайтом: это адрес сайта и /wp-admin.", "Откройте «Настройки», затем «Чтение».", "Если стоит галочка «Попросить поисковые системы не индексировать сайт», снимите ее и нажмите «Сохранить изменения».", "Если галочки не было, напишите нам: разберемся сами."],
        forward: null, sent_at: null, confirmed: false, recent: false,
      },
      {
        code: "slow", title: "Сайт медленно отвечает", why: "Яндекс долго ждет ответа и из-за этого обходит меньше страниц.",
        steps: ["Перешлите текст ниже в поддержку, где размещен сайт.", "Когда ответят, напишите нам: дальше проверим сами."],
        forward: "Здравствуйте! Сервер сайта ventprom.example долго отвечает роботу Яндекса. Проверьте, пожалуйста, нагрузку и скорость ответа и подскажите, что поможет.", sent_at: null, confirmed: false, recent: false,
      },
    ],
  };
  const demoAsksSent: Record<string, string> = {};
  // у второго демо-клиента Яндекс не берет новые статьи, у остальных все в порядке
  const demoGates: Record<string, { enabled: boolean; min_share: number | null; min_pages: number | null }> = {};
  const demoGate = (id: string): IndexGate => {
    const own = demoGates[id] ?? { enabled: true, min_share: null, min_pages: null };
    const min_share = own.min_share ?? 60, min_pages = own.min_pages ?? 20, sample = min_pages, in_search = Math.floor(sample * (id === "c2" ? 0.4 : 0.85));
    const share = Math.floor((in_search * 100) / sample), closed = share < min_share, on = own.enabled;
    return {
      enabled: on, min_share, min_pages, custom: { min_share: own.min_share, min_pages: own.min_pages }, defaults: { min_share: 60, min_pages: 20 }, limits: { min_share: [1, 100], min_pages: [5, 100] },
      min_age_days: 14, fresh_days: 7, reopen_margin: 10, state: on ? (closed ? "closed" : "open") : null, reason: null,
      sample: on ? sample : null, in_search: on ? in_search : null, no_data: on ? 0 : null, share: on ? share : null,
      evaluated_at: on ? new Date().toISOString() : null, closed_since: on && closed ? new Date().toISOString() : null, publishing_paused: false,
      pause_reason: "Выпуск приостановлен: поисковик не успевает индексировать новые статьи. Статьи, которые не вышли из-за паузы, не пропадают: они переносятся на следующий месяц.", silent: false,
    };
  };
  const demoGoogle: Record<string, GoogleCheck["last"]> = {};
  const demoGoogleCheck = (id: string): GoogleCheck => {
    const c = demoClient(id);
    if (!c) throw new ApiRequestError("not_found", 404);
    const report = (name: string) => `https://search.google.com/search-console/${name}?resource_id=${encodeURIComponent(`sc-domain:${new URL(c.site_url ?? "https://example").hostname}`)}`;
    return { links: c.site_url ? { actions: report("manual-actions"), security: report("security-issues") } : null, last: demoGoogle[id] ?? null };
  };
  const demoAsks = (id: string): ClientAsk[] => (DEMO_ASKS[id] ?? []).map((a) => { const at = demoAsksSent[`${id}:${a.code}`]; return { ...a, sent_at: at ?? null, confirmed: !!at, recent: !!at }; });
  const demoAsksRow = (id: string) => demoAsks(id).filter((a) => !a.sent_at).map(({ code, title }) => ({ code, title }));
  const demoStaff: StaffName[] = [{ id: "demo", name: "Вы (демо)" }, ...Object.entries(DEMO_STAFF).filter(([id]) => id !== "demo").map(([id, name]) => ({ id, name }))];
  const demoReferrers: Record<string, StaffName> = {};
  const demoContacts: Record<string, ClientContacts> = {
    c2: { name: "Сергей (директор, демо)", email: "office@ventprom.example", phone: "+7 000 555-01-23", updated_at: "2026-12-11T09:00:00Z" },
  };
  // Исходный срез (решение 85, Issue #625): в демо у ВентПрома есть свежие числа индексации, остальное «нет данных».
  const BASELINE_REASONS: Record<string, string> = {
    not_connected: "Поставщик не подключен",
    no_access: "Нет прав на данные",
    provider_no_history: "Поставщик не отдает прошлые данные",
    site_new: "Сайт новый, данных еще нет",
    not_applicable: "Показатель для этого сайта не применим",
    no_rows: "Сервис ответил, что данных за период нет",
    history_stalled: "Сервис давно не обновлял эти данные",
    not_collected: "Числа не собрались до первой публикации",
  };
  const BASELINE_CONTROL: Record<string, string> = { no_suitable_page: "Нет подходящей страницы", single_page_site: "На сайте одна страница" };
  const BL_SOURCES: BaselineSource[] = ["indexing", "search", "goals", "speed"];
  const BL_HINTS: AdminBaseline["hints"] = {
    indexing: { title: "Индексация статей", origin: "yandex_webmaster", origin_title: "Яндекс Вебмастер", subject: "https:ventprom.example:443", record_subject: "https:ventprom.example:443", suggest: null, metrics: { articles_published: "Статей опубликовано", articles_in_search: "Из них в поиске", pages_in_search: "Страниц сайта в поиске" } },
    search: { title: "Показы и клики в Яндексе", origin: "yandex_webmaster", origin_title: "Яндекс Вебмастер", subject: "https:ventprom.example:443", record_subject: "https:ventprom.example:443", suggest: null, metrics: {} },
    goals: { title: "Цели и визиты", origin: "yandex_metrika", origin_title: "Яндекс Метрика", subject: null, record_subject: "https://ventprom.example", suggest: "not_connected", metrics: {} },
    speed: { title: "Скорость главной страницы", origin: "pagespeed", origin_title: "Google PageSpeed Insights", subject: "https://ventprom.example", record_subject: "https://ventprom.example", suggest: null, metrics: {} },
  };
  const demoBaselines: Record<string, { state: "none" | "draft" | "sealed"; items: BaselineItem[]; control: { url: string | null; reason: string | null }; sealed_at: string | null; created_at: string | null }> = {};
  const demoBaseline = (clientId: string, result?: unknown): AdminBaseline => {
    const c = demoClients.find((x) => x.id === clientId);
    if (!c) throw new ApiRequestError("not_found", 404);
    const b = demoBaselines[clientId] ?? { state: "none", items: [], control: { url: null, reason: null }, sealed_at: null, created_at: null };
    const changed = c.id === "c1"; // у демо Echo AI статьи уже выходили
    const gate = changed ? null : b.state === "sealed" ? null : b.state === "draft" ? "baseline_unsealed" : "baseline_missing";
    const have = new Set(b.items.map((i) => i.source));
    return {
      state: b.state,
      site_url_now: c.site_url,
      changed,
      gate,
      missing: BL_SOURCES.filter((x) => !have.has(x)),
      all_unavailable: b.items.length > 0 && b.items.every((i) => i.status === "unavailable"),
      late: false,
      sealed_at: b.sealed_at,
      created_at: b.created_at,
      control: b.control,
      other_site_baselines: 0,
      waiting: gate ? (clientId === "c2" ? 1 : 0) : 0,
      items: b.items,
      hints: BL_HINTS,
      reasons: BASELINE_REASONS,
      control_reasons: BASELINE_CONTROL,
      result,
    };
  };
  const draftOf = (clientId: string) => {
    const b = demoBaselines[clientId];
    if (!b) throw new ApiRequestError("not_found", 404);
    if (b.state === "sealed") throw new ApiRequestError("sealed", 409);
    return b;
  };
  const syncListBaseline = (clientId: string) => {
    const c = demoClients.find((x) => x.id === clientId);
    const b = demoBaselines[clientId];
    if (c && b && c.id !== "c1") c.baseline = { state: b.state, waiting: b.state === "sealed" ? 0 : c.baseline.waiting };
  };
  // Тарифы и пакет услуги (Issue #601): в демо один пакет на клиента, счетчики условные (на месяц по одной статье меньше оплаченного).
  let demoPlans: ServicePlan[] = [
    { id: "p1", title: "Старт: 10 статей, 3 месяца", articles_per_month: 10, term_months: 3, price_minor: null, active: true },
    { id: "p2", title: "Рост: 30 статей, 3 месяца", articles_per_month: 30, term_months: 3, price_minor: 1_000_000, active: true },
  ];
  const demoPackages: Record<string, PackageInfo[]> = {};
  const demoActivations: Record<string, { site_id: string; package_id: string; enabled: boolean }> = {};
  const demoClientFlags: Record<string, { internal: boolean; status: string | null; status_changed_at: string | null }> = {};
  const demoEvents: Record<string, PackageEvent[]> = {};
  const demoEvent = (clientId: string, action: PackageEvent["action"], reason: string | null = null) => {
    const open = (demoPackages[clientId] ?? []).find((p) => !p.closed);
    const ev: PackageEvent = { id: "e" + Math.random().toString(36).slice(2), action, at: new Date().toISOString(), detail: open ? { title: open.title, kind: open.kind, started_on: open.started_on, ends_on: open.ends_on, price_minor: open.price_minor ?? null } : {}, reason, actor: "Демо-админ" };
    demoEvents[clientId] = [ev, ...(demoEvents[clientId] ?? [])];
  };
  const addMonths = (iso: string, n: number): string => {
    const d = new Date(iso + "T00:00:00Z");
    const day = d.getUTCDate();
    d.setUTCDate(1);
    d.setUTCMonth(d.getUTCMonth() + n);
    const last = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate();
    d.setUTCDate(Math.min(day, last));
    return d.toISOString().slice(0, 10);
  };
  // Сайты из «Мои сайты» (p2, p3 и дальше) в demoClients не входят: карточку и тариф собираем из строки сводки
  const demoSiteRow = (id: string) => {
    const at = state.extraProjects.findIndex((x) => x.id === id);
    return at < 0 ? null : { project: state.extraProjects[at], site: DEMO_SITES[at % DEMO_SITES.length] };
  };
  const demoClient = (id: string): AdminClient | undefined => {
    const c = demoClients.find((x) => x.id === id), extra = c ? null : demoSiteRow(id);
    if (!extra) return c;
    const open = (demoPackages[id] ?? []).find((p) => !p.closed);
    return { ...demoClients[2], id, name: extra.project.name, slug: `c-demo-${id}`, site_url: extra.project.site_url, yandex: null, stage: "site_added", publish: null, duplicates: [], plan: open ? { title: open.title } : null,
      sources: { metrika: "off", webmaster: "off", gsc: "off", ga4: "off" }, source_details: NO_DETAILS };
  };
  const seedPackage = (id: string) => {
    const plan = demoPackages[id] ? null : demoSiteRow(id)?.site.package;
    if (plan) demoPackages[id] = [{ id: "k0", title: plan.title, articles_per_month: 10, term_months: 3, started_on: plan.started_on, ends_on: plan.ends_on, opening_balance: 0, closed: false, closed_reason: null, plan_id: "p1", kind: plan.kind, price_minor: null }];
  };
  /** Тариф строки «Мои сайты» после назначения, замены или снятия в окне тарифа. */
  const withPackage = (row: SiteSummary): SiteSummary => {
    if (!demoPackages[row.id]) return row;
    const v = demoPackageView(row.id, true), p = v.package;
    if (!p || !v.ends_on) return { ...row, package: null };
    const left = Math.round((Date.parse(v.ends_on) - Date.parse(new Date().toISOString().slice(0, 10))) / 86_400_000) + 1;
    return { ...row, package: { title: p.title, kind: p.kind ?? "paid", started_on: p.started_on, ends_on: v.ends_on, days_left: left, renew: left <= 14 } };
  };
  const clientSummary = (summaries: SiteSummary[] | null, c: AdminClient): SiteSummary | null => summaries && (summaries.find((x) => x.id === c.id)
    ?? withPackage({ id: c.id, ...(!c.site_url ? demoSite("act", "add_site", "off", "off", "off") : c.yandex ? demoSite("run", "wait_first_data", "wait", "off", "on") : demoSite("act", "ask_access", "off", "off", "off")) }));
  const demoPackageView = (clientId: string, admin: boolean): PackageView => {
    const list = demoPackages[clientId] ?? [];
    const open = list.find((p) => !p.closed) ?? null;
    const flags = demoClientFlags[clientId] ?? { internal: false, status: null, status_changed_at: null };
    const view: PackageView = { package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: admin ? list.filter((p) => p.closed) : [], plans: admin ? demoPlans : [], ...(admin ? { client: flags } : {}) };
    if (!open) return view;
    const today = new Date().toISOString().slice(0, 10);
    const months: PackageMonth[] = [];
    let carried = open.opening_balance;
    let cum = 0;
    for (let n = 1; n <= open.term_months; n++) {
      const from = addMonths(open.started_on, n - 1);
      const next = addMonths(open.started_on, n);
      const state = today < from ? "future" : today < next ? "current" : "past";
      const to = new Date(new Date(next + "T00:00:00Z").getTime() - 86400000).toISOString().slice(0, 10);
      const known = state !== "future";
      const row: PackageMonth = { n, from, to, state, paid: open.articles_per_month, carried_in: known ? carried : null, due: known ? open.articles_per_month + carried : null, prepared: null, approved: null, published: null, shortfall: null, carried_out: null };
      if (state !== "future") {
        const published = Math.max(0, open.articles_per_month - 1);
        cum += published;
        const shortfall = Math.max(0, open.opening_balance + n * open.articles_per_month - cum);
        Object.assign(row, { prepared: open.articles_per_month, approved: published, published, shortfall, carried_out: state === "past" ? shortfall : null });
        carried = shortfall;
      }
      months.push(row);
    }
    const obligation = open.opening_balance + open.term_months * open.articles_per_month;
    const started = today >= open.started_on;
    const endsOn = open.ends_on ?? new Date(new Date(addMonths(open.started_on, open.term_months) + "T00:00:00Z").getTime() - 86400000).toISOString().slice(0, 10);
    return {
      ...view,
      package: admin ? { ...open, ends_on: endsOn } : { ...open, ends_on: endsOn, plan_id: undefined, price_minor: undefined, note: undefined },
      ends_on: endsOn,
      months,
      totals: { paid: open.term_months * open.articles_per_month, opening_balance: open.opening_balance, obligation, published: started ? cum : null, published_in_term: started ? cum : null, remaining: started ? Math.max(0, obligation - cum) : null },
      pipeline: started ? { waiting_client: 0, revision: 0, awaiting_site_merge: 0, publish_problem: 0, queued: 1 } : null,
    };
  };
  // ?mock_hold=run_gap (или другая причина): отправка стоит; &mock_hold_imports=no: импорта еще не было
  const holdReason = params.get("mock_hold");
  const ago = (hours: number) => new Date(Date.now() - hours * 3600_000).toISOString();
  const imported = holdReason && params.get("mock_hold_imports") !== "no" ? { started_at: ago(0.2), missing: 0 } : null;
  let demoGuard: PublisherGuard = {
    held: holdReason !== null, hold_since: holdReason ? ago(1) : null, hold_reason: holdReason ?? "", window_from: holdReason ? ago(9) : null,
    imports: { release: imported, ext: imported }, missing_imports: holdReason && !imported ? ["release", "ext"] : [],
    restore_check: holdReason ? 3 : 0, unknown_needs_human: 0,
  };
  const needSuper = () => {
    need();
    if (state.scenario !== "admin") throw new ApiRequestError("super_admin_only", 403);
  };
  /** Менять ключи и команду может только суперадмин. */
  const needFresh = () => {
    needSuper();
    if (state.reauth) throw new ApiRequestError("reauth_required", 403);
  };
  const demoFin = demoFinance();
  const demoReceipts: (ReceiptItem & { bound?: Omit<ReceiptAssigned, "id"> })[] = [
    { id: "r1", day: DEMO_TODAY, amount_minor: 3_600_000, currency: "RUB", payer: "ООО «Демо Вентиляция»", purpose: "По счету № 104 за ведение ventprom.example", suggestion: { client_id: "c2", by: "site" } },
    { id: "r2", day: DEMO_TODAY, amount_minor: 3_000_000, currency: "RUB", payer: "ООО «Демо Сад»", purpose: "Предоплата по счету № 103", suggestion: null },
  ];
  /** Упрощенный расчет для демо: самый поздний действующий период. Настоящий расчет делает сервер. */
  const demoState = (clientId: string): PaymentState => {
    const live = demoFin.payments.filter((p) => p.client_id === clientId && !p.voided_at).sort((a, b) => a.period_to.localeCompare(b.period_to));
    const last = live[live.length - 1];
    if (!last) return { state: "no_data", period_from: null, period_to: null, days_left: null, days_overdue: null, next_from: null, next_to: null, last: null };
    const days = Math.round((Date.parse(last.period_to) - Date.parse(DEMO_TODAY)) / 86_400_000);
  
  return {
      state: days < 0 ? "expired" : days <= 14 ? "expiring" : "paid",
      period_from: last.period_from,
      period_to: last.period_to,
      days_left: days >= 0 ? days : null,
      days_overdue: days < 0 ? -days : null,
      next_from: null,
      next_to: null,
      last: { amount_minor: last.amount_minor, currency: last.currency, paid_on: last.paid_on },
    };
  };
  /** Финансовый статус для демо (решение 945): выдуманная цена, без оплат «ожидается оплата». */
  const demoCommerce = (clientId: string): FinCommerce => {
    const p = demoState(clientId);
    // «Echo AI (демо)» внутренний проект: бесплатно и вне выручки, как на сервере (решение 945)
    if (clientId === "c1") return { finance_status: "free", price_minor: null, paid_until: null, days_paid_left: null, next_payment_on: null, last_paid_on: p.last ? p.last.paid_on : null, paid_beyond_term_until: null };
    const paid = p.state === "paid" || p.state === "expiring" || p.state === "expired";
    const next = paid && p.period_to ? new Date(Date.parse(p.period_to) + 86_400_000).toISOString().slice(0, 10) : null;
    return {
      finance_status: p.state === "paid" ? "paid" : p.state === "expiring" ? "expiring" : p.state === "expired" ? "overdue" : "awaiting_payment",
      price_minor: 1_230_000,
      paid_until: paid ? p.period_to : null,
      days_paid_left: p.days_left,
      next_payment_on: next ?? (paid ? null : DEMO_TODAY),
      last_paid_on: p.last ? p.last.paid_on : null,
      paid_beyond_term_until: null,
      ...(p.state === "paid" && params.get("mock_upgrade") === "1" ? { upgrade: { title: "Старт (демо)", price_minor: 600_000, articles_per_month: 8, new_articles_per_month: 30, changed_on: DEMO_TODAY } } : {}),
    };
  };
  /** Тариф и метка в «Финансах»: назначенный в демо пакет, иначе выдуманный. */
  const demoTariff = (clientId: string): Pick<FinClient, "plan" | "test" | "internal"> => {
    if (clientId === "c1") return { plan: { title: "Без оплаты (демо)", kind: "free", ends_on: "2027-12-10" }, internal: true };
    const v = demoPackageView(clientId, true);
    return { plan: v.package && v.ends_on
      ? { title: v.package.title, kind: v.package.kind, started_on: v.package.started_on, ends_on: v.ends_on }
      : { title: "Три месяца (демо)", kind: "paid", started_on: "2026-12-01", ends_on: "2027-02-28" } };
  };
  const freshUntil = () => (state.reauth ? null : new Date(Date.now() + 10 * 60_000).toISOString());
  const teamFreshUntil = () => (state.reauth ? null : new Date(Date.now() + 30 * 86400_000).toISOString());
  // Приглашения клиентов (раздел «Клиенты»): только в памяти вкладки, как настоящий сервер их не хранит в демо.
  let clientInvites: ClientInvite[] = [];
  /** Вход клиента в кабинет сотрудника: ?mock_seat=1 показывает уже вошедшего. */
  const demoLogins: Record<string, ClientLogin> = {};
  const demoLogin = (id: string, led: boolean): ClientLogin => demoLogins[id] ?? (!led ? { status: "own" }
    : params.get("mock_seat") === "1" ? { status: "joined", user_id: "u-shop", login: "shop@mail.example", disabled: false, last_activity_at: "2026-12-25T09:00:00Z" }
      : { status: "none", can_invite: true });
  const keyById = (id: string) => {
    const k = state.aiKeys.find((x) => x.id === id);
    if (!k) throw new ApiRequestError("not_found", 404);
    return k;
  };
  const makePrimary = (id: string) => {
    for (const x of state.aiKeys) x.is_primary = x.id === id;
  };

  const emailMethods = params.get("mock_email") !== "0";
  const startCode = async (email: string, forAccount: boolean) => {
    await delay(150);
    if (!emailMethods) throw new ApiRequestError("email_login_disabled", 404);
    if (!EMAIL_RE.test(email)) throw new ApiRequestError("bad_email", 422);
    if (/ratelimited/.test(email)) throw new ApiRequestError("rate_limited", 429, { retry_after: 30 });
    if (forAccount && email.toLowerCase() === state.account.email) throw new ApiRequestError("same_email", 409);
    state.pendingEmail = { email: email.toLowerCase(), attempts: 5, account: forAccount };
    save();
    return { resend_after: 60, expires_in: 900 };
  };
  const checkCode = async (code: string, forAccount: boolean) => {
    await delay(150);
    const p = state.pendingEmail;
    if (!p || p.account !== forAccount) throw new ApiRequestError("code_expired", 400);
    if (code !== DEMO_CODE) {
      p.attempts -= 1;
      if (p.attempts <= 0) {
        state.pendingEmail = null;
        save();
        throw new ApiRequestError("code_expired", 400);
      }
      save();
      throw new ApiRequestError("bad_code", 400, { attempts_left: p.attempts });
    }
    state.pendingEmail = null;
    return p.email;
  };


  // Демо-состояние подтверждения прав в Вебмастере (в хранилище не сохраняется).
  let wm: { host_id: string | null; step: "not_started" | "checking" | "verified"; method?: string } = { host_id: null, step: "not_started" };
  const wmDone = () => {
    wm.step = "verified";
    if (state.site && wm.host_id) {
      state.site.webmaster_host_id = wm.host_id;
      save();
    }
  };
  // Демо блога на поддомене: проверка DNS «находит» записи со второго нажатия, как после обновления DNS у регистратора.
  let blog: { host: string; description: string; metrika_id: string | null; indexable: boolean; enabled: boolean; checks: number; verified: boolean } | null = null;
  /** Кому передано подключение (PUT /api/publish-connection/handoff), в памяти страницы. */
  let handoff: { mode: PublishHandoff; at: string } | null = null;
  /**
   * Единый статус подключения, как site_target на сервере (docs/CONNECT-BLOG.md, раздел 3), упрощенно: WordPress, затем
   * репозиторий, затем блог на поддомене; раздел сайта без доступа = ручная публикация, сохраненный адрес успехом не считается.
   */
  const publishConnection = (): PublishConnection => {
    const site = state.site;
    const pc = publishConnectionCore();
    // что мешает статьям выходить самим и есть ли что проверять (как publish_connection.status на сервере)
    const checkable = Boolean(site) && pc.kind !== "tilda" && ((wpAccess.status !== "not_connected" && wpAccess.status !== "revoked") || repoAccess.status !== "none" || Boolean(blog?.enabled && site?.blog_place !== "path"));
    return { ...pc, publisher: "on", merge: pc.kind === "repo" && repoAccess.status !== "none" ? (repoAccess.auto_merge ? "auto" : "manual") : null, checkable, tilda_ready: false, blog_host: blog?.enabled && blog.verified ? blog.host : null };
  };
  // как release_stop.reason на сервере
  const mockStop = params.get("mock_stop");
  const releaseStop = (): ReleaseStop | null => {
    if (mockStop === "index") return "index"; // ?mock_stop=index: запрет новых статей
    const pc = publishConnection();
    if (pc.state === "team_pending" && pc.format_wait !== "article" && pc.format_wait !== "confirm") return "setup";
    if (pc.state !== "connected") return "place";
    return pc.merge === "manual" ? "merge" : null;
  };
  const indexStop = (stopped: ReleaseStop | null): { stopped_index?: IndexStop } =>
    stopped === "index" ? { stopped_index: { why: "share", checking: true, needs_google: false, starts_itself: false, next_check: new Date(Date.now() + 86_400_000).toISOString().slice(0, 10), then_merge: publishConnection().merge === "manual" } } : {};
  const publishConnectionCore = (): PublishConnection => {
    const site = state.site;
    const base = { handoff: handoff?.mode ?? null, handoff_at: handoff?.at ?? null, blog_place: site?.blog_place ?? null, blog_url: site?.blog_url ?? null };
    if (!site) return { state: "action_required", kind: null, reason: "no_site", fix: "no_site", ...base, handoff: null, handoff_at: null };
    const waiting = (kind: PublishConnection["kind"], reason: string, fix = reason): PublishConnection => ({
      state: handoff?.mode === "agent" || handoff?.mode === "developer" ? "developer_pending" : "action_required", kind, reason, fix, ...base,
    });
    if (wpAccess.status !== "not_connected" && wpAccess.status !== "revoked") {
      if (site.engine !== "wordpress") return { state: "error", kind: "blog", reason: "engine_changed", fix: "engine_changed", ...base };
      return wpAccess.status === "connected" ? { state: "connected", kind: "wordpress", reason: null, fix: null, ...base } : { state: "error", kind: "wordpress", reason: "needs_attention", fix: wpAccess.reason ?? "wp_needs_attention", ...base };
    }
    if (repoAccess.status !== "none") {
      if (site.blog_place === "subdomain" || site.blog_place === "none") return { state: "error", kind: "repo", reason: "place_conflict", fix: "place_conflict", ...base };
      if (repoAccess.status === "active") return { state: "connected", kind: "repo", reason: null, fix: null, ...base };
      if (repoAccess.status === "no_format") return { state: "team_pending", kind: "repo", reason: "format_pending", fix: null, format_wait: !repoAccess.proposal ? "study" : repoAccess.proposal.confidence === "high" ? (repoAccess.proposal.stale ? "study" : "confirm") : repoAccess.proposal.needs_article ? "article" : "team", ...base };
      return { state: "error", kind: "repo", reason: "needs_attention", fix: repoAccess.reason ?? "repo_needs_action", ...base };
    }
    if (blog?.enabled && site.blog_place !== "path") {
      return blog.verified ? { state: "connected", kind: "blog", reason: null, fix: null, ...base } : waiting("blog", "no_access", "dns_pending");
    }
    const kind = site.engine === "wordpress" ? "wordpress" : site.engine === "static" && site.blog_place !== "subdomain" && site.blog_place !== "none" ? "repo" : "blog";
    if (kind === "blog" && !site.blog_place) return waiting("blog", "place_unknown");
    if (kind === "blog" && site.blog_place === "path") return { state: handoff?.mode === "agent" || handoff?.mode === "developer" ? "developer_pending" : "manual", kind: "blog", reason: "manual_section", fix: null, ...base };
    return waiting(kind, "no_access");
  };
  const blogView = (): BlogView => {
    const url = state.site?.url ?? null;
    const domain = url ? url.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/.*$/, "") : null;
    if (!blog)
      return { configured: false, state: "not_configured", version: null, site_url: url, suggested_host: domain ? `blog.${domain}` : null, enabled: false, host: null, description: "", metrika_id: null, indexable: true, records: null, primary_records: "a_txt", ownership: { verified: false, verified_at: null, method: null }, dns: { status: null, problems: [], checked_at: null }, issues: [] };
    const seen = blog.checks > 0;
    return {
      configured: true,
      state: !blog.enabled ? "disabled" : blog.verified ? "ready" : "unverified",
      version: null, // демо в одном окне: сверять не с чем
      site_url: url,
      suggested_host: domain ? `blog.${domain}` : null,
      enabled: blog.enabled,
      host: blog.host,
      description: blog.description,
      metrika_id: blog.metrika_id,
      indexable: blog.indexable,
      records: {
        cname: { type: "CNAME", name: blog.host, value: "0123456789abcdef0123456789abcdef.b.echo-ai.tech." },
        a: { type: "A", name: blog.host, value: "159.194.252.11" },
        txt: { type: "TXT", name: `_echo-blog.${blog.host}`, value: "echo-blog-verify=0123456789abcdef0123456789abcdef" },
      },
      primary_records: "cname",
      ownership: { verified: blog.verified, verified_at: blog.verified ? NOW : null, method: blog.verified ? "cname" : null },
      dns: { status: blog.verified ? "ok" : seen ? "problem" : null, problems: !blog.verified && seen ? ["a_missing"] : [], checked_at: seen ? NOW : null },
      issues: [],
      record_overdue: false,
      opens_https: false,
    };
  };
  const wmView = (): WebmasterStatus => {
    const site = state.site?.url ?? null;
    const uin = "demo0123456789";
    return {
      site,
      host_id: wm.host_id,
      host_url: wm.host_id ? `https://${wm.host_id.split(":")[1]}` : null,
      host_mismatch: false,
      state: wm.host_id ? wm.step : null,
      method: wm.method ?? null,
      fail_reason: null,
      fail_text: null,
      checked_at: wm.host_id ? new Date().toISOString() : null,
      instructions:
        wm.host_id && wm.step !== "verified"
          ? {
              META_TAG: { where: "в блок head главной страницы", code: `<meta name="yandex-verification" content="${uin}" />` },
              HTML_FILE: { where: "в корень сайта", file_name: `yandex_${uin}.html`, url: `${site ?? ""}/yandex_${uin}.html`, content: `<html><body>Verification: ${uin}</body></html>` },
              DNS: { where: "TXT-запись домена", record_type: "TXT", value: `yandex-verification: ${uin}` },
            }
          : null,
    };
  };

  // Финансы (Issue #69): чтение суперадмину, изменения со свежим входом; клиенты для разметки из демо оплат.
  const ledger = createLedgerMock(needSuper, () => {
    needSuper();
    if (state.reauth) throw new ApiRequestError("reauth_required", 403);
  }, () => demoFin.clients.map((c) => ({ id: c.id, name: c.name })));

  async function readSitePlan(): Promise<SitePlanState> {
    need();
    await delay(150);
    const stale = !!state.plan && !!state.site && state.plan.site_url !== state.site.url;
    return { site: state.site?.url ?? null, running: false, started_at: state.plan?.built_at ?? null, finished_at: state.plan?.built_at ?? null, plan: state.plan, outdated: stale, retry_after: 0, waiting: !!state.site && !state.plan };
  }
  async function startSitePlan(): Promise<SitePlanState> {
    need();
    if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
    if (!state.site) throw new ApiRequestError("no_site", 409);
    await delay(900);
    state.plan = demoPlan(state.site.url);
    save();
    return { site: state.site.url, running: false, started_at: NOW, finished_at: NOW, plan: state.plan, outdated: false, retry_after: 0, waiting: false };
  }

  /** Результаты по вышедшим статьям (общие для списка «Вышли» и карточки статьи). Числа демонстрационные. */
  const buildPublishedResults = (): PublishedResults => {
    const DAY = 86_400_000;
    const yandexWindows = (day: number, today: number, early: boolean): NonNullable<PublishedResultItem["yandex_windows"]> => {
      const iso = (t: number) => new Date(t).toISOString().slice(0, 10);
      const make = (len: number): YandexWindow => {
        const base = { from: iso(day), to: iso(day + (len - 1) * DAY), impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Яндекс Вебмастер" };
        if (early) return { ...base, status: "too_early" };
        if (day + (len + 3) * DAY > today) return { ...base, status: "pending", ready_on: iso(day + (len + 3) * DAY) };
        return { ...base, status: "ok", impressions: len === 7 ? 96 : 310, clicks: len === 7 ? 4 : 12, ctr: 3.9, position: 9.6, fetched_at: new Date(today).toISOString() };
      };
      return { after7: make(7), after28: make(28) };
    };
    const iso = (t: number) => new Date(t).toISOString().slice(0, 10);
    const today = Date.parse(iso(Date.now()));
    const items: PublishedResultItem[] = [];
    for (const a of state.articles) {
      if (a.status !== "published") continue;
      const m = state.manual[a.id];
      const at = m?.at ?? a.publish_at;
      if (!at) continue;
      const day = Date.parse(at.slice(0, 10));
      const age = Math.round((today - day) / DAY);
      const early = age < 14;
      const range: Record<ResultSpan, [number, number]> = {
        after7: [day, day + 6 * DAY], after28: [day, day + 27 * DAY],
        before7: [day - 7 * DAY, day - DAY], before28: [day - 28 * DAY, day - DAY],
      };
      const windows = {} as Record<ResultSpan, ResultWindow>;
      for (const span of ["before7", "after7", "before28", "after28"] as ResultSpan[]) {
        const [from, to] = range[span];
        const base = { from: iso(from), to: iso(to), impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console" };
        const readyOn = to + 4 * DAY;
        if (early) windows[span] = { ...base, status: "too_early" };
        else if (readyOn > today) windows[span] = { ...base, status: "pending", ready_on: iso(readyOn) };
        else if (span.startsWith("before")) windows[span] = { ...base, status: "no_rows", fetched_at: new Date(readyOn).toISOString() }; // страницы до выхода не было
        else windows[span] = { ...base, status: "ok", impressions: 420, clicks: 18, ctr: 4.29, position: 12.4, fetched_at: new Date(readyOn).toISOString() };
      }
      items.push({
        publication_id: `p-${a.id}`, article_id: a.id, url: m?.url ?? `https://ventprom.example/${a.slug}/`, published_on: iso(day), age_days: age, too_early: early,
        indexing: { source: "Яндекс Вебмастер", state: "in_search", checked_at: new Date(today).toISOString() },
        windows,
        yandex_windows: yandexWindows(day, today, early),
      });
    }
    return { google: "ok", yandex: "ok", min_age_days: 14, items };
  };

  const clientPages = demoPageEditApi(() => true, true);
  const clientMerge = demoPageMergeApi(() => true, true);
  const clientOld = demoOldPostsApi();
  return {
    ...ledger,
    startLogin: async () => `${location.origin}/?mock_login=1`,
    authMethods: async () => {
      await delay(80);
      return { yandex: true, email: emailMethods, password: emailMethods };
    },
    startEmailLogin: (email: string) => startCode(email, false),
    async verifyEmailLogin(code: string, offer: boolean) {
      const pending = state.pendingEmail;
      const email = await checkCode(code, false);
      const known = state.account.email === email;
      if (!known && !offer) {
        state.pendingEmail = pending; // верный код не гасим, как сервер
        save();
        throw new ApiRequestError("offer_required", 400);
      }
      state.signedIn = true;
      state.account = known ? { ...state.account, email } : { email, yandexLinked: false };
      // Вошли по почте: Метрика и Вебмастер еще не подключены.
      if (!known) state.connection = { provider: "yandex", status: "not_connected", scopes: [], updated_at: null };
      save();
      return { created: !known, password_offer: !state.account.password };
    },
    async loginPassword(email: string, password: string) {
      await delay(200);
      if (!emailMethods) throw new ApiRequestError("password_login_disabled", 404);
      if (!EMAIL_RE.test(email)) throw new ApiRequestError("bad_email", 422);
      if (/ratelimited/.test(email)) throw new ApiRequestError("rate_limited", 429, { retry_after: 600 });
      // Демо: подходит заданный в демо пароль или «демо пароль 2026» для любого адреса.
      const ok = password === (state.account.password ?? "") || password === "демо пароль 2026";
      if (!ok) throw new ApiRequestError("bad_credentials", 400);
      state.signedIn = true;
      if (state.account.email !== email.toLowerCase()) state.account = { email: email.toLowerCase(), yandexLinked: false, password };
      save();
    },
    async setStartPage(page) {
      await delay(120);
      need();
      if (state.scenario !== "admin" && state.scenario !== "staff") throw new ApiRequestError("admin_only", 403);
      state.startPage = page;
      save();
    },
    async loginMethods() {
      need();
      await delay(80);
      const a = state.account;
      return {
        yandex: { linked: a.yandexLinked, login: a.yandexLinked ? "ivan.petrov" : null },
        email: { address: a.email },
        password: { set: !!a.password, set_at: a.password ? a.passwordAt ?? NOW : null },
        available: { email: emailMethods, password: emailMethods },
        password_needs_totp: false,
        fresh_until: state.reauth ? null : new Date(Date.now() + 10 * 60_000).toISOString(),
        can_unlink: { yandex: a.yandexLinked && !!a.email, email: !!a.email && a.yandexLinked },
      };
    },
    async setPassword(password: string, currentPassword?: string) {
      need();
      await delay(250);
      const a = state.account;
      if (!a.email) throw new ApiRequestError("email_required", 409);
      if (password.length < 10) throw new ApiRequestError("password_short", 422);
      if (password.length > 128) throw new ApiRequestError("password_long", 422);
      if (/^(.)\1+$/.test(password) || password === "1234567890") throw new ApiRequestError("password_weak", 422);
      if (a.password && currentPassword && currentPassword !== a.password) throw new ApiRequestError("bad_password", 400);
      if (state.reauth && !(a.password && currentPassword)) throw new ApiRequestError("reauth_required", 403);
      a.password = password;
      a.passwordAt = new Date().toISOString();
      const ended = (state.otherSessions ?? ["s2"]).length;
      state.otherSessions = [];
      save();
      return { sessions_ended: ended };
    },
    async removePassword(currentPassword?: string) {
      need();
      await delay(150);
      const a = state.account;
      if (!a.password) throw new ApiRequestError("no_password", 409);
      if (currentPassword && currentPassword !== a.password) throw new ApiRequestError("bad_password", 400);
      if (state.reauth && !currentPassword) throw new ApiRequestError("reauth_required", 403);
      a.password = null;
      a.passwordAt = null;
      save();
      return { sessions_ended: 0 };
    },
    async unlinkYandex() {
      need();
      await delay(150);
      if (state.reauth) throw new ApiRequestError("reauth_required", 403);
      if (!state.account.email) throw new ApiRequestError("last_method", 409);
      state.account.yandexLinked = false;
      save();
      return { sessions_ended: 0 };
    },
    async unlinkEmail() {
      need();
      await delay(150);
      if (state.reauth) throw new ApiRequestError("reauth_required", 403);
      if (!state.account.yandexLinked) throw new ApiRequestError("last_method", 409);
      state.account = { ...state.account, email: null, password: null, passwordAt: null };
      save();
      return { sessions_ended: 0 };
    },
    async listSessions() {
      need();
      await delay(100);
      const others = state.otherSessions ?? ["s2"];
      return [
        { id: "s1", current: true, method: state.account.yandexLinked ? "yandex" : "email", device: "Chrome, Windows", created_at: NOW, last_seen_at: new Date().toISOString() },
        ...others.map((id) => ({ id, current: false, method: "password", device: "Safari, iPhone", created_at: NOW, last_seen_at: NOW })),
      ];
    },
    async endSession(id: string) {
      need();
      await delay(100);
      if (id === "s1") throw new ApiRequestError("current_session", 409);
      state.otherSessions = (state.otherSessions ?? ["s2"]).filter((x) => x !== id);
      save();
    },
    startAccountEmail(email: string) {
      need();
      return startCode(email, true);
    },
    async verifyAccountEmail(code: string) {
      need();
      const email = await checkCode(code, true);
      if (/^taken@/.test(email)) throw new ApiRequestError("merge_needs_support", 409);
      state.account.email = email;
      save();
      return { merged: /^merge@/.test(email) };
    },
    async linkYandex() {
      need();
      await delay(100);
      if (state.account.yandexLinked) throw new ApiRequestError("already_linked", 409);
      state.account.yandexLinked = true;
      save();
      return `${location.origin}/settings?linked=yandex`;
    },
    async me(): Promise<Me | null> {
      await delay(120);
      if (!state.signedIn) return null;
      const main = { id: MAIN_ID, name: state.projectNames?.c1 ?? "ВентПром", site_url: state.site?.url ?? null };
      const all = [main, ...state.extraProjects];
      // сайты, где у сотрудника членства нет: общий сайт команды и клиент коллеги
      const staffDemo = state.scenario === "admin" || state.scenario === "staff";
      const viewed = [...(staffDemo && state.teamId === "team-demo" ? [{ id: "team-demo", name: "Общий проект", site_url: "https://team.example" }] : []),
        ...(staffDemo && state.led ? [{ id: "led-demo", name: "Клиент коллеги", site_url: "https://colleague.example" }] : [])]
        .find((p) => p.id === state.currentProject);
      const now = viewed ?? all.find((p) => p.id === state.currentProject) ?? main;
      const role = state.scenario === "member" ? "member" : "owner";
      const promotion = demoPromotion(params.get("mock_promotion"), role, now.id === main.id);
      const team = state.scenario === "admin" || state.scenario === "staff" ? state.teamId : null;
      const projects: Project[] = all.map((p) => ({
        id: p.id, name: p.name, slug: p.id === MAIN_ID ? "ventprom" : p.id, role, site_url: p.site_url,
        current: p.id === now.id, ...(team === p.id ? { team_shared: true } : {}),
        ...(p.id === main.id && promotion ? { promotion } : {}),
      }));
      if (team === "team-demo") projects.unshift({ id: team, name: "Общий проект", slug: "team-demo",
        site_url: "https://team.example", role: "team_viewer", team_shared: true, current: now.id === team });
      // ?mock_led=1: сайт другого администратора, только просмотр (решение 1442)
      if (state.led && (state.scenario === "admin" || state.scenario === "staff"))
        projects.push({ id: "led-demo", name: "Клиент коллеги", slug: "led-demo", site_url: "https://colleague.example", role: "team_viewer", lead: "Анна", current: now.id === "led-demo" },
          { id: "test-demo", name: "Проба", slug: "test-demo", site_url: "https://test.example", role: "owner", test: true, current: false });
      return {
        user: { id: "u1", display_name: "Иван Петров", yandex_login: state.account.yandexLinked ? "ivan.petrov" : null, email: state.account.email, yandex_linked: state.account.yandexLinked },
        client: { id: now.id, name: now.name, slug: now.id === MAIN_ID ? "ventprom" : now.id, site_off: now.id === MAIN_ID ? siteOff : null },
        projects,
        platform_role: state.scenario === "admin" ? "super_admin" : state.scenario === "staff" ? "admin" : "client",
        membership_role: state.scenario === "member" || viewed ? "member" : "owner",
        // ?mock_seat=1: клиент вошел в кабинет, который ведет сотрудник (member смотрит глазами клиента, staff глазами сотрудника)
        ...(params.get("mock_seat") === "1" ? { decides: state.scenario === "member" } : {}),
        ...(viewed ? { view_only: true } : {}),
        // много сайтов сотрудника: «Подключения» показывают то же, что строка сводки
        connections: params.get("mock_many") === "agency" && !viewed && now.id !== main.id && DEMO_SITES[(all.indexOf(now) - 1) % DEMO_SITES.length].services.yandex === "off"
          ? [] : state.google ? [state.connection, state.google] : [state.connection],
        google_available: state.googleMode !== "off",
        google_site_add: state.googleMode === "add",
        google_offered: state.googleMode === "off" ? [] : state.googleMode === "gsc" ? ["gsc"] : ["gsc", "ga4"],
        google_capabilities: googleCapabilities(state.google),
        site: now.id === MAIN_ID ? (state.site ? { ...state.site, repo_kept: repoAccess.status !== "none" } : null) : now.site_url ? { url: now.site_url, engine: "unknown", metrika_counter_id: null, webmaster_host_id: null } : null,
        support: null,
        admin_sections: state.scenario === "admin" ? [...ALL_SECTIONS] : state.scenario === "staff" ? [...STAFF_SECTIONS] : [],
        start_page: state.startPage ?? null,
        // демо: приложение-аутентификатор считается подключенным, код в этой сессии введен
        admin_mfa: state.scenario === "admin" || state.scenario === "staff" ? (codeNeeded ? "verify" : "ok") : null,
      };
    },
    async teamSetting() {
      need();
      if (state.scenario !== "admin") throw new ApiRequestError("super_admin_only", 403);
      return { project_id: state.teamId ?? null };
    },
    async setTeamProject(id) {
      await this.teamSetting();
      if (id && !(await this.me())?.projects?.some((p) => p.id === id && p.role === "owner" && p.site_url))
        throw new ApiRequestError("project_not_found", 404);
      state.teamId = id;
      save();
      return { project_id: id };
    },
    async listProjects() {
      need();
      await delay(80);
      const me = (await this.me()) as Me;
      return { projects: me.projects ?? [], current: me.client.id, limit: 10 };
    },
    async sitesOverview() {
      need();
      await delay(120);
      if (params.get("mock_sites") === "error") throw new ApiRequestError("server_error", 500);
      const me = (await this.me()) as Me;
      const main = me.connections.find((c) => c.provider === "yandex")?.status === "connected";
      const google = me.connections.find((c) => c.provider === "google")?.status === "connected";
      // подключенная в демо группа видна и в строке списка
      const bot = <T extends SiteSummary>(row: T): T => typeof state.reportGroups?.[row.id] === "string"
        ? { ...row, report: { auto: state.reportGroups[row.id] === "on", sent_at: null, problem: null } } : row;
      return (me.projects ?? []).filter((p) => p.role !== "team_viewer" || p.lead).map((p) => withPackage(bot(((): SiteSummary => {
        if (p.lead) return { id: p.id, ...DEMO_SITES[0] };
        const other = state.extraProjects.findIndex((x) => x.id === p.id);
        if (!p.site_url) return { id: p.id, ...demoSite("act", "add_site", "off", "off", "off") };
        if (other >= 0) return { id: p.id, ...DEMO_SITES[other % DEMO_SITES.length] };
        return { id: p.id, ...(main ? demoFacts(demoSite("run", "ok", "on", google ? "on" : "off", "on"), 71, 820, 5.2) : demoSite("act", "ask_access", "off", "off", "off")) };
      })())));
    },
    async siteSummary(id) {
      return (await this.sitesOverview()).find((x) => x.id === id) ?? null;
    },
    async siteConnections(id) {
      need();
      await delay(150);
      const site = (await this.sitesOverview()).find((x) => x.id === id) ?? (id === "team-demo" ? { id, ...DEMO_SITES[0] } : undefined);
      const project = ((await this.me()) as Me).projects?.find((p) => p.id === id);
      if (!site || !project) throw new ApiRequestError("project_not_found", 404);
      const host = project.site_url?.replace(/^https?:\/\//, "") ?? null, at = new Date(Date.now() - 86_400_000).toISOString(), s = site.services;
      const row = (key: SiteConnection["key"], state: SiteServiceState, name: string | null, kind: string | null = null, checked: SiteConnection["checked"] = "access", url: string | null = null): SiteConnection => {
        const off = state === "off";
        return { key, state, name: off ? null : name, kind: off ? null : kind, checked_at: off || key === "site" || key === "notify" ? null : at, checked: off || key === "site" || key === "notify" ? null : checked, note: null, optional: key === "ga4" || (key === "notify" && off), url: off ? null : url, autopost: off || (key !== "telegram" && key !== "vk") ? null : true };
      };
      return [
        row("metrika", s.yandex, "10000001", null, "data"), row("webmaster", s.yandex, host, null, "data"), row("gsc", s.google, host), row("ga4", "off", null),
        row("site", s.site, null, "wordpress", null, project.site_url ?? null), row("telegram", s.telegram, "Новости компании", null, "access", "https://t.me/example_news"), row("vk", s.vk, "Сообщество", null, "access", "https://vk.com/club1"),
        { ...row("dzen", dzenUrls.get(telegramKey()) ? "on" : "off", dzenUrls.get(telegramKey())?.replace("https://", "") ?? null, null, null, dzenUrls.get(telegramKey()) ?? null), checked_at: null, optional: !dzenUrls.get(telegramKey()) },
        ...(project.role === "owner" ? [row("notify", s.telegram === "on" ? "on" : "off", "личный чат", null, null)] : []),
      ];
    },
    async siteReport(id) {
      need();
      await delay(150);
      const site = (await this.sitesOverview()).find((x) => x.id === id);
      const project = ((await this.me()) as Me).projects?.find((p) => p.id === id);
      if (!site || !project) throw new ApiRequestError("project_not_found", 404);
      const linked = state.reportGroups?.[id] === "on" || (state.reportGroups?.[id] === undefined && site.report?.auto === true);
      const chats: SiteReportChat[] = linked ? [{ id: `${id}-chat`, type: "supergroup", title: "Клиент и Echo AI", weekly: true, monthly: true, state: "active", sent: null, ...state.siteReports?.[id] }] : [];
      if (!site.visits) {
        const connected = site.services.yandex === "on", now = new Date();
        const day = (n: number) => new Date(now.getTime() + (n - ((now.getUTCDay() + 6) % 7)) * 86_400_000).toISOString().slice(0, 10);
        return { week_start: null, week_end: null, lines: [], waiting: connected ? "waiting" : "no_sources", expected: connected ? { week_start: day(0), week_end: day(6), ready_on: day(9), first: true } : null, bot: true, chats };
      }
      const v = site.visits, end = new Date(Date.parse(v.week_start) + 6 * 86_400_000).toISOString().slice(0, 10);
      return {
        week_start: v.week_start, week_end: end, waiting: null, bot: true,
        lines: ["Echo AI: отчет за неделю", `Сайт: ${project.site_url}`, "Числа по всему сайту, не только по нашим статьям.",
          "Показы в поиске Яндекса: 12 480, было 11 020, +13,2 %", "Клики из поиска Яндекса: 386, было 341, +13,2 %",
          `Визиты без роботов (Метрика): ${v.count}, было ${v.before}${v.pct === null ? " (мало для процентов)" : `, ${v.pct > 0 ? "+" : ""}${v.pct} %`}`,
          "Наши статьи Echo AI: вышло за неделю 2, всего 14", "Google: в кабинете"],
        chats,
      };
    },
    async siteReportPdf() {
      need();
      await delay(150);
      return new Blob(["%PDF-1.4 demo"], { type: "application/pdf" });
    },
    async sendSiteReport(id) {
      need();
      await delay(150);
      if (state.siteReports?.[id]?.sent) throw new ApiRequestError("already_queued", 409);
      (state.siteReports ??= {})[id] = { ...(state.siteReports?.[id] ?? { monthly: true }), weekly: true, sent: "pending" };
      save();
      return { now: true };
    },
    async sendReportSample() {
      need();
      await delay(150);
      return { now: true };
    },
    async chooseReports(id, _chatId, choice) {
      need();
      await delay(150);
      (state.siteReports ??= {})[id] = { ...(state.siteReports?.[id] ?? { sent: null }), ...choice };
      save();
    },
    async chooseReportTopic(id, _chatId, link) {
      need();
      await delay(150);
      const found = /^(?:https?:\/\/)?t\.me\/(?:c\/)?\w+\/(\d+)/.exec(link.trim());
      if (link.trim() && !found) throw new ApiRequestError("topic_link_bad", 422);
      const thread_id = found && found[1] !== "1" ? Number(found[1]) : null;
      (state.siteReports ??= {})[id] = { ...(state.siteReports?.[id] ?? { weekly: true, monthly: true, sent: null }), thread_id };
      save();
      return { thread_id };
    },
    async connectReportGroup(id) {
      need();
      await delay(150);
      (state.reportGroups ??= {})[id] = 0;
      save();
      return { id, link: "https://t.me/echo_ai_demo_bot?startgroup=demo", expires_at: new Date(Date.now() + 30 * 60_000).toISOString() };
    },
    async reportGroupState(id) {
      need();
      await delay(150);
      const polls = state.reportGroups?.[id];
      if (typeof polls === "number") {
        state.reportGroups![id] = polls >= 1 ? "on" : polls + 1;
        if (polls >= 1) (state.siteReports ??= {})[id] = { weekly: true, monthly: true, sent: null };
        save();
      }
      return state.reportGroups?.[id] === "on" ? { state: "connected", chat: { type: "group", title: "Клиент и Echo AI" } } : { state: "waiting", chat: null };
    },
    async disconnectReportChat(id) {
      need();
      await delay(150);
      (state.reportGroups ??= {})[id] = "off";
      delete state.siteReports?.[id];
      save();
    },
    async createProject(input) {
      need();
      await delay(120);
      const name = input.name.trim();
      if (!name || name.length > 200) throw new ApiRequestError("bad_name", 422);
      if (state.extraProjects.length >= 9) throw new ApiRequestError("project_limit", 409);
      const site_url = input.site_url?.trim() ? "https://" + input.site_url.trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "").toLowerCase() : null;
      const taken = [state.site?.url, ...state.extraProjects.map((p) => p.site_url)];
      if (site_url && taken.includes(site_url)) throw new ApiRequestError("project_exists", 409);
      const project = { id: `p${state.extraProjects.length + 2}`, name, site_url };
      state.extraProjects.push(project);
      state.currentProject = project.id;
      save();
      return { id: project.id, name, slug: project.id, role: "owner" as const, site_url, current: true };
    },
    async selectProject(id) {
      need();
      await delay(60);
      const me = (await this.me()) as Me;
      const found = (me.projects ?? []).find((p) => p.id === id);
      if (!found) throw new ApiRequestError("project_not_found", 404);
      state.currentProject = id;
      save();
      return { ...found, current: true };
    },
    async renameProject(id, name) {
      need();
      await delay(80);
      const clean = name.trim();
      if (!clean || clean.length > 200) throw new ApiRequestError("bad_name", 422);
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (id === MAIN_ID) (state.projectNames ??= {}).c1 = clean;
      else {
        const p = state.extraProjects.find((x) => x.id === id);
        if (!p) throw new ApiRequestError("project_not_found", 404);
        p.name = clean;
      }
      save();
      const me = (await this.me()) as Me;
      return (me.projects ?? []).find((p) => p.id === id) as NonNullable<Me["projects"]>[number];
    },
    async logout() {
      await delay(80);
      state.signedIn = false;
      save();
    },
    async logoutAll() {
      await delay(80);
      state.signedIn = false;
      save();
    },
    // демо: в браузере только один аккаунт, сменить не на что (смена работает с настоящим API)
    async browserAccounts() {
      await delay(60);
      if (!state.signedIn) return [];
      const role = state.scenario === "admin" ? "super_admin" : state.scenario === "staff" ? "admin" : "client";
      return [{ key: "0".repeat(20), name: "Иван Петров", hint: state.account.yandexLinked ? "iv•••" : null, role, method: "yandex", current: true }];
    },
    async switchAccount() {
      await delay(60);
      throw new ApiRequestError("account_not_found", 404);
    },
    async logoutBrowser() {
      await delay(80);
      state.signedIn = false;
      save();
    },
    async getDeletionRequest(): Promise<DeletionState> {
      need();
      await delay(100);
      return demoDeletionState();
    },
    async sendHelp(): Promise<{ number: number }> {
      need();
      await delay(200);
      if (state.scenario === "failing") throw new ApiRequestError("help_unavailable", 503);
      return { number: ++demoHelpNumber };
    },
    async requestDeletion(confirm: string): Promise<DeletionState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (confirm.trim().toLowerCase() !== "удалить") throw new ApiRequestError("confirm_required", 400);
      if (demoDeletion && (demoDeletion.status === "new" || demoDeletion.status === "approved")) throw new ApiRequestError("already_requested", 409);
      await delay(150);
      demoDeletion = { status: "new", created_at: NOW, due_on: "2026-12-25", decided_at: null, note: null, can_withdraw: true };
      return demoDeletionState();
    },
    async withdrawDeletion(): Promise<DeletionState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!demoDeletion || demoDeletion.status !== "new") throw new ApiRequestError("not_found", 404);
      await delay(100);
      demoDeletion = { ...demoDeletion, status: "withdrawn", can_withdraw: false };
      return demoDeletionState();
    },
    async listAttention(): Promise<AdminAttention> {
      needAdmin();
      await delay(120);
      const c = (st: string) => demoAttentionPubs.filter((p) => p.status === st);
      return {
        publications: demoAttentionPubs,
        articles: demoAttentionArticles,
        files: demoBlogFiles,
        formats: demoFormats(),
        exhausted: [],
        old_prices: demoOldPrices,
        counts: {
          unknown: c("unknown").length,
          unknown_needs_human: c("unknown").filter((p) => p.needs_human).length,
          failed: c("failed").length,
          awaiting_needs_human: c("awaiting").filter((p) => p.needs_human).length,
          revision_requested: demoAttentionArticles.filter((a) => a.status === "revision_requested").length,
          rejected: demoAttentionArticles.filter((a) => a.status === "rejected").length,
          blog_files: demoBlogFiles.length,
          formats: demoFormats().length,
        },
        limit: 200,
      };
    },
    async decidePublication(clientId: string, publicationId: string, outcome: AttentionOutcome, url?: string, confirmed?: boolean) {
      needFresh();
      await delay(120);
      const p = demoAttentionPubs.find((x) => x.client_id === clientId && x.id === publicationId);
      if (!p) throw new ApiRequestError("not_found", 404);
      if (outcome === "not_published" && !confirmed) throw new ApiRequestError("confirm_required", 400);
      if (outcome === "published" && url && !/^https:\/\//.test(url)) throw new ApiRequestError("invalid_url", 400);
      demoAttentionPubs = demoAttentionPubs.filter((x) => x.id !== publicationId);
      return { status: outcome === "published" ? "published" : outcome === "failed" ? "failed" : "queued" };
    },
    async decideBlogFile(fileId: string, outcome: BlogFileOutcome, confirmed?: boolean) {
      needFresh();
      await delay(120);
      if (outcome !== "approve" && outcome !== "reject") throw new ApiRequestError("bad_outcome", 400);
      if (!demoBlogFiles.some((f) => f.id === fileId)) throw new ApiRequestError("not_found", 404);
      if (outcome === "approve" && !confirmed) throw new ApiRequestError("confirm_required", 409);
      demoBlogFiles = demoBlogFiles.filter((f) => f.id !== fileId);
      return { status: outcome === "approve" ? "approved" : "rejected" };
    },
    async retryPublication(clientId: string, publicationId: string, confirmed?: boolean) {
      needFresh();
      await delay(120);
      const p = demoAttentionPubs.find((x) => x.client_id === clientId && x.id === publicationId);
      if (!p) throw new ApiRequestError("not_found", 404);
      if (p.actions.includes("retry_confirmed") && !confirmed) throw new ApiRequestError("confirm_required", 400);
      demoAttentionPubs = demoAttentionPubs.filter((x) => x.id !== publicationId);
      return { status: "queued" };
    },
    async confirmPrices(_clientId: string, publicationId: string, prices: string) {
      needFresh();
      await delay(120);
      if (!demoOldPrices.some((p) => p.id === publicationId && p.prices === prices)) throw new ApiRequestError("not_waiting", 409);
      demoOldPrices = demoOldPrices.filter((p) => p.id !== publicationId);
    },
    async listManualMarks() {
      await delay(120);
      return demoManualMarks;
    },
    async undoManualMark(_clientId: string, publicationId: string, reason: string) {
      needFresh();
      await delay(120);
      if (!reason.trim()) throw new ApiRequestError("reason_required", 400);
      if (!demoManualMarks.some((m) => m.id === publicationId)) throw new ApiRequestError("not_marked", 409);
      demoManualMarks = demoManualMarks.filter((m) => m.id !== publicationId);
      return { status: "pending", sent_channels: ["tg" as const] };
    },
    async downloadRevisions(clientId: string): Promise<Blob> {
      needFresh();
      await delay(120);
      const list = demoAttentionArticles.filter((a) => a.client_id === clientId);
      return new Blob([list.map((a) => `## ${a.title}\n\n${a.comment_pii.length ? "(комментарий не выгружен: персональные данные)" : a.comment}\n`).join("\n")], { type: "text/markdown" });
    },
    async listDeletionRequests(status?: DeletionStatus): Promise<AdminDeletionList> {
      needAdmin();
      await delay(120);
      const counts = { new: 0, approved: 0, done: 0, declined: 0, withdrawn: 0 };
      for (const d of demoAdminDeletions) counts[d.status] += 1;
      return { counts, response_working_days: 10, can_decide: state.scenario === "admin", items: demoAdminDeletions.filter((d) => !status || d.status === status) };
    },
    async decideDeletion(id: string, decision: "approve" | "decline", note: string): Promise<AdminDeletion> {
      needFresh();
      const i = demoAdminDeletions.findIndex((d) => d.id === id);
      if (i < 0) throw new ApiRequestError("not_found", 404);
      if (demoAdminDeletions[i].status !== "new") throw new ApiRequestError("bad_transition", 409);
      if (decision === "decline" && !note.trim()) throw new ApiRequestError("reason_required", 400);
      await delay(120);
      const approved = decision === "approve";
      demoAdminDeletions[i] = {
        ...demoAdminDeletions[i],
        status: approved ? "approved" : "declined",
        decided_at: NOW,
        note: note.trim() || null,
        overdue_from: null,
        decision_due_on: approved ? demoAdminDeletions[i].decision_due_on : null,
        hold: approved ? { reason: "deletion_approved", level: "full", stopped: [...ALL_HOLD], running: [] } : null,
      };
      return demoAdminDeletions[i];
    },
    async reopenDeletion(id: string): Promise<AdminDeletion> {
      needFresh();
      const i = demoAdminDeletions.findIndex((d) => d.id === id);
      if (i < 0) throw new ApiRequestError("not_found", 404);
      if (demoAdminDeletions[i].status !== "approved") throw new ApiRequestError("bad_transition", 409);
      await delay(120);
      demoAdminDeletions[i] = {
        ...demoAdminDeletions[i],
        status: "new",
        decided_at: null,
        note: null,
        overdue_from: "2026-12-26",
        hold: { reason: "deletion_request", level: "light", stopped: ["publisher", "site_edit", "indexnow", "generation", "import"], running: ["metrika", "webmaster", "google", "article_results", "token_health", "notify", "reports"] },
      };
      return demoAdminDeletions[i];
    },
    async startSupport(): Promise<void> {
      await delay(100); // демо: режим поддержки показывается только на настоящем сервере
    },
    async endSupport(): Promise<void> {
      await delay(100);
    },
    async getPublishing(): Promise<PublishingState> {
      need();
      await delay(100);
      return publishingView();
    },
    async pausePublishing(reason: string): Promise<PublishingState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!reason.trim()) throw new ApiRequestError("reason_required", 400);
      await delay(100);
      pausedAt = { at: NOW, reason: reason.trim(), by: "client" };
      return publishingView();
    },
    async resumePublishing(): Promise<PublishingState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(100);
      pausedAt = null;
      return publishingView();
    },
    async turnSiteOff(): Promise<SiteOff> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      if (siteOff) throw new ApiRequestError("already_off", 409);
      await delay(100);
      siteOff = { at: NOW };
      return siteOff;
    },
    async turnSiteOn(): Promise<SiteOff> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!siteOff) throw new ApiRequestError("not_off", 409);
      await delay(100);
      siteOff = null;
      return null;
    },
    async startConnect() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(100);
      // Демо: Яндекс «выдал» права сразу, возврат на кабинет с ?connected=1.
      state.connection = { provider: "yandex", status: "connected", scopes, updated_at: NOW };
      save();
      return `${location.origin}/?connected=1`;
    },
    async getBlog(): Promise<BlogView> {
      need();
      await delay(150);
      return blogView();
    },
    async saveBlog(input: BlogInput): Promise<BlogView> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      if (state.site.blog_place === "path" && !input.place) throw new ApiRequestError("place_path", 409);
      await delay(250);
      const domain = state.site.url.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/.*$/, "");
      const raw = input.host.trim().toLowerCase();
      const host = raw.includes(".") ? raw : `${raw}.${domain}`;
      if (!/^[a-z0-9-]+(\.[a-z0-9-]+){2,}$/.test(host) || host.startsWith("www.")) throw new ApiRequestError("bad_host", 422);
      if (!host.endsWith(`.${domain}`)) throw new ApiRequestError("host_not_subdomain", 422);
      if (input.place && state.site.blog_place !== "none") {
        state.site = { ...state.site, blog_place: input.place, blog_url: null };
        save();
      }
      const same = blog?.host === host && blog.enabled;
      blog = { host, description: input.description, metrika_id: input.metrika_id, indexable: input.indexable, enabled: true, checks: same ? blog!.checks : 0, verified: same ? blog!.verified : false };
      return blogView();
    },
    async checkBlog(): Promise<BlogView> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!blog || !blog.enabled) throw new ApiRequestError("no_blog", 409);
      if (state.site?.blog_place === "path") throw new ApiRequestError("place_path", 409);
      await delay(400);
      blog.checks += 1;
      if (blog.checks >= 2) blog.verified = true;
      return blogView();
    },
    async disableBlog(): Promise<BlogView> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(200);
      if (blog) blog = { ...blog, enabled: false, verified: false, checks: 0 };
      return blogView();
    },
    async webmasterStatus(): Promise<WebmasterStatus> {
      need();
      await delay(150);
      return wmView();
    },
    async webmasterAdd(): Promise<WebmasterStatus> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(400);
      const host = state.site.url.replace(/^https?:\/\//, "").replace(/\/.*$/, "");
      wm = { host_id: `https:${host}:443`, step: "not_started" };
      return wmView();
    },
    async webmasterCheck(): Promise<WebmasterStatus> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!wm.host_id) throw new ApiRequestError("no_host", 409);
      await delay(300);
      if (wm.step === "checking") wmDone();
      return wmView();
    },
    async webmasterVerify(method: WebmasterMethod): Promise<WebmasterStatus> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!wm.host_id) throw new ApiRequestError("no_host", 409);
      await delay(300);
      wm.step = "checking";
      wm.method = method;
      return wmView();
    },
    async discover() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(500);
      return discoverFor(state.scenario, state.site);
    },
    async startGoogleConnect() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (state.googleMode === "off") throw new ApiRequestError("not_configured", 503);
      await delay(100);
      // Демо: Google «выдал» права сразу, возврат на кабинет с ?connected=google (или с отказом).
      if (state.googleMode === "denied") return `${location.origin}/?connect_error=denied&provider=google`;
      // Как сервер (решение владельца 19.12.2026): подключение сразу просит Search Console и GA4 на чтение; partial: клиент снял галочку GA4 в Google.
      const scopes = state.googleMode === "partial" || state.googleMode === "gsc" ? [GSC_SCOPE] : [GSC_SCOPE, GA4_SCOPE];
      state.google = { provider: "google", status: "connected", scopes, updated_at: NOW, reason: null, checked_at: null };
      save();
      return `${location.origin}/?connected=google`;
    },
    async getGoogleSiteAdd() {
      need();
      await delay(80);
      return googleAddView(state.googleMode, state.google, state.site);
    },
    async checkGoogleSiteAdd() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(200);
      googleAddDemo += 1;
      if (googleAddDemo > 1 && state.site) {
        state.site = { ...state.site, gsc_site_url: state.site.url.replace(/\/?$/, "/") };
        save();
      }
      return googleAddView(state.googleMode, state.google, state.site);
    },
    async confirmGoogleAccount() {
      need();
      return googleAddView(state.googleMode, state.google, state.site);
    },
    async discoverGoogle() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.google || state.google.status === "revoked") throw new ApiRequestError("not_connected", 409);
      if (state.google.status !== "connected") throw new ApiRequestError("reconnect_needed", 409);
      const now = Date.now();
      if (lastGoogleDiscover && now - lastGoogleDiscover < 15_000) throw new ApiRequestError("rate_limited", 429);
      lastGoogleDiscover = now;
      await delay(500);
      return googleDiscoverFor(state.google, state.googleMode, state.site);
    },
    async saveGoogleSite(input: GoogleSiteInput): Promise<Site> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(250);
      const site: Site = { ...state.site, gsc_site_url: state.site.gsc_site_url ?? null, ga4_property_id: state.site.ga4_property_id ?? null };
      if ("gsc_site_url" in input) {
        const v = input.gsc_site_url || null;
        if (v !== null) {
          const h = googleHost(v);
          const mine = googleHost(site.url);
          if (!/^(sc-domain:[a-z0-9.-]+|https?:\/\/[^\s]+)$/i.test(v)) throw new ApiRequestError("bad_gsc_site", 422);
          if (h !== mine && !(v.startsWith("sc-domain:") && mine.endsWith(`.${h}`))) throw new ApiRequestError("host_mismatch", 422);
        }
        site.gsc_site_url = v;
      }
      if ("ga4_property_id" in input) {
        const v = input.ga4_property_id || null;
        if (v !== null && !/^\d{1,20}$/.test(v)) throw new ApiRequestError("bad_property", 422);
        // как сервер: ресурс чужого сайта и ресурс, которого нет на доступе клиента, не сохраняются (resource_mismatch, Issue #494, #704)
        if (v !== null && v !== site.ga4_property_id && !["123456789", "555000222"].includes(v)) throw new ApiRequestError("resource_mismatch", 422);
        if (v === null || v !== site.ga4_property_id) site.ga4_declined = v === null; // как сервер (#1046)
        site.ga4_property_id = v;
      }
      state.site = site;
      save();
      return site;
    },
    async revokeGoogle() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      const was = state.google !== null && state.google.status !== "revoked";
      state.google = { provider: "google", status: "revoked", scopes: [], updated_at: NOW, reason: null, checked_at: null };
      // как сервер (Issue #502): выбор сайта Search Console и ресурса GA4 стерт вместе с токенами и числами Google
      if (state.site) state.site = { ...state.site, gsc_site_url: null, ga4_property_id: null };
      save();
      if (state.googleMode === "shared") return { google_revoked: false, google_shared: true };
      return { google_revoked: was && state.googleMode !== "unconfirmed" };
    },
    async saveSite(input: SiteInput): Promise<Site> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      if (!/^https?:\/\/[^\s/]+\.[^\s/]+/.test(input.url)) throw new ApiRequestError("invalid_url", 422);
      const { expected, ...given } = input;
      const next = { ...given, metrika_counter_id: given.metrika_counter_id === undefined ? (state.site?.metrika_counter_id ?? null) : given.metrika_counter_id };
      const now = expectedSite(state.site);
      if (expected && Object.entries(expected).some(([k, v]) => now[k as keyof typeof now] !== v)) throw new ApiRequestError("site_changed", 409);
      // Как на сервере: выбор Google сохраняется, пока домен тот же, и снимается при смене домена.
      const sameHost = state.site ? googleHost(state.site.url) === googleHost(input.url) : false;
      // Как на сервере (Issue #603): выбор целей-заявок относится к счетчику; другой или снятый счетчик его сбрасывает.
      const sameCounter = state.site?.metrika_counter_id === next.metrika_counter_id;
      state.site = {
        ...next,
        webmaster_host_id: next.webmaster_host_id === undefined ? (state.site?.webmaster_host_id ?? null) : next.webmaster_host_id,
        gsc_site_url: sameHost ? (state.site?.gsc_site_url ?? null) : null,
        ga4_property_id: sameHost ? (state.site?.ga4_property_id ?? null) : null,
        lead_goal_ids: sameCounter ? (state.site?.lead_goal_ids ?? []) : [],
        lead_goals_state: sameCounter ? (state.site?.lead_goals_state ?? null) : null,
        // как сервер (решение 768): ответ «где выходят статьи» относится к сайту, другой домен спрашивает заново
        blog_place: sameHost ? (state.site?.blog_place ?? null) : null,
        blog_url: sameHost ? (state.site?.blog_url ?? null) : null,
      };
      save();
      return state.site;
    },
    async saveBlogPlace(place: BlogPlace | null, url?: string | null): Promise<Site> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      if (!state.site) throw new ApiRequestError("no_site", 409);
      let blogUrl: string | null = null;
      if (place === null && blog?.enabled) {
        if (blog.verified) throw new ApiRequestError("blog_active", 409);
        blog.enabled = false;
      }
      if (place && place !== "path" && repoAccess.status !== "none") throw new ApiRequestError("repo_active", 409);
      if (place === "path") {
        if (!url?.trim()) throw new ApiRequestError("blog_url_needed", 422);
        if (blog?.enabled && blog.verified) throw new ApiRequestError("blog_active", 409);
        const raw = url.trim();
        const full = raw.startsWith("/") ? state.site.url + raw : /^https?:\/\//i.test(raw) ? raw : "https://" + raw;
        let u: URL;
        try {
          u = new URL(full);
        } catch {
          throw new ApiRequestError("bad_blog_url", 422);
        }
        if (googleHost(u.origin) !== googleHost(state.site.url)) throw new ApiRequestError("blog_url_other_site", 422);
        const path = u.pathname.replace(/\/+$/, "");
        if (!path || u.search || u.hash) throw new ApiRequestError("bad_blog_url", 422);
        blogUrl = state.site.url.replace(/\/+$/, "") + path + "/";
        // как сервер: начатый, но не подтвержденный блог на поддомене ответ «раздел сайта» выключает сам
        if (blog?.enabled && !blog.verified) blog.enabled = false;
      }
      state.site = { ...state.site, blog_place: place, blog_url: blogUrl };
      save();
      return state.site;
    },
    async listLeadGoals(): Promise<LeadGoalsList> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      if (!state.site?.metrika_counter_id) throw new ApiRequestError("counter_not_selected", 409);
      const chosen = state.site.lead_goal_ids ?? [];
      const goals = [
        { id: "101", name: "Отправка формы заявки", type: "action" },
        { id: "102", name: "Клик по номеру телефона", type: "action" },
        { id: "103", name: "Просмотр трех страниц", type: "number" },
      ];
      return { counter_id: state.site.metrika_counter_id, goals: goals.map((g) => ({ ...g, chosen: chosen.includes(g.id) })), missing: chosen.filter((id) => !goals.some((g) => g.id === id)), auto: chosen.length > 0 && state.site.lead_goals_state === "auto", max: 19 };
    },
    async chooseLeadGoals(counterId: string, ids: string[]): Promise<Site> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      if (!state.site?.metrika_counter_id) throw new ApiRequestError("counter_not_selected", 409);
      if (state.site.metrika_counter_id !== counterId) throw new ApiRequestError("site_changed", 409);
      state.site = { ...state.site, lead_goal_ids: [...ids], lead_goals_state: ids.length ? "human" : "declined" };
      save();
      return state.site;
    },
    async probeSite(url: string) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(700);
      if (/ratelimited\.example/.test(url)) throw new ApiRequestError("rate_limited", 429);
      if (/broken\.example/.test(url)) throw new ApiRequestError("http_500", 500);
      state.probe = probeFor(url);
      save();
      return state.probe;
    },
    async getAccessLink() {
      need();
      const siteUrl = state.currentProject && state.currentProject !== MAIN_ID ? state.extraProjects.find((p) => p.id === state.currentProject)?.site_url : state.site?.url;
      const domain = siteUrl ? new URL(siteUrl).hostname : "";
      return accessLinks.get(state.currentProject ?? MAIN_ID) ?? { active: false, domain, yandex: "missing", google: "missing", telegram: "missing", wordpress: "missing", reasons: { yandex: null, google: null }, expires_at: null };
    },
    async issueAccessLink(domain, _link, _forget, setup) {
      need();
      const siteUrl = state.currentProject && state.currentProject !== MAIN_ID ? state.extraProjects.find((p) => p.id === state.currentProject)?.site_url : state.site?.url;
      if (!siteUrl || new URL(siteUrl).hostname !== domain) throw new ApiRequestError("site_changed", 409);
      const result: import("./types").AccessLink = { active: true, domain, yandex: "pending", google: "pending", telegram: "pending", wordpress: "pending", reasons: { yandex: null, google: null }, expires_at: new Date(Date.now() + 7 * 86400000).toISOString() };
      accessLinks.set(state.currentProject ?? MAIN_ID, result);
      if (setup && setupDemo.status === "off") setupDemo = { ...setupDemo, status: "active", actions: setup.actions, checks: 0 };
      return { ...result, url: `https://api.echo-ai.tech/access-link#demo-${encodeURIComponent(state.currentProject ?? MAIN_ID)}` };
    },
    async addAccessBlog() {
      need();
      throw new ApiRequestError("blog_offer_changed", 409); // в демо блог не предлагаем
    },
    async revokeAccessLink(domain) {
      need();
      accessLinks.delete(state.currentProject ?? MAIN_ID);
      return { active: false, domain, yandex: "missing", google: "missing", telegram: "missing", wordpress: "missing", reasons: { yandex: null, google: null }, expires_at: null };
    },
    async getProbe() {
      need();
      await delay(100);
      return state.probe;
    },
    async getSiteHealth() {
      need();
      await delay(150);
      return healthFor(state.scenario, state.site, state.probe, state.connection.status, state.google);
    },
    async getMetricPeriods(source, period, opts) {
      need();
      await delay(120);
      return demoPeriods({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, source, period, opts);
    },
    async getFreshNumbers() {
      need();
      await delay(100);
      return demoFresh({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google });
    },
    async getChartMarkers(period, range) {
      need();
      await delay(100);
      return demoMarkers({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, period, range);
    },
    async getInsights(period, range) {
      need();
      await delay(120);
      return demoInsights({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, period, range);
    },
    // «О компании» (решение 935): демо-состояние выбирает setCompanyDemoKind (mockCompanyProfile.ts). Версия черновика
    // проверяется как на сервере (409 version_conflict), подтверждение и решения помнятся до перезагрузки страницы.
    async getCompanyProfile() {
      need();
      await delay(150);
      const s = demoGet();
      if (s === "off") throw new ApiRequestError("feature_off", 404);
      return s;
    },
    async startCompanyProfile() {
      need();
      await delay(150);
      return { status: "running" };
    },
    async patchCompanyDraft(version: number, _ops: CompanyDraftOp[]) {
      need();
      await delay(120);
      const v = demoWrite(version);
      if (v === null) throw new ApiRequestError("version_conflict", 409);
      return { version: v, saved_at: new Date().toISOString() };
    },
    async confirmCompanyProfile(body: CompanyConfirmBody) {
      need();
      await delay(200);
      const fields = demoGet();
      if (fields === "off") throw new ApiRequestError("feature_off", 404);
      if (demoWrite(body.version) === null) throw new ApiRequestError("version_conflict", 409);
      const left = fields.fields.filter((f) => f.items.some((i) => i.status === "needs_input")).map((f) => f.id);
      const at = new Date().toISOString();
      demoConfirmed(at);
      const data = { ...state.brief.data };
      for (const [key] of DEMO_SECTIONS) {
        const field = fields.fields.find((f) => f.id === key);
        if (field && body.seen.includes(key)) data[key] = field.items.filter((i) => i.status !== "needs_input").map((i) => i.text).join("\n");
      }
      state.brief = { data, updated_at: at };
      const unseen = fields.fields.filter((f) => f.collapsed && f.items.length > 0 && !body.seen.includes(f.id)).map((f) => f.id);
      return { confirmed_at: at, fields: body.seen.filter((id) => !left.includes(id) && fields.fields.some((f) => f.id === id)), left, unseen };
    },
    async refreshCompanyProfile() {
      need();
      await delay(150);
      return { status: companyDemoMode() === "researching" ? "running" : "run" };
    },
    async getCompanyChanges() {
      need();
      await delay(120);
      return demoPendingChanges();
    },
    async decideCompanyChanges(version: number, ids: string[], _accept: boolean) {
      need();
      await delay(150);
      const v = demoWrite(version);
      if (v === null) throw new ApiRequestError("version_conflict", 409);
      demoDecide(ids);
      return { version: v };
    },
    async getCompanySource(item: string) {
      need();
      await delay(100);
      const found = demoCompanySource(item);
      if (!found) throw new ApiRequestError("item_not_found", 404);
      return found;
    },
    async getHomeResults(period) {
      need();
      await delay(140);
      return demoHomeResults({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, period);
    },
    async getMetricHistory(source, weeks = 13) {
      need();
      await delay(150);
      return demoSeries({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, source, weeks);
    },
    async getTrafficSources(days, opts) {
      need();
      await delay(120);
      return demoTrafficSources({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, days, opts);
    },
    async getArticlesContribution(period, range) {
      need();
      await delay(120);
      return demoContribution({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, period, range);
    },
    async getArticlesAi() {
      need();
      await delay(120);
      return demoArticlesAi({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google });
    },
    async getArticleVisits(period) {
      need();
      return { period, from: "", to: "", status: "no_data", reason: "not_collected_yet", items: [] };
    },
    async getSearchSplit() {
      need();
      await delay(120);
      return demoSearchSplit({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google });
    },
    async listMonthlyReports() {
      need();
      await delay(120);
      return demoMonthlyReports({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google });
    },
    async getMonthlyReport(month) {
      need();
      await delay(140);
      const found = demoMonthlyReport({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, month);
      if (!found) throw new ApiRequestError("report_not_found", 404);
      return found;
    },
    async listWeeklyReports() {
      need();
      await delay(120);
      const reports = demoWeeklyReports({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google });
      // ссылка на отчет несет проект: в демо это тот, что открыт сейчас
      return { ...reports, project_id: (await this.me())?.client?.id ?? null };
    },
    async getWeeklyReport(week) {
      need();
      await delay(140);
      // чужой кабинет (режим поддержки или просмотр) чисел Google не получает (решение 110)
      const outsider = Boolean((await this.me())?.view_only);
      const found = demoWeeklyReport({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, week, { hideGoogle: outsider });
      if (!found) throw new ApiRequestError("report_not_found", 404);
      return found;
    },
    async getSitePages(period, range) {
      need();
      await delay(120);
      return demoSitePages({ scenario: state.scenario, site: state.site, connection: state.connection.status, google: state.google }, period, range);
    },
    async getPageWatch() {
      need();
      await delay(120);
      return demoPageWatch(state.google?.status === "connected", state.pageWatch);
    },
    async getPageImprove() {
      need();
      await delay(120);
      const on = state.google?.status === "connected" && state.pageWatch?.enabled !== false && repoAccess.status === "active";
      return on ? demoPageImprove() : { enabled: false, running: true, numbers: false, preparing: 0, personal: 0, counts: { total: 0, better: 0, returned: 0, waiting: 0 }, items: [] };
    },
    async savePageWatch(input) {
      need();
      await delay(120);
      const enabled = input.enabled ?? state.pageWatch?.enabled ?? false;
      state.pageWatch = { hold_new: input.hold_new, enabled, decided: state.pageWatch?.decided ?? [], trial: enabled && state.pageWatch?.trial };
      return demoPageWatch(state.google?.status === "connected", state.pageWatch);
    },
    async decidePage(input) {
      need();
      await delay(120);
      const rest = (state.pageWatch?.decided ?? []).filter((d) => d.url !== input.url || d.kind !== input.kind);
      state.pageWatch = { enabled: true, hold_new: state.pageWatch?.hold_new ?? true, trial: state.pageWatch?.trial, decided: input.status ? [...rest, { url: input.url, kind: input.kind, status: input.status }] : rest };
      return demoPageWatch(state.google?.status === "connected", state.pageWatch);
    },
    async setPageTrial(on) {
      need();
      await delay(120);
      state.pageWatch = { enabled: true, hold_new: state.pageWatch?.hold_new ?? true, decided: state.pageWatch?.decided ?? [], trial: on };
      return demoPageWatch(state.google?.status === "connected", state.pageWatch);
    },
    ...demoPageEditApi(() => repoAccess.status === "active"),
    clientPageEdit: () => clientPages,
    ...demoPageMergeApi(() => repoAccess.status === "active"),
    clientPageMerge: () => clientMerge,
    getClientWebmasterDetails: async (clientId) => demoWebmasterDetails(clientId),
    async getAiResults(): Promise<AiResults> {
      need();
      await delay(120);
      return aiDemoResults(state.scenario);
    },
    async getAiAnswers(key: string): Promise<AiQuestionAnswers> {
      need();
      await delay(120);
      return aiDemoAnswers(state.scenario, key);
    },
    async getAiBots(): Promise<AiBots> {
      need();
      await delay(120);
      return aiBotsDemo(state.scenario);
    },
    async getTrafficAi(): Promise<TrafficAi> {
      need();
      await delay(120);
      return trafficAiDemo(state.scenario);
    },
    getSitePlan: readSitePlan,
    async getAnalysis(): Promise<AnalysisState> {
      need();
      await delay(120);
      const at = state.plan?.built_at ?? null;
      const stage = (key: AnalysisStage["key"], st: AnalysisStage["state"], reason: string | null, detail: Record<string, unknown> = {}): AnalysisStage => ({
        key, state: st, reason, at: st === "done" ? at : null, detail,
      });
      if (!state.site) {
        return { stages: (["site", "company", "pages", "tech", "demand", "sources", "competitors", "directions"] as const).map((k) => stage(k, "action", "no_site")), candidates: [] };
      }
      const studied = !!state.plan;
      const brief = (state.brief.data.company ?? "").trim() !== "";
      return {
        stages: [
          stage("site", studied ? "done" : "queued", studied ? null : "plan_queued", { checked: 24 }),
          stage("company", brief ? "waiting" : "action", brief ? "brief_review" : "brief_empty"),
          stage("pages", studied ? "done" : "waiting", studied ? null : "site_pending", { pages: 24 }),
          stage("tech", studied ? "done" : "waiting", studied ? null : "site_pending", { items: 5, high: 1 }),
          stage("demand", "queued", "wm_waiting", { wordstat: "manual" }),
          stage("sources", "partial", "sources_partial"),
          stage("competitors", "partial", "competitors_candidates", { brief: 0, candidates: 2 }),
          stage("directions", "waiting", "topic_set_missing"),
        ],
        candidates: [{ host: "konkurent-primer.ru", answers: 3 }, { host: "drugoy-primer.ru", answers: 1 }],
      };
    },
    runSitePlan: startSitePlan,
    async autoSitePlan(): Promise<SitePlanState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      return state.site && !state.plan ? startSitePlan() : readSitePlan();
    },
    // Тарифы и пакет услуги (Issue #601).
    async getPackage(): Promise<PackageView> {
      need();
      await delay(100);
      // демо: у клиента с числами есть начатый пакет (для сверки блока «Ваш пакет и ход работы» на Главной); у нового клиента тарифа нет
      const id = state.currentProject ?? MAIN_ID;
      if (!demoPackages[id] && ["connected", "expired", "failing"].includes(state.scenario)) {
        const started = new Date(Date.now() - 18 * 86_400_000).toISOString().slice(0, 10);
        demoPackages[id] = [{ id: "k0", title: "Рост", articles_per_month: 4, term_months: 6, started_on: started, opening_balance: 0, closed: false, closed_reason: null, plan_id: "p2" }];
      }
      return demoPackageView(id, false);
    },
    async getPackageHistory(): Promise<{ items: PackageHistoryItem[]; total: number }> {
      need();
      await delay(100);
      return { items: [], total: 0 };
    },
    async listTariffs(): Promise<ServicePlan[]> {
      needAdmin();
      await delay(80);
      return demoPlans;
    },
    async createTariff(body: { title: string; articles_per_month: number; term_months: number; price_minor?: number | null }): Promise<ServicePlan[]> {
      needAdmin();
      await delay(80);
      if (demoPlans.some((p) => p.title === body.title.trim())) throw new ApiRequestError("title_taken", 409);
      if (body.price_minor !== undefined && body.price_minor !== null && body.price_minor < 1) throw new ApiRequestError("bad_price", 422);
      demoPlans = [...demoPlans, { id: "p" + (demoPlans.length + 1), title: body.title.trim(), articles_per_month: body.articles_per_month, term_months: body.term_months, price_minor: body.price_minor ?? null, active: true }];
      return demoPlans;
    },
    async updateTariff(id: string, body: Partial<ServicePlan>): Promise<ServicePlan[]> {
      needAdmin();
      await delay(80);
      if (!demoPlans.some((p) => p.id === id)) throw new ApiRequestError("not_found", 404);
      demoPlans = demoPlans.map((p) => (p.id === id ? { ...p, ...body } : p));
      return demoPlans;
    },
    async getServicePackage(clientId: string) {
      needAdmin();
      const v = demoPackageView(clientId, true);
      const p = v.package;
      return {
        package: p?.id ? { id: p.id, title: p.title, articles_per_month: p.articles_per_month, term_months: p.term_months, started_on: p.started_on, ends_on: p.ends_on ?? v.ends_on, kind: p.kind ?? "paid" as const } : null,
        plans: demoPlans.map(({ id, title, articles_per_month, term_months, active }) => ({ id, title, articles_per_month, term_months, active })),
      };
    },
    async setServicePackage(clientId, body) {
      needAdmin();
      if ((demoPackageView(clientId, true).package?.id ?? null) !== body.expected_package_id) throw new ApiRequestError("package_changed", 409);
      if (body.auto_publish) {
        const { sites } = await this.getServiceActivation(clientId);
        if (!sites.some((s) => s.id === body.auto_publish!.site_id && s.url === body.auto_publish!.site_url)) throw new ApiRequestError("site_changed", 409);
        const payment = demoState(clientId);
        if (payment.state !== "paid" && payment.state !== "expiring") throw new ApiRequestError("payment_required", 409);
      }
      await this.assignClientPackage(clientId, { plan_id: body.plan_id, started_on: body.started_on, carry_over: body.carry_over, kind: "paid" });
      if (body.auto_publish) {
        const packageId = demoPackageView(clientId, true).package!.id;
        demoActivations[clientId] = { site_id: body.auto_publish.site_id, package_id: packageId!, enabled: true };
      }
      return this.getServicePackage(clientId);
    },
    async getServiceActivation(clientId) {
      needAdmin();
      const c = demoClients.find((x) => x.id === clientId);
      const sites = c?.site_url ? [{ id: "site-" + clientId, url: c.site_url }] : [];
      const p = demoPackageView(clientId, true).package;
      const a = demoActivations[clientId];
      const payment = demoState(clientId);
      const eligible = !!p && p.kind === "paid" && (payment.state === "paid" || payment.state === "expiring");
      return { site_id: a?.site_id ?? sites[0]?.id ?? null, package_id: p?.id ?? null, enabled: a?.enabled ?? true, by_default: !a, site_changed: false, eligible, reason: eligible ? null : p?.kind === "paid" ? "payment_required" : "paid_package_required", sites };
    },
    async setServiceActivation(clientId, body) {
      const v = await this.getServiceActivation(clientId);
      const site = v.sites.find((s) => s.id === body.site_id && s.url === body.site_url);
      if (!site || (body.enabled && (!v.eligible || v.package_id !== body.package_id))) throw new ApiRequestError("service_ineligible", 409);
      demoActivations[clientId] = { site_id: body.site_id, package_id: body.package_id, enabled: body.enabled };
      return this.getServiceActivation(clientId);
    },
    async getClientPackage(clientId: string): Promise<PackageView> {
      needAdmin();
      seedPackage(clientId);
      await delay(80);
      return demoPackageView(clientId, true);
    },
    async assignClientPackage(clientId: string, body: AssignPackageBody): Promise<PackageView> {
      needAdmin();
      seedPackage(clientId);
      await delay(100);
      const plan = demoPlans.find((p) => p.id === body.plan_id);
      if (!plan) throw new ApiRequestError("plan_not_found", 404);
      if (!plan.active) throw new ApiRequestError("plan_inactive", 409);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(body.started_on)) throw new ApiRequestError("bad_start", 422);
      const kind = body.kind ?? "paid";
      if (demoClientFlags[clientId]?.internal && kind !== "free") throw new ApiRequestError("internal_free_only", 409);
      if (kind === "trial" && !body.ends_on) throw new ApiRequestError("trial_needs_end", 422);
      const left = body.carry_over ? demoPackageView(clientId, true).totals?.remaining ?? 0 : 0;
      const had = (demoPackages[clientId] ?? []).some((p) => !p.closed);
      const list = (demoPackages[clientId] ?? []).map((p) => (p.closed ? p : { ...p, closed: true, closed_reason: "replaced", closed_at: new Date().toISOString() }));
      const term = body.months ?? plan.term_months;
      const price = kind === "paid" ? (body.price_minor !== undefined ? body.price_minor : plan.price_minor) : null;
      demoPackages[clientId] = [...list, { id: "k" + (list.length + 1), title: plan.title, articles_per_month: plan.articles_per_month, term_months: term, started_on: body.started_on, opening_balance: Math.min(left, 2160), closed: false, closed_reason: null, plan_id: plan.id, kind, price_minor: price, note: body.note ?? null, ...(body.ends_on ? { ends_on: body.ends_on } : {}) }];
      demoEvent(clientId, had ? "replace" : "assign");
      return demoPackageView(clientId, true);
    },
    async activateClientPackage(clientId: string): Promise<PackageView> {
      needAdmin();
      await delay(80);
      throw new ApiRequestError(clientId ? "nothing_to_activate" : "not_found", clientId ? 409 : 404);
    },
    async endClientPackage(clientId: string): Promise<PackageView> {
      needAdmin();
      seedPackage(clientId);
      await delay(100);
      const list = demoPackages[clientId] ?? [];
      if (!list.some((p) => !p.closed)) throw new ApiRequestError("no_package", 404);
      demoEvent(clientId, "end");
      demoPackages[clientId] = list.map((p) => (p.closed ? p : { ...p, closed: true, closed_reason: "ended", closed_at: new Date().toISOString() }));
      return demoPackageView(clientId, true);
    },
    async extendClientPackage(clientId: string, body: { months?: number; days?: number; until?: string }): Promise<PackageView> {
      needAdmin();
      seedPackage(clientId);
      await delay(80);
      const open = (demoPackages[clientId] ?? []).find((p) => !p.closed);
      if (!open) throw new ApiRequestError("no_package", 404);
      const last = demoPackageView(clientId, true).ends_on ?? open.started_on;
      const next = body.months ? new Date(new Date(addMonths(new Date(Date.parse(last) + 86400000).toISOString().slice(0, 10), body.months) + "T00:00:00Z").getTime() - 86400000).toISOString().slice(0, 10)
        : body.days ? new Date(Date.parse(last) + body.days * 86400000).toISOString().slice(0, 10) : body.until ?? "";
      if (!next || next <= last) throw new ApiRequestError("extend_not_longer", 409);
      let term = 1;
      while (addMonths(open.started_on, term) <= next) term++;
      Object.assign(open, { term_months: term, ends_on: next });
      demoEvent(clientId, "extend");
      return demoPackageView(clientId, true);
    },
    async getClientPackageChanges(clientId: string): Promise<PackageEvent[]> {
      needAdmin();
      await delay(60);
      return demoEvents[clientId] ?? [];
    },
    async setClientService(clientId: string, action: "suspend" | "resume", reason: string): Promise<PackageView> {
      needAdmin();
      await delay(80);
      if (!reason.trim()) throw new ApiRequestError("bad_reason", 422);
      const flags = demoClientFlags[clientId] ?? { internal: false, status: null, status_changed_at: null };
      if (action === "suspend" && flags.status === "suspended") throw new ApiRequestError("status_suspended", 409);
      if (action === "resume" && flags.status !== "suspended") throw new ApiRequestError("not_suspended", 409);
      demoClientFlags[clientId] = { ...flags, status: action === "suspend" ? "suspended" : null, status_changed_at: new Date().toISOString() };
      demoEvent(clientId, action, reason);
      return { ...demoPackageView(clientId, true), ...(action === "resume" ? { paused_days: 0 } : {}) };
    },
    async setClientInternal(clientId: string, internal: boolean): Promise<PackageView> {
      needFresh();
      await delay(80);
      const open = (demoPackages[clientId] ?? []).find((p) => !p.closed);
      if (internal && open && open.kind !== "free") throw new ApiRequestError("internal_needs_free", 409);
      demoClientFlags[clientId] = { ...(demoClientFlags[clientId] ?? { status: null, status_changed_at: null }), internal };
      demoEvent(clientId, internal ? "internal_on" : "internal_off");
      return demoPackageView(clientId, true);
    },
    async getStrategy(): Promise<StrategyState> {
      need();
      await delay(120);
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    async buildStrategy(): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(300);
      strategyDemo = { ...strategyDemo, version: strategyDemo.version + 1, builtVetoes: JSON.stringify(strategyDemo.vetoes) };
      return demoStrategy(state.site.url, demoPlanCard);
    },
    async rejectStrategyTopic(key: string, reason: string): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(120);
      strategyDemo = { ...strategyDemo, vetoes: { ...strategyDemo.vetoes, [key]: reason } };
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    async restoreStrategyTopic(key: string): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(120);
      const vetoes = { ...strategyDemo.vetoes };
      delete vetoes[key];
      strategyDemo = { ...strategyDemo, vetoes };
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    async noteStrategyTopic(key: string, text: string): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (text.length > 1000) throw new ApiRequestError("too_long", 422);
      await delay(120);
      const notes = { ...strategyDemo.notes };
      if (text.trim()) notes[key] = text.trim();
      else delete notes[key];
      strategyDemo = { ...strategyDemo, notes };
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    async swapStrategyTopic(): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(120);
      throw new ApiRequestError("not_in_reserve", 409); // в демо все допущенные темы уже в плане: резерва нет
    },
    async approveStrategy(version: number): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (version !== strategyDemo.version || JSON.stringify(strategyDemo.vetoes) !== strategyDemo.builtVetoes) throw new ApiRequestError("stale", 409);
      await delay(150);
      strategyDemo = { ...strategyDemo, approvedVersion: version };
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    async setStrategyApprovalMode(auto: boolean): Promise<StrategyState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(120);
      strategyDemo = { ...strategyDemo, auto };
      return demoStrategy(state.site?.url ?? null, demoPlanCard);
    },
    sitePluginUrl: () => "#",
    async getSiteSetup(): Promise<SiteSetup | null> {
      need();
      await delay(80);
      return setupView(state.site, state.connection.status === "connected", accessLinks.get(state.currentProject ?? MAIN_ID)?.active === true);
    },
    async startSiteSetup(_version: string, actions: string[]): Promise<SiteSetup | null> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(200);
      setupDemo = { ...setupDemo, status: "active", actions, checks: 0 };
      const yandex = state.connection.status === "connected";
      if (yandex && !state.site.metrika_counter_id) {
        state.site = { ...state.site, metrika_counter_id: "98765432" };
        setupDemo.journal = [setupOp("counter_create", "done", "98765432"), ...setupDemo.journal];
        save();
      }
      return setupView(state.site, yandex);
    },
    async checkSiteSetup(): Promise<SiteSetup | null> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (setupDemo.status === "done") return setupView(state.site, true);
      if (setupDemo.status !== "active") throw new ApiRequestError("not_active", 409);
      await delay(200);
      if (setupDemo.checks === 0 && state.site?.engine === "wordpress") setupDemo.journal = [setupOp("install_wordpress", "done"), ...setupDemo.journal];
      setupDemo = { ...setupDemo, checks: setupDemo.checks + 1, status: setupDemo.checks > 0 ? "done" : "active" };
      return setupView(state.site, true);
    },
    async stopSiteSetup(): Promise<SiteSetup | null> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(120);
      setupDemo = { ...setupDemo, status: "off", actions: [], checks: 0 };
      return setupView(state.site, state.connection.status === "connected");
    },
    async undoSiteSetup(id: string): Promise<SiteSetup | null> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!setupDemo.journal.some((o) => o.id === id && o.can_undo)) throw new ApiRequestError("wrong_state", 409);
      await delay(150);
      const journal = setupDemo.journal.map((o) => (o.id === id ? { ...o, status: "rolled_back" as const, can_undo: false, undone_at: "2026-12-08T12:00:00Z" } : o));
      setupDemo = { status: "off", actions: [], checks: 0, journal };
      return setupView(state.site, state.connection.status === "connected");
    },
    async getSiteEdit(): Promise<SiteEditState> {
      need();
      await delay(100);
      return editView();
    },
    async setSiteEditEnabled(enabled: boolean): Promise<SiteEditState> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(150);
      editEnabled = enabled;
      editLog(null, enabled ? "permission_on" : "permission_off");
      return editView();
    },
    async proposeSiteEdit(input: SiteEditProposal): Promise<SiteEditItem> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!editEnabled) throw new ApiRequestError("permission_off", 409);
      if (!input.value.trim() || /[<>]/.test(input.value)) throw new ApiRequestError("bad_value", 422);
      await delay(200);
      const item: SiteEditItem = {
        id: `edit-${editItems.length + 1}`,
        publication_id: input.publication_id,
        old: false,
        auto: false,
        post_url: DEMO_POSTS[0].url,
        field: input.field,
        link: null,
        retire: null,
        before: input.field === "title" ? "Кухни" : "",
        after: input.value.trim(),
        basis: "manual",
        status: "proposed",
        status_text: "Ждет вашего согласия",
        error: null,
        before_sha: `sha-${editItems.length + 1}`,
        created_at: NOW,
        expires_at: "2026-12-11T12:00:00Z",
        verified_at: null,
        can_approve: true,
        can_reject: true,
        can_rollback: false,
        can_check: false,
      };
      editItems = [item, ...editItems];
      editLog(item.id, "proposed");
      return item;
    },
    async setOldPosts(enabled) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(150);
      oldPosts = enabled;
      editLog(null, enabled ? "old_on" : "old_off");
      return editView();
    },
    clientOldPosts: () => clientOld,
    async approveSiteEdit(id: string, beforeSha: string): Promise<SiteEditItem> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const cur = editItems.find((e) => e.id === id);
      if (!cur) throw new ApiRequestError("not_found", 404);
      if (cur.before_sha !== beforeSha) throw new ApiRequestError("preview_changed", 409);
      await delay(400);
      editLog(id, "approved");
      editLog(id, "verify");
      return setEdit(id, { status: "verified", status_text: "Выполнено и проверено на сайте", verified_at: NOW, can_approve: false, can_reject: false, can_rollback: true });
    },
    async rejectSiteEdit(id: string): Promise<SiteEditItem> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      editLog(id, "rejected");
      return setEdit(id, { status: "rejected", status_text: "Отклонено", can_approve: false, can_reject: false });
    },
    async rollbackSiteEdit(id: string): Promise<SiteEditItem> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(300);
      editLog(id, "rollback");
      return setEdit(id, { status: "rolled_back", status_text: "Откат выполнен", can_rollback: false });
    },
    async checkSiteEdit(id: string): Promise<SiteEditItem> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      return setEdit(id, { can_check: false });
    },
    getSiteEditText: async () => demoOldTexts,
    async getRepoAccess(): Promise<RepoAccess> {
      need();
      await delay(100);
      return withApp(repoAccess);
    },
    async startGithubApp(_mode: "install" | "authorize", consentVersion: string) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (githubMode === "off") throw new ApiRequestError("not_configured", 503);
      if (!state.site) throw new ApiRequestError("no_site", 422);
      if (state.site.blog_place === "subdomain" || state.site.blog_place === "none") throw new ApiRequestError("place_blog", 409);
      if (consentVersion !== APP_CONSENT_VERSION) throw new ApiRequestError("consent_outdated", 409);
      await delay(100);
      // Демо: GitHub «отвечает» сразу, возврат на кабинет (mode не меняет итог)
      if (githubMode === "denied") return { url: `${location.origin}/?connect_error=denied&provider=github` };
      if (githubMode === "choose") return { url: `${location.origin}/?connected=github&choose=1` };
      repoAccess = { ...REPO_EMPTY, status: "no_format", repo: GITHUB_CHOICES[0].repo, method: "app", consent_version: APP_CONSENT_VERSION, auto_merge: mergeOnConnect(), auto_merge_unenforced: mergeOnConnect(), auto_merge_version: APP_AUTO_MERGE_VERSION, checked_at: new Date().toISOString() };
      return { url: `${location.origin}/?connected=github` };
    },
    async getGithubAppChoices() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(100);
      if (githubMode !== "choose") throw new ApiRequestError("no_choice", 404);
      return { items: GITHUB_CHOICES.map((c) => ({ ...c })), more: false, wholeAccount: false, hidden: false };
    },
    async chooseGithubAppRepo(installationId: number, repositoryId: number): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const c = GITHUB_CHOICES.find((x) => x.installation_id === installationId && x.repository_id === repositoryId);
      if (githubMode !== "choose" || !c) throw new ApiRequestError("no_choice", 404);
      await delay(150);
      repoAccess = { ...REPO_EMPTY, status: "no_format", repo: c.repo, method: "app", consent_version: APP_CONSENT_VERSION, auto_merge: mergeOnConnect(), auto_merge_unenforced: mergeOnConnect(), auto_merge_version: APP_AUTO_MERGE_VERSION, checked_at: new Date().toISOString() };
      return withApp(repoAccess);
    },
    async saveRepoAccess(input: RepoAccessInput): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 422);
      if (state.site.blog_place === "subdomain" || state.site.blog_place === "none") throw new ApiRequestError("place_blog", 409);
      await delay(250);
      if (!input.consent) throw new ApiRequestError("consent_required", 422);
      if (input.consent_version !== REPO_VERSION) throw new ApiRequestError("consent_outdated", 409);
      const token = input.token.trim();
      if (!/^github_pat_[A-Za-z0-9_]{20,}$/.test(token)) throw new ApiRequestError("not_fine_grained", 422);
      const m = /^(?:https:\/\/github\.com\/)?([A-Za-z0-9-]{1,39})\/([A-Za-z0-9._-]{1,100}?)(?:\.git)?\/?$/.exec(input.repo.trim());
      if (!m) throw new ApiRequestError("repo", 422);
      // Демо: как на сервере, формат статьи подтверждает команда Echo AI позже; токен нигде не хранится, только маска
      repoAccess = { ...REPO_EMPTY, status: "no_format", repo: `${m[1]}/${m[2]}`, token_mask: `…${token.slice(-4)}`, checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 200 * 86_400_000).toISOString(), method: "token", auto_merge: mergeOnConnect(), auto_merge_unenforced: mergeOnConnect() };
      return withApp(repoAccess);
    },
    async getPublishConnection(): Promise<PublishConnection> {
      need();
      await delay(100);
      return publishConnection();
    },
    async checkPublishConnection(): Promise<PublishConnectionCheck> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(400);
      const pc = publishConnection();
      const kind = pc.kind === "repo" && repoAccess.status !== "none" ? "repo" : pc.kind === "wordpress" && wpAccess.status !== "not_connected" && wpAccess.status !== "revoked" ? "wordpress" : pc.kind === "blog" && blog?.enabled ? "blog" : null;
      if (kind === "repo") repoAccess = { ...repoAccess, checked_at: new Date().toISOString() };
      return { ...publishConnection(), check: { ran: kind !== null, kind, error: null, problem: null } };
    },
    async setPublishHandoff(mode: PublishHandoff | null): Promise<PublishConnection> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(150);
      handoff = mode ? { mode, at: new Date().toISOString() } : null;
      return publishConnection();
    },
    async checkRepoAccess(): Promise<RepoAccessCheck> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "none") throw new ApiRequestError("not_connected", 409);
      await delay(250);
      repoAccess = { ...repoAccess, checked_at: new Date().toISOString() };
      return { ...withApp(repoAccess), problem: null };
    },
    async detectRepoFormat(): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "none") throw new ApiRequestError("not_connected", 409);
      if (repoAccess.status === "active") throw new ApiRequestError("format_confirmed", 409);
      await delay(300);
      repoAccess = { ...repoAccess, proposal: { proposed_at: new Date().toISOString(), hash: "demo-hash", source: "detect", confidence: "high", reasons: [], product_code: false, dir: "src/content/blog", file: "{slug}.md", url: "https://example.ru/blog/{slug}/", body: "markdown", sample_url: "https://example.ru/blog/primer/", needs_article: false, stale: false } };
      return withApp(repoAccess);
    },
    async confirmRepoFormat(hash: string): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "active") throw new ApiRequestError("format_confirmed", 409);
      if (!repoAccess.proposal) throw new ApiRequestError("no_proposal", 409);
      if (repoAccess.proposal.hash !== hash) throw new ApiRequestError("proposal_changed", 409);
      await delay(250);
      repoAccess = { ...repoAccess, status: "active", format: { dir: repoAccess.proposal.dir, url: repoAccess.proposal.url }, format_source: repoAccess.proposal.source, proposal: null };
      return withApp(repoAccess);
    },
    async disconnectRepoAccess() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "none") throw new ApiRequestError("not_connected", 409);
      await delay(200);
      const wasApp = repoAccess.method === "app";
      repoAccess = { ...REPO_EMPTY, reason: "client" };
      return wasApp ? { remote_revoked: false, method: "app" as const, app_page: REPO_EMPTY.app_page } : { remote_revoked: true };
    },
    async reconfirmRepoConsent(consentVersion: string): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "none") throw new ApiRequestError("not_connected", 409);
      if (consentVersion !== (repoAccess.method === "app" ? APP_CONSENT_VERSION : REPO_VERSION)) throw new ApiRequestError("consent_outdated", 409);
      repoAccess = { ...repoAccess, consent_current: true };
      return withApp(repoAccess);
    },
    async setRepoAutoMerge(enabled: boolean, consentVersion?: string): Promise<RepoAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (repoAccess.status === "none") throw new ApiRequestError("not_connected", 409);
      if (enabled && consentVersion !== (repoAccess.method === "app" ? APP_AUTO_MERGE_VERSION : AUTO_MERGE_VERSION)) throw new ApiRequestError("consent_outdated", 409);
      await delay(150);
      repoAccess = { ...repoAccess, auto_merge: enabled, auto_merge_unenforced: enabled, auto_merge_outdated: false };
      return withApp(repoAccess);
    },
    async getTelegramAccess() {
      need();
      const key = telegramKey();
      const now = telegramStates.get(key) ?? telegramEmpty();
      if (now.pending?.state === "waiting") {
        // в демо пост с кодом «появляется» в канале к следующему опросу
        telegramStates.set(key, { ...now, pending: { state: "found", expires_at: now.pending.expires_at, found_at: new Date().toISOString(), channel: "ventprom", channel_title: "ВентПром: вентиляция", site: state.site?.url ?? null } });
      }
      return { ...now };
    },
    async issueTelegramCode() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const next: import("./types").TelegramAccess = {
        ...(telegramStates.get(telegramKey()) ?? telegramEmpty()),
        pending: { state: "waiting", expires_at: new Date(Date.now() + 30 * 60_000).toISOString() },
      };
      telegramStates.set(telegramKey(), next);
      return { ...next, code: "kanal-DemoCodeDemoCodeDemo12" };
    },
    async confirmTelegram(input) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const found = telegramStates.get(telegramKey())?.pending;
      if (!input.consent || input.consent_version !== TELEGRAM_CONSENT_VERSION) throw new ApiRequestError("consent_required", 422);
      if (found?.state !== "found" || found.found_at !== input.found_at) throw new ApiRequestError("code_expired", 409);
      const result: import("./types").TelegramAccess = {
        ...telegramEmpty(), status: "active", channel: found.channel, channel_title: found.channel_title, checked_at: new Date().toISOString(), autopost: true,
        autopost_version: "demo", site: state.site?.url ?? null,
      };
      telegramStates.set(telegramKey(), result);
      return { ...result };
    },
    async checkTelegramAccess() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      return { ...(telegramStates.get(telegramKey()) ?? telegramEmpty()) };
    },
    async setTelegramAutopost(enabled) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const now = telegramStates.get(telegramKey());
      if (!now || now.status === "none") throw new ApiRequestError("not_connected", 409);
      const next = { ...now, autopost: enabled };
      telegramStates.set(telegramKey(), next);
      return { ...next };
    },
    async disconnectTelegram() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      telegramStates.delete(telegramKey());
      return { disconnected: true };
    },
    async getVkAccess() {
      need();
      return { ...(vkStates.get(telegramKey()) ?? vkEmpty()) };
    },
    async getThreadsAccess() {
      need();
      return threadsNow();
    },
    async startThreads(consentVersion) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (consentVersion !== THREADS_CONSENT_VERSION) throw new ApiRequestError("consent_outdated", 409);
      threadsStates.set(telegramKey(), {
        ...threadsEmpty(), status: "active", profile: "ventprom", profile_url: "https://www.threads.com/@ventprom", checked_at: new Date().toISOString(), autopost: true,
      });
      return { url: "" }; // в демо вход в Threads не открываем: профиль подключен сразу
    },
    async checkThreadsAccess() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      return threadsNow();
    },
    async setThreadsAutopost(enabled) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const now = threadsStates.get(telegramKey());
      if (!now) throw new ApiRequestError("not_connected", 409);
      threadsStates.set(telegramKey(), { ...now, autopost: enabled });
      return threadsNow();
    },
    async disconnectThreads() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      threadsStates.delete(telegramKey());
      return { disconnected: true };
    },
    async getDzenAccess() {
      need();
      return dzenView();
    },
    async saveDzenAccess(url) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const path = /^(?:https?:\/\/)?(?:www\.|m\.)?dzen\.ru(\/id\/[0-9a-f]{24}|\/[\w.-]{3,64})\/?(?:[?#].*)?$/.exec(url.trim())?.[1];
      if (!path) throw new ApiRequestError("bad_url", 422);
      dzenUrls.set(telegramKey(), `https://dzen.ru${path}`);
      return dzenView();
    },
    async removeDzenAccess() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      dzenUrls.delete(telegramKey());
      dzenSetups.delete(telegramKey());
      return dzenView();
    },
    async saveDzenTag(tag) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!/^<meta\s+name="zen-verification"\s+content="[\w=+/.:-]{6,200}"\s*\/?>$/i.test(tag)) throw new ApiRequestError("bad_tag", 422);
      dzenSetups.set(telegramKey(), { ...dzenSetup(), tag, tag_seen_at: null, site_confirmed: false });
      return { ...dzenView(), check: { found: "absent" as const, problem: null } };
    },
    async checkDzenTag() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      dzenSetups.set(telegramKey(), { ...dzenSetup(), tag_seen_at: new Date().toISOString() });
      return { ...dzenView(), check: { found: "seen" as const, problem: null } };
    },
    async saveDzenSteps({ status, ...rest }) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const said = status === undefined ? {} : { status: status === "none" ? null : status, status_at: status === "none" ? null : new Date().toISOString() };
      dzenSetups.set(telegramKey(), { ...dzenSetup(), ...rest, ...said });
      return dzenView();
    },
    async getDzenAvatar() {
      need();
      // серый квадрат 1x1: в демо сайта клиента нет
      return { image: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkaPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==", source: "letters" };
    },
    async getDzenFeed() {
      need();
      if (state.scenario === "failing") throw new ApiRequestError("busy", 503);
      return { feed: "https://blog.example.ru/dzen.xml", managed: true, plugin: false, state: "ok", items: 10, recent: 4, bad: 0, ready: true, need: { items: 10, recent: 3, subscribers: 10 } };
    },
    async connectVk(input) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!input.consent || input.consent_version !== VK_CONSENT_VERSION) throw new ApiRequestError("consent_required", 422);
      if (!/^[\w.-]{40,512}$/.test(input.key)) throw new ApiRequestError("key_format", 422);
      const next: import("./types").VkAccess = {
        ...vkEmpty(), status: "active", group: "ВентПром: вентиляция", group_url: "https://vk.com/club1", checked_at: new Date().toISOString(), autopost: true,
      };
      vkStates.set(telegramKey(), next);
      return { ...next };
    },
    async findVkPage(address) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const name = vkName(address);
      return name ? { url: vkPage("club1"), problem: null } : { url: null, problem: "bad_address" };
    },
    async checkVkAccess() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      return { ...(vkStates.get(telegramKey()) ?? vkEmpty()) };
    },
    async setVkAutopost(enabled) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const now = vkStates.get(telegramKey());
      if (!now) throw new ApiRequestError("not_connected", 409);
      const next = { ...now, autopost: enabled };
      vkStates.set(telegramKey(), next);
      return { ...next };
    },
    async disconnectVk() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      vkStates.delete(telegramKey());
      return { disconnected: true };
    },
    async getWordPressAccess(): Promise<WordPressAccess> {
      need();
      await delay(100);
      return wpAccess;
    },
    async saveWordPressAccess(input: WordPressInput): Promise<WordPressAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(250);
      const user = input.username.trim();
      if (!user || user.length > 60 || input.app_password.length > 64) throw new ApiRequestError("bad_input", 422);
      // Пароль приложения: 24 буквы и цифры, пробелы между группами не считаются. Основной пароль сюда не годится.
      if (!/^[A-Za-z0-9]{24}$/.test(input.app_password.replace(/\s+/g, ""))) throw new ApiRequestError("not_app_password_format", 422);
      if (user.toLowerCase() === "admin") throw new ApiRequestError("excessive_rights", 422);
      const path = (input.path ?? "").trim().replace(/\/+$/, "");
      wpAccess = {
        status: "connected",
        site_url: state.site.url.replace(/\/+$/, "") + path,
        username: user,
        can_reconcile: user.toLowerCase().includes("editor"),
        can_retire: user.toLowerCase().includes("editor"),
        app_password_confirmed: true,
        reason: null,
        checked_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        ...WP_SECTIONS,
      };
      return wpAccess;
    },
    async authorizeWordPress(input?: { path?: string }): Promise<{ authorize_url: string }> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!state.site) throw new ApiRequestError("no_site", 409);
      await delay(250);
      // Демо: WordPress «разрешил» сразу, возврат на кабинет с ?wordpress=ok. Пароль нигде не создается и не хранится.
      const path = (input?.path ?? "").trim().replace(/\/+$/, "");
      wpAccess = {
        status: "connected",
        site_url: state.site.url.replace(/\/+$/, "") + path,
        username: "echo-ai",
        can_reconcile: false,
        can_retire: false,
        app_password_confirmed: true,
        reason: null,
        checked_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        ...WP_SECTIONS,
      };
      return { authorize_url: `${location.origin}/connect?step=access&wordpress=ok` };
    },
    async checkWordPressAccess(): Promise<WordPressAccess> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (wpAccess.status !== "connected" && wpAccess.status !== "action_required") throw new ApiRequestError("not_connected", 409);
      await delay(250);
      wpAccess = { ...wpAccess, checked_at: new Date().toISOString() };
      return wpAccess;
    },
    async setWordPressSection(sectionId: number | null) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (wpAccess.status !== "connected" && wpAccess.status !== "action_required") throw new ApiRequestError("not_connected", 409);
      await delay(150);
      const found = (wpAccess.sections ?? []).find((s) => s.id === sectionId);
      if (sectionId !== null && !found) throw new ApiRequestError("section_unknown", 422);
      wpAccess = { ...wpAccess, section: { source: "manual", id: sectionId, name: found?.name ?? null } };
      return wpAccess;
    },
    async disconnectWordPress() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (wpAccess.status !== "connected" && wpAccess.status !== "action_required") throw new ApiRequestError("not_connected", 409);
      await delay(200);
      wpAccess = { ...WP_EMPTY, status: "revoked", reason: "client", updated_at: new Date().toISOString() };
      return { remote_revoked: true };
    },
    async revokeYandex() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      state.connection = { provider: "yandex", status: "revoked", scopes: [], updated_at: NOW };
      save();
    },
    async getBrief() {
      need();
      await delay(150);
      return state.brief;
    },
    async saveBrief(patch: BriefData) {
      need();
      await delay(200);
      for (const f of ALL_FIELDS) if (typeof patch[f.id] === "string" && textLength(patch[f.id]!) > f.limit) throw new ApiRequestError("too_long", 422, { field: f.id, limit: f.limit }); // как сервер
      state.brief = { data: { ...state.brief.data, ...patch }, updated_at: new Date().toISOString() };
      save();
      return state.brief;
    },
    async getBriefPublic() {
      need();
      await delay(150);
      return demoBriefPublic(state.brief.data);
    },
    async approveBriefPublic(sha: string) {
      need();
      await delay(150);
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const v = demoBriefPublic(state.brief.data);
      if (sha !== v.full_sha) throw new ApiRequestError("stale", 409);
      if (v.missing.length) throw new ApiRequestError("incomplete", 409);
      if (v.findings.length) throw new ApiRequestError("pii_found", 409);
      demoBriefMeta = { ...demoBriefMeta, approved_sha: sha, approved_at: new Date().toISOString() };
      return demoBriefPublic(state.brief.data);
    },
    async listArticles() {
      need();
      await delay(200);
      return state.articles.map(({ blocks: _b, meta_description: _m, client_comment: _c, ...s }) => ({ ...s, ...(demoAutoAccept && s.status === "in_review" ? { auto_accept: true, stopped: releaseStop() } : s.status === "approved" ? { stopped: releaseStop() } : {}), channels: demoMarksOf(state.articles.find((x) => x.id === s.id)!) }));
    },
    async getAutoAccept() {
      need();
      return { enabled: demoAutoAccept, turned_off: !demoAutoAccept, can_enable: !demoAutoAccept, stopped: releaseStop(), ...indexStop(releaseStop()) }; // в демо режим выключен владельцем: видны все действия
    },
    async setAutoAccept(on) {
      need();
      demoAutoAccept = on;
      return { enabled: on, turned_off: !on, can_enable: !on };
    },
    async getArticle(id) {
      need();
      await delay(150);
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      const stopped = a.status === "approved" || (demoAutoAccept && a.status === "in_review") ? releaseStop() : null;
      return { ...withAnnouncements(a), ...(demoAutoAccept && a.status === "in_review" ? { auto_accept: true } : {}), ...(stopped === "index" ? { stopped, ...indexStop(stopped) } : {}) };
    },
    async repostAnnouncement(id) { // в демо вышедших анонсов нет
      need();
      await delay();
      throw new ApiRequestError(state.articles.some((x) => x.id === id) ? "not_repostable" : "not_found", 409);
    },
    async setAnnouncementCall(id, channel, { text, every, by_rule }) {
      need();
      await delay();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const a = state.articles.find((x) => x.id === id);
      const net = demoSigns.find((c) => c.channel === channel);
      if (!a || !net) throw new ApiRequestError("not_found", 404);
      const shown = withAnnouncements(a);
      if (!shown.site_calls?.some((c) => c.channel === channel) && shown.announcements?.find((p) => p.channel === channel)?.state !== "planned") throw new ApiRequestError("not_decidable", 409);
      const call = demoSign(text, channel);
      if (by_rule) postCalls.delete(`${id}/${channel}`);
      else if (!every) postCalls.set(`${id}/${channel}`, call);
      else { net.rule = call ? { text: call, every: 1, template: null } : null; if (call) postCalls.delete(`${id}/${channel}`); }
      return withAnnouncements(a);
    },
    async getSignatures() {
      need();
      await delay(100);
      return structuredClone(demoSigns);
    },
    async saveSignature(channel, { id, name, text, every }) {
      need();
      await delay();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const net = demoSigns.find((c) => c.channel === channel);
      if (!net) throw new ApiRequestError("not_found", 404);
      const call = demoSign(text, channel);
      if (!name.trim()) throw new ApiRequestError("template_name", 400);
      if (!call) throw new ApiRequestError("call_empty", 400);
      if (net.templates.some((t) => t.id !== id && t.name.toLowerCase() === name.trim().toLowerCase())) throw new ApiRequestError("template_twice", 400);
      const t = net.templates.find((x) => x.id === id) ?? { id: `s${Date.now()}`, name: "", text: "" };
      if (!net.templates.includes(t)) net.templates.push(t);
      Object.assign(t, { name: name.trim(), text: call });
      if (every) net.rule = { text: call, every, template: t.id };
      else if (net.rule?.template === t.id) net.rule = null;
      return structuredClone(demoSigns);
    },
    async stopSignature(channel) {
      need();
      await delay();
      const net = demoSigns.find((c) => c.channel === channel);
      if (net) net.rule = null;
      return structuredClone(demoSigns);
    },
    async deleteSignature(channel, id) {
      need();
      await delay();
      const net = demoSigns.find((c) => c.channel === channel);
      if (!net?.templates.some((t) => t.id === id)) throw new ApiRequestError("not_found", 404);
      net.templates = net.templates.filter((t) => t.id !== id);
      if (net.rule?.template === id) net.rule = null;
      return structuredClone(demoSigns);
    },
    async checkAsk(_id, channel, ask) {
      need();
      const words = channel === "site" ? [] : (ask.match(/прода(?:ющ|жн)[а-я]*|скидк[а-я]*|закажите|купите|реклам[а-я]*/gi) ?? []).map((w) => w.toLowerCase());
      return { words: [...new Set(words)], refused: words.length > 0 && channel !== "vk" };
    },
    async keepDraft(id, channel, sha) {
      const a = await demoDraftArticle(id, channel);
      const key = `${id}/${channel}`, dr = demoDrafts.get(key);
      if (!dr?.offer || sha !== `demo-${id}-${channel}-${dr.at}`) throw new ApiRequestError("stale_version", 409);
      const { at, approved, status, sha: was } = dr.offer;
      demoDrafts.set(key, { ...dr, at, approved, kept: channel === "site" && at === 0, offer: undefined });
      if (channel === "site") { a.content_sha256 = was; a.status = status; save(); }
      return withAnnouncements(a);
    },
    async rewriteDraft(id, channel, ask) { // демо не пишет текст, а показывает путь: новая версия с пометкой о просьбе
      const a = await demoDraftArticle(id, channel);
      if ((await this.checkAsk(id, channel, ask)).refused) throw new ApiRequestError("ask_ad", 400);
      const old = demoDrafts.get(`${id}/${channel}`);
      const dr: DemoDraft = old ?? { list: [{ id: "v0", ask: "", extra: "" }], at: 0, approved: true };
      dr.offer ??= { at: dr.at, approved: dr.approved, status: a.status, sha: a.content_sha256 };
      dr.list.push({ id: `v${dr.list.length}`, ask, extra: "Здесь будет текст, переписанный по вашей просьбе.\n\n" });
      return demoShow(a, channel, dr, dr.list.length - 1);
    },
    async setDraftVersion(id, channel, version) {
      const a = await demoDraftArticle(id, channel);
      const dr = demoDrafts.get(`${id}/${channel}`);
      const at = dr?.list.findIndex((v) => v.id === version) ?? -1;
      if (!dr || at < 0) throw new ApiRequestError("not_found", 404);
      return demoShow(a, channel, { ...dr, offer: undefined }, at);
    },
    async approveDraft(id, channel, { sha, on }) {
      const a = await demoDraftArticle(id, channel);
      const key = `${id}/${channel}`, dr = demoDrafts.get(key);
      if (channel === "site") throw new ApiRequestError("not_found", 404); // статью утверждает decideArticle
      if (!dr || sha !== `demo-${id}-${channel}-${dr.at}`) throw new ApiRequestError("stale_version", 409);
      demoDrafts.set(key, { ...dr, approved: on, offer: undefined });
      return withAnnouncements(a);
    },
    async drawPicture(id, channel, seen) { // демо не рисует: цвет картинки зависит от описания
      const a = await demoDraftArticle(id, channel);
      const own = demoPrompts.get(`${id}/${channel}`), style = own?.style ?? demoTemplates.find((t) => t.id === demoStyles.get(channel))?.text;
      if (!style) throw new ApiRequestError("ask_empty", 400);
      if (seen.style !== style || seen.scene !== (own?.scene ?? "")) throw new ApiRequestError("prompt_changed", 409);
      const ask = [style, own?.scene].filter(Boolean).join("\n");
      const key = `${id}/${channel}`, p = demoPictures.get(key) ?? { list: [], current: null };
      const made = `${channel}${p.list.length + 1}`;
      p.list = [...p.list, { id: made, ask }];
      demoPictures.set(key, p);
      return demoRepaint(a, channel, made);
    },
    async savePicturePrompt(id, channel, { style, scene, template, default: usual }) {
      const a = await demoDraftArticle(id, channel);
      if (demoNoWords(style) || scene && demoNoWords(scene)) throw new ApiRequestError("ask_empty", 400);
      const has = demoTemplates.some((t) => t.id === template);
      if (usual && !has) throw new ApiRequestError("template_gone", 409);
      demoPrompts.set(`${id}/${channel}`, { style, scene });
      if (usual && template) demoStyles.set(channel, template);
      else if (usual === false && template && demoStyles.get(channel) === template) demoStyles.delete(channel);
      return withAnnouncements(a);
    },
    async setPicture(id, channel, picture) {
      const a = await demoDraftArticle(id, channel);
      if (picture !== null && !demoPictures.get(`${id}/${channel}`)?.list.some((x) => x.id === picture)) throw new ApiRequestError("not_found", 404);
      return demoRepaint(a, channel, picture);
    },
    async getPostPicture(id, picture) {
      need();
      await delay(100);
      const n = picture === "original" ? 0 : ["tg", "site"].map((c) => demoPictures.get(`${id}/${c}`)?.list.findIndex((x) => x.id === picture) ?? -1).find((x) => x >= 0) ?? -1;
      if (n < 0) throw new ApiRequestError("not_found", 404);
      const fill = picture === "original" ? "#12355b" : ["#ffd9c7", "#cfe6d8", "#dcd6f3"][n % 3];
      return new Blob([`<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="${fill}"/><circle cx="640" cy="360" r="220" fill="#2451dc"/></svg>`], { type: "image/svg+xml" });
    },
    async savePictureTemplate(id, { name, text }) {
      const a = await demoDraftArticle(id, "site");
      if (demoNoWords(text)) throw new ApiRequestError("ask_empty", 400);
      if (!name.trim()) throw new ApiRequestError("template_name", 400);
      const old = demoTemplates.find((t) => t.name === name.trim());
      if (old) old.text = text; else demoTemplates.push({ id: `t${demoTemplates.length + 1}-${Date.now()}`, name: name.trim(), text });
      return withAnnouncements(a);
    },
    async deletePictureTemplate(id, template) {
      const a = await demoDraftArticle(id, "site");
      const at = demoTemplates.findIndex((t) => t.id === template);
      if (at >= 0) demoTemplates.splice(at, 1);
      for (const [channel, t] of demoStyles) if (t === template) demoStyles.delete(channel);
      return withAnnouncements(a);
    },
    async declineAnnouncement(id, channel) {
      need();
      await delay();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      const a = state.articles.find((x) => x.id === id);
      if (!a || channel !== "tg") throw new ApiRequestError("not_found", 404);
      if (!withAnnouncements(a).announcements?.length) throw new ApiRequestError("not_decidable", 409);
      declinedAnnouncements.add(id);
      return withAnnouncements(a);
    },
    async getArticleMedia(id, name) {
      need();
      await delay(100);
      const a = state.articles.find((x) => x.id === id);
      const known = a && (a.cover?.name === name || a.blocks.some((b) => b.type === "image" && b.name === name));
      if (!known) throw new ApiRequestError("not_found", 404);
      return new Blob(['<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="600"><rect width="1000" height="600" fill="#dfe8f3"/></svg>'], { type: "image/svg+xml" });
    },
    async decideArticle(id, d: ArticleDecision) {
      need();
      await delay();
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!d.content_sha256) throw new ApiRequestError("version_required", 400);
      if (d.content_sha256 !== a.content_sha256) throw new ApiRequestError("stale_version", 409);
      if (a.status === "withdrawn") throw new ApiRequestError("withdrawn", 409);
      if (a.status !== "in_review") throw new ApiRequestError("not_decidable", 409);
      if (d.decision === "approve") {
        const dr = demoDrafts.get(`${id}/site`);
        if (dr) dr.offer = undefined;
        a.status = "approved";
        a.publish_target ??= { ready: true, kind: "wordpress", reason: null };
      }
      else if (d.decision === "request_revision") {
        a.status = "revision_requested";
        a.client_comment = d.comment;
      } else {
        a.status = "rejected";
        a.client_comment = d.comment;
      }
      a.updated_at = new Date().toISOString();
      save();
      return withAnnouncements(a);
    },
    async getManualState(articleId): Promise<ManualState> {
      need();
      await delay(100);
      const a = state.articles.find((x) => x.id === articleId);
      if (!a) throw new ApiRequestError("not_found", 404);
      const paused = pausedAt !== null;
      const ready = a.status === "approved" || a.status === "scheduled";
      const m = manualOf(a);
      const row: ManualRow = {
        channel: "site",
        mode: m.mode,
        status: m.published ? "published" : "pending",
        url: m.url,
        published_at: m.at,
        ready: m.mode === "manual" && !m.published && ready && !paused,
        can_take: m.mode === "auto" && !m.published && ready && !paused,
        can_release: m.mode === "manual" && !m.published && !m.textShown,
        reason: m.published || ready ? (paused && !m.published ? "paused" : null) : "not_approved",
      };
      return { paused, rows: a.status === "published" || ready ? [row] : [] };
    },
    async takeManual(articleId, channel) {
      need();
      const m = manualGuard(articleId, channel);
      if (pausedAt) throw new ApiRequestError("paused", 409);
      m.mode = "manual";
      save();
    },
    async releaseManual(articleId, channel) {
      need();
      const m = manualGuard(articleId, channel);
      if (m.textShown) throw new ApiRequestError("text_shown", 409);
      m.mode = "auto";
      save();
    },
    async getManualText(articleId, channel): Promise<ManualText> {
      need();
      const m = manualGuard(articleId, channel);
      if (pausedAt) throw new ApiRequestError("paused", 409);
      if (m.mode !== "manual") throw new ApiRequestError("not_manual", 409);
      if (m.published) throw new ApiRequestError("not_pending", 409);
      m.textShown = true;
      save();
      const a = state.articles.find((x) => x.id === articleId)!;
      return { channel: "site", title: a.title, meta_description: a.meta_description, body: "<h2>Как посчитать воздухообмен</h2>\n<p>Демо-текст статьи для вставки на сайт.</p>", format: "html" };
    },
    async markManualPublished(articleId, channel, url) {
      need();
      const m = manualGuard(articleId, channel);
      if (pausedAt) throw new ApiRequestError("paused", 409);
      if (m.mode !== "manual" || m.published) throw new ApiRequestError("not_pending", 409);
      if (!/^https:\/\/[^\s/@]+\.[^\s/@]+/.test(url)) throw new ApiRequestError("invalid_url", 400);
      if (!/^https:\/\/([^/]+\.)?ventprom\.example(\/|$)/.test(url)) throw new ApiRequestError("foreign_host", 400);
      m.published = true;
      m.url = url;
      m.at = new Date().toISOString();
      const a = state.articles.find((x) => x.id === articleId)!;
      a.status = "published";
      a.publish_at = m.at;
      save();
    },
    async listPublished(): Promise<PublishedList> {
      need();
      await delay(150);
      const items: PublishedList["items"] = [];
      for (const a of state.articles) {
        if (a.status !== "published") continue;
        const m = state.manual[a.id];
        const url = m?.url ?? `https://ventprom.example/${a.slug}/`;
        items.push({ article_id: a.id, title: a.title, channel: "site", manual: !!m, published_at: m?.at ?? a.publish_at, url, host: new URL(url).hostname, withdrawn: false });
        items.push({ article_id: a.id, title: a.title, channel: "tg", manual: false, published_at: m?.at ?? a.publish_at, url: "https://t.me/ventprom_demo/12", host: "t.me", withdrawn: false });
      }
      items.sort((x, y) => (y.published_at ?? "").localeCompare(x.published_at ?? ""));
      return { site_host: "ventprom.example", items };
    },
    async getPostResults() {
      need();
      await delay(120);
      return demoPostResults(state.scenario !== "fresh" && state.scenario !== "empty");
    },
    async listPublishedResults(): Promise<PublishedResults> {
      need();
      await delay(150);
      return buildPublishedResults();
    },
    async getArticleWorks() {
      need();
      await delay(120);
      if (state.scenario === "fresh" || state.scenario === "empty") return { status: "no_data", articles: 0, need: 20, more: [], less: [] };
      return { status: "ok", articles: 64, need: 20, more: ["статьи с ценами"], less: ["статьи на общие темы"] };
    },
    async getArticleCard(id: string): Promise<ArticleCard> {
      need();
      await delay(200);
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      return buildArticleCard(a, buildPublishedResults().items.find((i) => i.article_id === id) ?? null, state.scenario);
    },
    async getArticleReading(id: string): Promise<ArticleReading> {
      need();
      await delay(200);
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      return buildArticleReading(a, buildPublishedResults().items.find((i) => i.article_id === id) ?? null, state.scenario);
    },
    async listAuditReports() {
      need();
      await delay(150);
      return state.audit.map(auditSummary);
    },
    async getAuditReport(id) {
      need();
      await delay(150);
      const r = state.audit.find((x) => x.id === id);
      if (!r) throw new ApiRequestError("not_found", 404);
      return r;
    },
    async checkAuditClaim(key) {
      need();
      await delay(120);
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (key !== MOCK_AUDIT_KEY && key !== MOCK_AUDIT_KEY_FULL) throw new ApiRequestError("not_found", 404);
      const mine = state.audit.some((x) => x.id === (key === MOCK_AUDIT_KEY ? "r1" : "r2"));
      return { already: mine, report: { domain: "ventprom.example", domain_display: "ventprom.example", status: "done", created_at: "2026-12-10T09:00:00Z", checked_at: "2026-12-10T09:00:20Z" } };
    },
    async claimAuditReport(key) {
      need();
      await delay();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      if (!/^[A-Za-z0-9_-]{43}$/.test(key)) throw new ApiRequestError("bad_key", 422);
      if (key !== MOCK_AUDIT_KEY && key !== MOCK_AUDIT_KEY_FULL) throw new ApiRequestError("not_found", 404);
      const have = state.audit.find((x) => x.id === (key === MOCK_AUDIT_KEY ? "r1" : "r2"));
      if (have) return { claimed: false, report: auditSummary(have) };
      const r = { ...mockAuditReport(key === MOCK_AUDIT_KEY_FULL), claimed_at: new Date().toISOString() };
      state.audit.unshift(r);
      save();
      return { claimed: true, report: auditSummary(r) };
    },
    async getAuditPdf() {
      need();
      await delay(150);
      return new Blob(["Демо: в боевой версии здесь PDF отчета."], { type: "text/plain" });
    },
    async listAiKeys() {
      needAdmin();
      await delay(150);
      return { items: state.aiKeys.map((k) => ({ ...k })), fresh_until: freshUntil() };
    },
    async createAiKey(input: AiKeyInput) {
      needFresh();
      await delay();
      if (!goodBaseUrl(input.base_url)) throw new ApiRequestError("bad_base_url", 400);
      if (!input.key || !input.name || !input.model) throw new ApiRequestError("invalid_request", 422);
      if (state.aiKeys.some((k) => k.name === input.name)) throw new ApiRequestError("name_taken", 409);
      const k: AiKey = {
        id: `k${Date.now()}`,
        name: input.name,
        base_url: input.base_url,
        model: input.model,
        key_hint: hintOf(input.key),
        is_primary: false,
        status: "unchecked",
        check_error: null,
        checked_at: null,
        models_count: null,
        model_found: null,
        updated_at: new Date().toISOString(),
        updated_by: "Иван Петров",
      };
      state.aiKeys.push(k);
      if (input.is_primary || state.aiKeys.length === 1) makePrimary(k.id);
      save();
      return { ...k };
    },
    async updateAiKey(id: string, patch: AiKeyPatch) {
      needFresh();
      await delay();
      const k = keyById(id);
      if (patch.base_url !== undefined && patch.base_url !== k.base_url && !patch.key) throw new ApiRequestError("key_required", 400);
      if (patch.base_url !== undefined && !goodBaseUrl(patch.base_url)) throw new ApiRequestError("bad_base_url", 400);
      if (patch.name !== undefined && state.aiKeys.some((x) => x.id !== id && x.name === patch.name)) throw new ApiRequestError("name_taken", 409);
      if (patch.name === "") throw new ApiRequestError("bad_name", 400);
      if (patch.is_primary === false && k.is_primary) throw new ApiRequestError("primary_required", 400);
      if (patch.name !== undefined) k.name = patch.name;
      if (patch.base_url !== undefined) k.base_url = patch.base_url;
      if (patch.model !== undefined) k.model = patch.model;
      if (patch.key) k.key_hint = hintOf(patch.key);
      if (patch.key || patch.base_url !== undefined || patch.model !== undefined) {
        Object.assign(k, { status: "unchecked", check_error: null, checked_at: null, models_count: null, model_found: null });
      }
      if (patch.is_primary) makePrimary(id);
      k.updated_at = new Date().toISOString();
      k.updated_by = "Иван Петров";
      save();
      return { ...k };
    },
    async deleteAiKey(id: string) {
      needFresh();
      await delay();
      keyById(id);
      state.aiKeys = state.aiKeys.filter((k) => k.id !== id);
      if (state.aiKeys.length && !state.aiKeys.some((k) => k.is_primary)) state.aiKeys[0].is_primary = true;
      save();
    },
    async listAdmins(): Promise<AdminTeam> {
      needSuper();
      await delay(150);
      return {
        items: state.admins.map((u) => ({ ...u, sections: [...u.sections] })),
        invites: state.invites.map((i) => ({ ...i })),
        catalog: SECTION_CATALOG.map((x) => ({ ...x })),
        fresh_until: teamFreshUntil(),
      };
    },
    async grantAdmin(raw: string): Promise<AdminGrantResult> {
      needFresh();
      await delay();
      const key = canon(raw);
      const login = raw.trim(); // сервер показывает то, что ввели, а сравнивает ключи
      const known = state.admins.find((u) => canon(u.login) === key);
      if (known) throw new ApiRequestError(known.platform_role === "super_admin" ? "cannot_change_super_admin" : "already_admin", 409);
      if (state.invites.some((i) => canon(i.login) === key)) throw new ApiRequestError("already_invited", 409);
      if (key === "ya:disabled-user") throw new ApiRequestError("user_disabled", 409);
      if (key === "ya:existing-user") {
        const item: AdminUser = { id: `u${Date.now()}`, login: login, display_name: "Существующий Пользователь", platform_role: "admin", last_login_at: null, is_me: false, disabled: false, totp: false, sections: SECTION_CATALOG.filter((x) => x.default_for_admin).map((x) => x.key), projects: [] };
        state.admins.push(item);
        save();
        return { result: "granted", item: { ...item, sections: [...item.sections] } };
      }
      const now = Date.now();
      const invite: AdminInvite = { id: `i${now}`, login: login, created_at: new Date(now).toISOString(), expires_at: new Date(now + 7 * 24 * 3600_000).toISOString(), mail_status: login.includes("@") ? "accepted" : "no_email" };
      state.invites.push(invite);
      save();
      return { result: "invited", invite: { ...invite } };
    },
    async setAdminSections(userId: string, sections: string[]): Promise<AdminUser> {
      needSuper();
      needFresh();
      await delay();
      const u = state.admins.find((x) => x.id === userId);
      if (!u) throw new ApiRequestError("not_found", 404);
      if (u.is_me) throw new ApiRequestError("cannot_change_self", 409);
      if (u.platform_role === "super_admin") throw new ApiRequestError("cannot_change_super_admin", 409);
      const grantable = SECTION_CATALOG.filter((x) => x.grantable).map((x) => x.key);
      if (!Array.isArray(sections) || sections.some((k) => !grantable.includes(k))) throw new ApiRequestError("unknown_section", 400);
      u.sections = grantable.filter((k) => sections.includes(k));
      save();
      return { ...u, sections: [...u.sections] };
    },
    async revokeAdmin(userId: string, keep: string[]) {
      needFresh();
      await delay();
      const u = state.admins.find((x) => x.id === userId);
      if (!u) throw new ApiRequestError("not_found", 404);
      if (u.is_me) throw new ApiRequestError("cannot_change_self", 409);
      if (u.platform_role === "super_admin") throw new ApiRequestError("cannot_change_super_admin", 409);
      if (u.projects.some((p) => !keep.includes(p.id))) throw new ApiRequestError("has_projects", 409);
      state.admins = state.admins.filter((x) => x.id !== userId);
      save();
    },
    async setAdminDisabled(userId: string, disabled: boolean): Promise<AdminUser> {
      needFresh();
      await delay();
      const u = state.admins.find((x) => x.id === userId);
      if (!u) throw new ApiRequestError("not_found", 404);
      if (u.is_me) throw new ApiRequestError("cannot_change_self", 409);
      if (u.platform_role === "super_admin") throw new ApiRequestError("cannot_change_super_admin", 409);
      u.disabled = disabled;
      save();
      return { ...u };
    },
    async resetAdminTotp(userId: string): Promise<AdminUser> {
      needFresh();
      await delay();
      const u = state.admins.find((x) => x.id === userId);
      if (!u) throw new ApiRequestError("not_found", 404);
      if (u.is_me) throw new ApiRequestError("cannot_change_self", 409);
      if (u.platform_role === "super_admin") throw new ApiRequestError("cannot_change_super_admin", 409);
      if (!u.totp) throw new ApiRequestError("totp_not_enrolled", 409);
      u.totp = false;
      save();
      return { ...u };
    },
    async totpState(): Promise<TotpState> {
      await delay(80);
      const fresh = state.reauth ? null : new Date(Date.now() + 10 * 60_000).toISOString();
      return { enrolled: true, session_verified: true, fresh_until: fresh, setup_allowed: !state.reauth, confirmed_at: "2026-12-01T09:00:00Z", recovery_left: 10, locked_until: null, blocked: false };
    },
    async totpSetup(): Promise<TotpSetup> {
      await delay(80);
      // демо-секрет: в демо нет сервера, подключать его в настоящее приложение незачем
      return { secret: "DEMODEMODEMODEMODEMODEMODEMODEMO", otpauth_uri: "otpauth://totp/Echo%20AI%3Ademo?secret=DEMODEMODEMODEMODEMODEMODEMODEMO&issuer=Echo%20AI", qr_svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 3 3" width="200" height="200"><path d="M0 0h1v1h-1zM2 0h1v1h-1zM1 1h1v1h-1zM0 2h1v1h-1z"/></svg>', expires_in: 900 };
    },
    async totpConfirm(code: string): Promise<string[]> {
      await delay(80);
      if (!/^\d{6}$/.test(code.replace(/\s/g, ""))) throw new ApiRequestError("bad_code", 400, { attempts_left: 4 });
      return Array.from({ length: 10 }, (_, i) => `demo${i}-codes`);
    },
    async totpVerify(code: string): Promise<TotpVerifyResult> {
      await delay(80);
      if (!/^\d{6}$/.test(code.replace(/\s/g, ""))) throw new ApiRequestError("bad_code", 400, { attempts_left: 4 });
      state.reauth = false;
      codeNeeded = false;
      save();
      return { method: "totp", fresh_until: new Date(Date.now() + 10 * 60_000).toISOString(), recovery_left: 10 };
    },
    async totpRecovery(): Promise<string[]> {
      await delay(80);
      return Array.from({ length: 10 }, (_, i) => `demo${i}-codes`);
    },
    async totpDisable(code: string): Promise<void> {
      await delay(80);
      if (!/^\d{6}$/.test(code.replace(/\s/g, ""))) throw new ApiRequestError("bad_code", 400, { attempts_left: 4 });
    },
    async prepareClient() {
      throw new ApiRequestError("mode_changed", 409);
    },
    async listClientInvites(): Promise<ClientInviteList> {
      need();
      // как на сервере: нужен раздел «Клиенты», тарифы видит только тот, кто их назначает
      if (state.scenario !== "admin" && state.scenario !== "staff") throw new ApiRequestError("admin_only", 403);
      await delay(120);
      return {
        items: clientInvites.map((i) => ({ ...i })),
        can_set_plan: state.scenario === "admin",
        plans: state.scenario === "admin" ? [{ id: "plan-start", title: "Старт", articles_per_month: 4, term_months: 3, price_minor: 1_230_000 }] : [],
        ttl_days: 14,
        fresh_until: teamFreshUntil(),
        signup_closed: false,
      };
    },
    async createClientInvite(input: ClientInviteInput): Promise<ClientInvite> {
      needFresh();
      await delay();
      const email = input.email.trim().toLowerCase();
      if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/.test(email)) throw new ApiRequestError("invalid_email", 400);
      if (clientInvites.some((i) => i.email === email && i.status === "invited")) throw new ApiRequestError("already_invited", 409);
      const at = Date.now();
      const item: ClientInvite = {
        id: `ci${at}`, email, company: input.company?.trim() || null,
        site_url: input.site_url?.trim() ? `https://${input.site_url.trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "")}` : null,
        plan_title: input.plan_id ? "Старт" : null,
        contact_name: input.contact_name?.trim() || null, contact_phone: input.contact_phone?.trim() || null, note: input.note?.trim() || null,
        kind: input.plan_id ? input.kind ?? "paid" : null,
        price_minor: input.plan_id && (input.kind ?? "paid") === "paid" ? input.price_minor ?? 1_230_000 : null,
        term_months: input.months ?? null, trial_days: input.trial_days ?? null,
        start_mode: input.plan_id ? input.start_mode ?? "signup" : null, start_on: input.start_on ?? null, package_applied_at: null,
        status: "invited", created_at: new Date(at).toISOString(), created_by: "Иван",
        expires_at: new Date(at + 14 * 86_400_000).toISOString(), registered_at: null, client_id: null, client_name: null, stage: null,
        mail_status: "accepted", mail_sent_at: new Date(at).toISOString(), mail_count: 1, can_resend: true,
        resend_after: new Date(at + 10 * 60_000).toISOString(),
      };
      clientInvites = [item, ...clientInvites];
      return { ...item };
    },
    async resendClientInvite(inviteId: string): Promise<ClientInvite> {
      needFresh();
      await delay();
      const i = clientInvites.find((x) => x.id === inviteId);
      if (!i) throw new ApiRequestError("not_found", 404);
      if (i.resend_after && Date.parse(i.resend_after) > Date.now()) throw new ApiRequestError("resend_too_soon", 429);
      const at = Date.now();
      Object.assign(i, { status: "invited", mail_count: i.mail_count + 1, mail_sent_at: new Date(at).toISOString(), resend_after: new Date(at + 10 * 60_000).toISOString(), expires_at: new Date(at + 14 * 86_400_000).toISOString(), mail_status: "accepted", can_resend: i.mail_count + 1 < 5 });
      return { ...i };
    },
    async cancelClientInvite(inviteId: string) {
      needFresh();
      await delay();
      if (inviteId.startsWith("seat-")) return void delete demoLogins[inviteId.slice(5)];
      if (!clientInvites.some((i) => i.id === inviteId)) throw new ApiRequestError("not_found", 404);
      clientInvites = clientInvites.filter((i) => i.id !== inviteId);
    },
    async cancelAdminInvite(inviteId: string) {
      needFresh();
      await delay();
      if (!state.invites.some((i) => i.id === inviteId)) throw new ApiRequestError("not_found", 404);
      state.invites = state.invites.filter((i) => i.id !== inviteId);
      save();
    },
    async listAudit(q: AuditQuery = {}): Promise<AuditPage> {
      await delay(150);
      const seed: AuditEntry[] = [
        { id: "3", at: "2026-12-10T12:05:00Z", actor_role: "super_admin", actor_name: "Иван", action: "signup.mode", object_id: "signup_mode", detail: { before: "closed", after: "allowlist" } },
        { id: "2", at: "2026-12-10T12:01:00Z", actor_role: "super_admin", actor_name: "Иван", action: "admin.grant", object_id: "demo", detail: { sections: ["articles", "clients"] } },
        { id: "1", at: "2026-12-09T09:00:00Z", actor_role: "system", actor_name: null, action: "role.grant_super_admin", object_id: "demo", detail: {} },
      ];
      const all = seed.filter((e) => !q.action || e.action === q.action || e.action.startsWith(`${q.action}.`));
      return { items: all, next_before: null };
    },
    async listSiteAudits() {
      needAdmin();
      await delay(150);
      const shown = demoSiteAudits.map((a) => ({ ...a }));
      for (const a of demoSiteAudits) if (a.status === "running") Object.assign(a, { status: "done", site_status: "ok", checked_at: NOW, pages_checked: null, pages_total: null, pdf: true });
      return shown;
    },
    async startSiteAudit(url, again = false) {
      needAdmin();
      await delay(120);
      const domain = url.replace(/^https?:\/\//, "").replace(/\/.*$/, "").toLowerCase();
      if (!/^[^\s:@]+\.[^\s:@\d][^\s:@]*$/.test(domain)) throw new ApiRequestError("bad_url", 422);
      const saved = demoSiteAudits.find((a) => a.domain === domain && a.pdf);
      if (saved && !again) return { id: saved.id, domain, saved_at: saved.checked_at };
      const id = `s${demoSiteAudits.length}`;
      demoSiteAudits.unshift({ id, domain, status: "running", site_status: null, by: "Вы", created_at: NOW, checked_at: null, pages_checked: 12, pages_total: 40, error: null, pdf: false });
      return { id, domain, saved_at: null };
    },
    async getSiteAuditPdf() {
      needAdmin();
      throw new ApiRequestError("demo_pdf", 409);
    },
    async getSiteBot() {
      needAdmin();
      await delay(120);
      if (demoSiteBot.code_pending) demoSiteBot = { linked: true, code_pending: false, bot: "echo_demo_bot" };
      return { ...demoSiteBot };
    },
    async issueSiteBotCode() {
      needAdmin();
      await delay(120);
      demoSiteBot.code_pending = true;
      return { link: "https://t.me/echo_demo_bot?start=site-demodemodemodemodemode", expires_at: new Date(Date.now() + 30 * 60_000).toISOString() };
    },
    async unlinkSiteBot() {
      needAdmin();
      await delay(120);
      demoSiteBot = { linked: false, code_pending: false, bot: "echo_demo_bot" };
      return { ...demoSiteBot };
    },
    async listAuditLeads(q = {}): Promise<AuditLeadPage> {
      needAdmin();
      await delay(150);
      const items = demoLeads.filter((l) => !q.status || l.status === q.status).map(publicLead);
      return { items, next_before: null, counts: leadCounts(), retention_days: 365, revoke_working_days: 10 };
    },
    async revealAuditLead(id, expectedLeadAt) {
      needAdmin();
      await delay(120);
      const l = currentDemoLead(id, expectedLeadAt);
      return { id, kind: l.contact_kind ?? "", value: l.value, email: l.email ?? null };
    },
    async listOrganizations() {
      needSuper();
      const projects = demoFin.clients.filter((c) => c.id !== "c1").map((c) => {
        const terms = demoCommerce(c.id);
        return { id: c.id, name: c.name, site_url: c.site_url, slug: c.id, organization_id: null, link_id: null,
          active: true, covered: ["paid", "expiring"].includes(terms.finance_status ?? ""), mrr_minor: terms.price_minor };
      });
      return { today: DEMO_TODAY, organizations: [], projects, history: [] };
    },
    async renameOrganization() { throw new ApiRequestError("demo_only", 409); },
    async createOrganization() { throw new ApiRequestError("demo_only", 409); },
    async setOrganization() { throw new ApiRequestError("demo_only", 409); },
    async getProfitability(month, byArticles) {
      needSuper();
      if (month && month !== DEMO_TODAY.slice(0, 7)) throw new ApiRequestError("not_found", 404);
      // Демо содержит отметки оплат. Истории договоров и расходов в нем нет.
      const sites = demoFin.clients.map((c) => {
        const internal = c.id === "c1";
        const payments = demoFin.payments.filter((p) => p.client_id === c.id && !p.voided_at &&
          p.paid_on >= DEMO_TODAY.slice(0, 7) + "-01" && p.paid_on <= DEMO_TODAY);
        return { id: c.id, name: c.name, site_url: c.site_url, articles: 0, organization_id: null,
          organization_state: internal ? "internal" as const : "missing" as const,
          accrual_state: internal ? "internal" as const : "changed" as const,
          marked_minor: payments.length ? payments.reduce((sum, p) => sum + p.amount_minor, 0) : null,
          accrued_minor: null, covered_minor: null, direct_minor: null, models_minor: null,
          unknown_probes: 0, conflict: false, margin_minor: null, share_minor: null, result_minor: null };
      });
      return { month: DEMO_TODAY.slice(0, 7), today: DEMO_TODAY, through: DEMO_TODAY,
        grouping_until: DEMO_TODAY + "T12:00:00+03:00", by_articles: byArticles,
        organizations: [], sites, entries: [], transactions: [], subscription_minor: null,
        allocated_minor: null, direct_minor: null };
    },
    async getFinanceViewProfit(month) {
      needSuper();
      const row = (id: string, name: string, accrued: number | null, cost: number | null) => ({ id, name, site_url: `https://${id}.example`, accrued_minor: accrued,
        accrual_state: accrued === null ? "price_missing" as const : "estimated" as const, cost_minor: cost,
        profit_minor: accrued === null || cost === null ? null : accrued - cost, cost_incomplete: false });
      const rows = [row("c3", "Пекарня (демо)", 2_400_000, 2_700_000), row("c2", "ВентПром (демо)", 3_600_000, 1_800_000), row("c4", "Цветы (демо)", 3_000_000, null)];
      return { month, today: DEMO_TODAY, through: DEMO_TODAY, rows, accrued: { amount_minor: 9_000_000, known: 3 }, cost: { amount_minor: 4_500_000, known: 2, incomplete: 0 },
        profit: { amount_minor: 1_500_000, known: 2, accrued_minor: 6_000_000 }, shared_minor: 1_200_000, shared_incomplete: false };
    },
    async getFinanceViewAccount(month) {
      needSuper();
      const line = (day: string | null, direction: "in" | "out", amount: number, title: string, category: string | null) =>
        ({ day: day && `${month}-${day}`, direction, amount_minor: amount, title, category });
      return { month, today: DEMO_TODAY, account: { name: "ECHO AI, …4821", currency: "RUB", read_at: DEMO_TODAY + "T12:00:00+03:00" }, complete: true, foreign_rows: 0, mismatch: false,
        opening: { amount_minor: 5_400_000, reason: null }, closing: { amount_minor: 6_700_000, reason: null }, in_minor: 3_600_000, out_minor: 2_300_000,
        lines: [line("07", "out", 500_000, "Не размечено", null), line("05", "in", 3_600_000, "ВентПром (демо)", "Оплата от клиента"), line("02", "out", 800_000, "ООО Хостинг (демо)", "Хостинг и домены"), line(null, "out", 1_000_000, "Вывод владельцу", null)] };
    },
    async getReceipts() {
      needSuper();
      const known = ["c2", "c4"];
      const added = Object.keys(demoPackages).filter((id) => !known.includes(id) && demoPackages[id].some((p) => !p.closed && p.kind === "paid")).flatMap((id) => demoClient(id) ?? []);
      const open = demoReceipts.filter((x) => !x.bound);
      return { account: "ECHO AI, …4821", today: DEMO_TODAY, read_at: DEMO_TODAY + "T12:00:00+03:00", read_failed: false, total: open.length, items: open.map(({ bound: _, ...x }) => x),
        clients: [
          { id: "c2", name: "ВентПром (демо)", site_url: "https://ventprom.example", next_from: DEMO_TODAY, awaits_first_article: false, terms: "p2", price_minor: 3_600_000 },
          { id: "c4", name: "Цветы (демо)", site_url: "https://c4.example", next_from: DEMO_TODAY, awaits_first_article: true, terms: "p4", price_minor: 3_000_000 },
          ...added.map((c) => {
            const p = demoPackages[c.id].find((x) => !x.closed)!;
            return { id: c.id, name: c.name, site_url: c.site_url, next_from: p.started_on, awaits_first_article: false, terms: p.id ?? c.id, price_minor: p.price_minor ?? null };
          }),
        ],
        recent: demoReceipts.flatMap(({ bound, id, day, amount_minor, currency }) => (bound ? [{ id, payment_id: id, day, amount_minor, currency, ...bound }] : [])), recent_more: false };
    },
    async getReceiptsWaiting() {
      needSuper();
      return { total: demoReceipts.filter((x) => !x.bound).length, read_failed: false };
    },
    async getLinkedReceipts() { return { items: (await this.getReceipts()).recent ?? [], more: false }; },
    async assignReceipt(id, input) {
      needFresh();
      const row = demoReceipts.find((x) => x.id === id && !x.bound);
      if (!row) throw new ApiRequestError("receipt_not_open", 409);
      const bound = { client_name: input.client_id === "c4" ? "Цветы (демо)" : demoClient(input.client_id)?.name ?? "", period_from: input.period_from, period_to: input.period_to };
      row.bound = bound;
      demoFin.payments.push({ id: `pay-${id}`, client_id: input.client_id, amount_minor: row.amount_minor, currency: row.currency, paid_on: row.day, period_from: input.period_from, period_to: input.period_to, product_label: null, note: "",
        created_at: new Date().toISOString(), voided_at: null, void_reason: null, monthly: [], link: "ok", transaction: null });
      return { id, ...bound };
    },
    async undoReceipt(id) {
      needFresh();
      const row = demoReceipts.find((x) => x.id === id && x.bound);
      if (!row) throw new ApiRequestError("receipt_not_linked", 409);
      delete row.bound;
      return { id };
    },
    async recordSiteCost() { throw new ApiRequestError("demo_only", 409); },
    async voidSiteCost() { throw new ApiRequestError("demo_only", 409); },
    async listLeadAttribution() { return { enabled: false, total: 0, linked: 0, credited: 0, items: [] }; },
    async assignLeadCredit() { throw new ApiRequestError("demo_only", 409); },
    async getSales(q = {}) {
      if (!salesOn) return { enabled: false };
      needAdmin();
      const word = q.q?.trim().toLowerCase();
      const items = demoLeads.filter((l) => {
        const talk = saleEvents[l.id]?.[0], notes = demoNotes[l.id] ?? [];
        return (!q.status || l.status === q.status) && (!q.kind || l.contact_kind === q.kind) && (!q.result || talk?.result === q.result)
          && (!q.owner || (q.owner === "none" ? !talk : talk?.owner_id === q.owner))
          && (q.due !== "now" || (!!talk?.next_on && talk.next_on <= DEMO_TODAY))
          && (!word || [l.domain, DEMO_STAFF[talk?.owner_id ?? ""], talk?.step, ...notes.map((n) => n.text)].join(" ").toLowerCase().includes(word));
      });
      const count = (status: string) => items.filter((l) => l.status === status).length;
      return structuredClone({ enabled: true as const, today: DEMO_TODAY, me: "demo", staff: Object.keys(DEMO_STAFF), names: DEMO_STAFF,
        summaries: Object.fromEntries(items.flatMap((l) => (saleEvents[l.id] ? [[l.id, saleEvents[l.id][0]]] : []))),
        notes: Object.fromEntries(items.flatMap((l) => (demoNotes[l.id]?.length ? [[l.id, { count: demoNotes[l.id].length, last: demoNotes[l.id][0].text }]] : []))),
        page: { items: items.map(publicLead), next_before: null, counts: { new: count("new"), in_work: count("in_work"), done: count("done"), total: items.length },
          retention_days: 365, revoke_working_days: 10 },
        site: { days: 28, runs: 14, checked: 9, shown: 8, leads: 3, without: [
          { domain: "primer-okna.ru", at: `${DEMO_TODAY}T09:20:00+03:00`, shown: true, page: "Продвижение B2B" },
          { domain: "primer-mebel.ru", at: `${DEMO_TODAY}T08:05:00+03:00`, shown: false }] } });
    },
    async getSale(id) { return demoSaleView(id); },
    async recordSale(id, input) {
      const lead = demoSale(id, input.expected_lead_at);
      await delay(120);
      if (input.kind === "link" || input.kind === "unlink") throw new ApiRequestError("demo_only", 409);
      if ((saleEvents[id]?.[0]?.revision ?? null) !== input.revision) throw new ApiRequestError("stale_sale", 409);
      if (input.kind === "reopen") {
        lead.status = "in_work";
        pushSale(id, "start", { next_on: null, step: null, ...(saleEvents[id]?.[0]?.result === "declined" ? { result: null, reason: null } : {}) });
      } else {
        const { owner_id, next_on, step } = input;
        pushSale(id, input.kind, { owner_id, next_on, step, ...(input.kind === "contact" ? { result: input.result, reason: input.reason } : {}) });
        if (input.kind === "contact" && input.result === "declined") lead.status = "done";
      }
      return demoSaleView(id);
    },
    async addLead(input) {
      needAdmin();
      await delay(150);
      const domain = input.site.replace(/^https?:\/\//, "").replace(/\/.*$/, "").toLowerCase();
      if (!domain.includes(".")) throw new ApiRequestError("bad_url", 422);
      if (demoLeads.some((l) => l.domain === domain && l.value === input.contact)) throw new ApiRequestError("lead_exists", 409);
      const at = new Date().toISOString(), id = `l${++demoSaleSeq}`;
      const lead = { id, domain, lead_at: at, expires_at: "2027-12-11T09:00:00Z", status: "in_work" as const, contact_kind: input.contact_kind,
        contact_masked: input.contact_kind === "phone" ? "+7********00" : "@de***", contact_readable: true, consent_version: "manual",
        report_status: "queued", site_status: null, can_recheck: false, checked_at: null, claimed: false, page: null, test: false, mail: null, value: input.contact };
      demoLeads.unshift(lead);
      pushSale(id, "start", { source: input.source, owner_id: "demo" });
      window.setTimeout(() => Object.assign(lead, { report_status: "done", site_status: "ok", checked_at: new Date().toISOString() }), 3000);
      return publicLead(lead);
    },
    async recheckLead(id, expectedLeadAt) {
      const lead = demoSale(id, expectedLeadAt);
      Object.assign(lead, { report_status: "queued", site_status: null, can_recheck: false });
      window.setTimeout(() => Object.assign(lead, { report_status: "done", site_status: "ok", checked_at: new Date().toISOString() }), 3000);
      return publicLead(lead);
    },
    async saveSaleNote(id, expectedLeadAt, text, noteId) {
      demoSale(id, expectedLeadAt);
      await delay(120);
      const notes = demoNotes[id] ??= [];
      const at = notes.findIndex((n) => n.id === noteId);
      if (noteId && at < 0) throw new ApiRequestError("note_not_found", 404);
      if (noteId && !notes[at].mine) throw new ApiRequestError("not_your_note", 403);
      if (text === null) notes.splice(at, 1);
      else if (noteId) notes[at] = { ...notes[at], text, edited_at: new Date().toISOString() };
      else notes.unshift({ id: `n${++demoSaleSeq}`, author_id: "demo", at: new Date().toISOString(), edited_at: null, text, mine: true });
      return demoSaleView(id);
    },
    async listAuditProposals(id) {
      return { enabled: true, source: demoEvidence(id), lead_at: demoLeads.find((item) => item.id === id)?.lead_at ?? "", items: versions.slice() };
    },
    async createAuditProposal(id, content, expectedLeadAt) {
      const source = demoEvidence(id);
      if (demoLeads.find((item) => item.id === id)?.lead_at !== expectedLeadAt) throw new ApiRequestError("lead_changed", 409);
      const item: AuditProposal = { id: String(versions.length + 1), status: "draft", version: versions.length + 1,
        author: "Менеджер", created_at: NOW, approved_by: null, approved_at: null, source, content: { ...content } };
      versions.unshift(item);
      return item;
    },
    async approveAuditProposal(id, version) {
      demoEvidence(id);
      const at = versions.findIndex((v) => v.id === version);
      if (at < 0) throw new ApiRequestError("not_found", 404);
      const approved: AuditProposal = { ...versions[at], status: "approved", approved_by: "Менеджер", approved_at: NOW };
      versions[at] = approved;
      return approved;
    },
    async getAuditLeadPdf(id, expectedLeadAt) {
      needAdmin();
      currentDemoLead(id, expectedLeadAt);
      throw new ApiRequestError("demo_pdf", 409);
    },
    async setAuditLeadStatus(id, status, expectedLeadAt) {
      needAdmin();
      await delay(120);
      const l = currentDemoLead(id, expectedLeadAt);
      const order = { new: 0, in_work: 1, done: 2 };
      if (order[status] <= order[l.status ?? "new"]) throw new ApiRequestError("bad_transition", 409);
      l.status = status;
      pushSale(id, status === "in_work" ? "start" : "finish", { next_on: null, step: null, ...(saleEvents[id] ? {} : { owner_id: "demo" }) });
      return publicLead(l);
    },
    async eraseAuditLead(id, _input, expectedLeadAt) {
      needAdmin();
      await delay(150);
      const lead = currentDemoLead(id, expectedLeadAt);
      demoLeads.splice(demoLeads.indexOf(lead), 1);
      return { erased: 1, unreadable: 0, incomplete: false, working_days: 0, overdue: false };
    },
    async eraseAuditLeadsByContact(kind: LeadContactKind, value: string) {
      needAdmin();
      await delay(150);
      const v = value.trim().toLowerCase().replace(/^@/, "");
      let erased = 0;
      for (let i = demoLeads.length - 1; i >= 0; i--) {
        const l = demoLeads[i];
        if (kind === "email" ? l.email === v : l.contact_kind === kind && l.value.toLowerCase().replace(/^@/, "") === v) {
          if (revokeKey && kind === "phone") localStorage.setItem(revokeKey, crypto.randomUUID());
          demoLeads.splice(i, 1);
          erased++;
        }
      }
      return { erased, unreadable: 0, incomplete: false, working_days: 0, overdue: false };
    },
    async stopAuditLeadMail(email: string) {
      needAdmin();
      await delay(150);
      const v = email.trim().toLowerCase();
      if (!/^\S+@\S+\.\S+$/.test(v)) throw new ApiRequestError("bad_contact", 422);
      const mine = demoLeads.filter((l) => l.email === v && (l.mail?.news === "waiting" || l.mail?.news === "on"));
      for (const l of mine) if (l.mail) l.mail = { ...l.mail, news: "off" };
      return { stopped: mine.length, unreadable: 0 };
    },
    async getAuditConsent() {
      needAdmin();
      await delay(120);
      return consentView();
    },
    async setAuditConsent(version: string, confirmed: string[]) {
      needFresh();
      await delay(200);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(version)) throw new ApiRequestError("bad_version", 422);
      if (confirmed.length !== 4) throw new ApiRequestError("checklist_incomplete", 422);
      demoConsent.enabled = true;
      demoConsent.version = version;
      return consentView();
    },
    async disableAuditConsent() {
      needSuper();
      await delay(150);
      demoConsent.enabled = false;
      demoConsent.version = null;
      return consentView();
    },
    async setClientTest(clientId: string, test: boolean, tag: TestTag | null = null): Promise<void> {
      needAdmin();
      await delay(100);
      demoMarks[clientId] = { ...demoMarks[clientId], test, test_tag: test ? tag : null };
    },
    async setClientArchived(clientId: string, archived: boolean): Promise<void> {
      needAdmin();
      await delay(100);
      demoMarks[clientId] = { ...demoMarks[clientId], archived };
    },
    async setClientHidden(clientId: string, hidden: boolean): Promise<void> {
      needSuper();
      await delay(100);
      demoMarks[clientId] = { ...demoMarks[clientId], hidden };
    },
    async pauseClientPublishing(): Promise<void> {
      await delay(100);
    },
    async resumeClientPublishing(): Promise<void> {
      await delay(100);
    },
    // Набор тем стратегии (Issue #452): в демо набор проверяется только на JSON и список тем.
    // Формат статьи канала «репозиторий сайта» (этап 4а, Issue #754): в демо доступ есть, формат не подтвержден.
    async getClientRepoAccess(): Promise<AdminRepoAccess> {
      needAdmin();
      await delay(80);
      return { ...demoRepoAccess, proposal: demoRepoAccess.status === "no_format" ? { ...demoRepoSuggestion(), proposed_at: "2026-12-15T10:00:00Z", stale: false } : null };
    },
    async suggestClientRepoFormat(): Promise<AdminRepoFormatSuggestion> {
      needAdmin();
      await delay(150);
      return demoRepoSuggestion();
    },
    async setClientRepoFormat(_clientId: string, format: AdminRepoFormat, _repo?: string | null): Promise<AdminRepoAccess> {
      needAdmin();
      await delay(100);
      demoRepoAccess = { ...demoRepoAccess, status: "active", format: { ...format } };
      return { ...demoRepoAccess };
    },
    async getClientWebmasterQueries(): Promise<AdminWebmasterQueries> {
      needAdmin();
      await delay(100);
      return demoWebmasterQueries;
    },
    async getClientBaseline(clientId: string): Promise<AdminBaseline> {
      needAdmin();
      await delay(80);
      return demoBaseline(clientId);
    },
    async startClientBaseline(clientId: string): Promise<AdminBaseline> {
      needAdmin();
      await delay(100);
      const view = demoBaseline(clientId);
      if (view.changed) throw new ApiRequestError("already_changed", 409);
      if (demoBaselines[clientId]) throw new ApiRequestError("exists", 409);
      demoBaselines[clientId] = { state: "draft", items: [], control: { url: null, reason: null }, sealed_at: null, created_at: new Date().toISOString() };
      syncListBaseline(clientId);
      return demoBaseline(clientId);
    },
    async captureClientBaseline(clientId: string): Promise<AdminBaseline> {
      needAdmin();
      await delay(120);
      const b = draftOf(clientId);
      const at = new Date().toISOString();
      b.items = [
        ...b.items.filter((i) => i.source !== "indexing"),
        { id: "bi" + (b.items.length + 1), source: "indexing", origin: "yandex_webmaster", status: "ok", reason: null, subject: "https:ventprom.example:443", region: null, query: null, device: null, method: "projection", target_version: null, data: { articles_published: 0, articles_in_search: 0, pages_in_search: 42 }, period_from: null, period_to: null, captured_at: at, recorded_at: at },
      ];
      return demoBaseline(clientId, { indexing: "added", search: "stale", goals: "subject_changed", speed: "no_data" });
    },
    async addClientBaselineNoData(clientId: string, source: BaselineSource, origin: string, subject: string, reason: string): Promise<AdminBaseline> {
      needAdmin();
      await delay(80);
      const b = draftOf(clientId);
      if (!BASELINE_REASONS[reason]) throw new ApiRequestError("bad_reason", 400);
      const at = new Date().toISOString();
      const dims = source === "search" || source === "goals" ? "all" : null;
      b.items = [...b.items.filter((i) => i.source !== source), { id: "bi" + (b.items.length + 1), source, origin, status: "unavailable", reason, subject, region: dims, query: dims, device: dims, method: "manual", target_version: null, data: null, period_from: null, period_to: null, captured_at: at, recorded_at: at }];
      return demoBaseline(clientId);
    },
    async setClientBaselineControl(clientId: string, body: { control_url: string } | { control_reason: string }): Promise<AdminBaseline> {
      needAdmin();
      await delay(80);
      const b = draftOf(clientId);
      if ("control_url" in body) {
        const c = demoClients.find((x) => x.id === clientId);
        let host = "";
        try {
          host = new URL(body.control_url).hostname;
        } catch {
          throw new ApiRequestError("bad_control_url", 400);
        }
        if (!c?.site_url || host !== new URL(c.site_url).hostname) throw new ApiRequestError("control_other_site", 400);
        b.control = { url: body.control_url, reason: null };
      } else {
        if (!BASELINE_CONTROL[body.control_reason]) throw new ApiRequestError("bad_control_reason", 400);
        b.control = { url: null, reason: body.control_reason };
      }
      return demoBaseline(clientId);
    },
    async sealClientBaseline(clientId: string): Promise<AdminBaseline> {
      needAdmin();
      await delay(100);
      const b = draftOf(clientId);
      if (demoBaseline(clientId).missing.length) throw new ApiRequestError("incomplete", 409);
      if (!b.control.url && !b.control.reason) throw new ApiRequestError("control_missing", 409);
      b.state = "sealed";
      b.sealed_at = new Date().toISOString();
      syncListBaseline(clientId);
      return demoBaseline(clientId);
    },
    async getClientStrategyTopics(): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(100);
      return withDemoSteps(demoAdminStrategy);
    },
    async importClientStrategyTopics(_id: string, body: unknown): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(150);
      const topics = body && typeof body === "object" && Array.isArray((body as { topics?: unknown }).topics) ? (body as { topics: unknown[] }).topics : null;
      if (!topics || topics.length === 0) throw new ApiRequestError("no_topics", 422, { field: "topics" });
      demoAdminStrategy = { ...demoAdminStrategy, topic_set: { source: "manual", generator: null, count: topics.length, imported_at: new Date().toISOString(), brief_sha: demoAdminStrategy.brief_sha } };
      return withDemoSteps(demoAdminStrategy);
    },
    // Выгрузка для генерации (Issue #514): в демо один согласованный план и текстовый архив-заглушка.
    async getClientGenerationInput(): Promise<GenerationInputPreview> {
      needAdmin();
      await delay(100);
      return {
        slug: "ventprom",
        blocked: null,
        topics: [{ key: "kuhonnyj-ugolok", slug: "kuhonnyy-ugolok", primary_query: "кухонный уголок", decision: "новая", closest: "нет", demand: "нет данных" }],
        skipped: [{ key: "divany", query: "диваны с доставкой", reason: "обновление страницы сайта: правка страницы клиента (план оптимизации), в генерацию не идет" }],
        plan_sha: "e".repeat(64),
        ymyl_values: ["нет", "медицина", "право", "финансы", "безопасность"],
        brief: { ready: true, approved: true },
        pages: 3,
      };
    },
    async exportClientGenerationInput(): Promise<Blob> {
      needFresh();
      await delay(150);
      return new Blob(["демо: архив content/ventprom/ с plan.tsv, site-pages.tsv и brief-public.md"], { type: "application/zip" });
    },
    // Вход треда набора тем (Issue #516): в демо бриф одобрен, три страницы сайта.
    async getClientTopicsInput(): Promise<TopicsInputPreview> {
      needAdmin();
      await delay(100);
      return { slug: "ventprom", blocked: null, brief: { ready: true, approved: true, full_sha: demoAdminStrategy.brief_sha, deletion_pending: false }, pages: 3 };
    },
    async exportClientTopicsInput(): Promise<Blob> {
      needFresh();
      await delay(150);
      return new Blob(["демо: архив content/ventprom/ с brief-public.md и site-pages.tsv"], { type: "application/zip" });
    },
    // Решение человека по «нужна проверка» (Issue #624): в демо меняется только отметка решения.
    async reviewClientStrategyTopic(_id: string, key: string, decision: "new" | "refuse", reason: string): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(100);
      if (decision === "refuse" && !reason.trim()) throw new ApiRequestError("reason_required", 422);
      const at = new Date().toISOString();
      demoAdminStrategy = { ...demoAdminStrategy, review: { ...demoAdminStrategy.review, stale: ["reviews_changed"],
        topics: demoAdminStrategy.review.topics.map((t) => (t.key === key ? { ...t, review: { decision, reason: reason.trim() || null, at } } : t)) } };
      return withDemoSteps(demoAdminStrategy);
    },
    async unreviewClientStrategyTopic(_id: string, key: string): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(100);
      demoAdminStrategy = { ...demoAdminStrategy, review: { ...demoAdminStrategy.review, stale: ["reviews_changed"],
        topics: demoAdminStrategy.review.topics.map((t) => (t.key === key ? { ...t, review: null } : t)) } };
      return withDemoSteps(demoAdminStrategy);
    },
    async setClientStrategyYmyl(_id: string, key: string, ymyl: string | null): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(100);
      if (ymyl !== null && !["нет", "медицина", "право", "финансы", "безопасность"].includes(ymyl)) throw new ApiRequestError("bad_ymyl", 422);
      if (!demoAdminStrategy.plan_topics.some((t) => t.key === key)) throw new ApiRequestError("topic_not_found", 404);
      demoAdminStrategy = { ...demoAdminStrategy, plan_topics: demoAdminStrategy.plan_topics.map((t) => (t.key === key ? { ...t, ymyl: ymyl ?? "нет", ymyl_source: ymyl === null ? "default" : "explicit" } : t)) };
      return withDemoSteps(demoAdminStrategy);
    },
    async setClientStrategyMonth(_id: string, value: number | null, reason?: string): Promise<AdminStrategyTopics> {
      needAdmin();
      await delay(100);
      if (value !== null && !(reason ?? "").trim()) throw new ApiRequestError("reason_required", 422);
      const tariff = demoAdminStrategy.month_tariff;
      demoAdminStrategy = {
        ...demoAdminStrategy,
        month_articles: value ?? (tariff && tariff.started ? tariff.articles_per_month : null),
        month_articles_source: value !== null ? "override" : tariff && tariff.started ? "package" : "none",
        month_override: value === null ? null : { articles: value, reason: (reason ?? "").trim(), set_at: new Date().toISOString(), legacy: false, superseded: false },
      };
      return withDemoSteps(demoAdminStrategy);
    },
    async renameClientSlug(clientId: string, slug: string) {
      needFresh();
      await delay(120);
      const c = demoClients.find((x) => x.id === clientId);
      if (!c) throw new ApiRequestError("not_found", 404);
      if (c.slug_locked) throw new ApiRequestError(c.slug_locked, 409);
      if (demoClients.some((x) => x.slug === slug)) throw new ApiRequestError("slug_taken", 409);
      const previous = c.slug;
      c.slug = slug;
      return { slug, previous };
    },
    // Облачный бриф клиента (Issue #96): в демо только просмотр, одобрение и выгрузка без сервера.
    async getClientBriefPublic(): Promise<BriefPublic> {
      needSuper();
      await delay(120);
      return demoBriefPublic(DEMO_BRIEF, demoBriefMeta);
    },
    async approveClientBriefPublic(_id: string, sha: string): Promise<BriefPublic> {
      needSuper();
      await delay(120);
      demoBriefMeta = { ...demoBriefMeta, approved_sha: sha, approved_at: new Date().toISOString() };
      return demoBriefPublic(DEMO_BRIEF, demoBriefMeta);
    },
    async exportClientBriefPublic(_id: string, sha: string, recipient: BriefRecipient): Promise<BriefPublic> {
      needSuper();
      await delay(120);
      if (!BRIEF_RECIPIENTS.includes(recipient)) throw new ApiRequestError("bad_recipient", 422);
      if (recipient === "ech") throw new ApiRequestError("recipient_not_allowed", 409);
      if (demoBriefMeta.approved_sha !== sha) throw new ApiRequestError("not_approved", 409);
      const at = new Date().toISOString();
      demoBriefMeta = { ...demoBriefMeta, exported_sha: sha, exported_at: at };
      demoExports = [{ id: `e${demoExports.length + 1}`, sha: sha.slice(0, 12), schema_version: 2, fields: ["company", "services", "regions"], recipient, recipient_label: DEMO_RECIPIENTS[0].label, path: "content/demo/brief-public.md", approved_at: demoBriefMeta.approved_at, exported_at: at, copy_deleted_at: null }, ...demoExports];
      return demoBriefPublic(DEMO_BRIEF, demoBriefMeta);
    },
    async getClientBriefExports(): Promise<BriefExports> {
      await delay(80);
      return demoExportsView();
    },
    async getBriefExportsByRef(): Promise<BriefExports> {
      await delay(80);
      return demoExportsView();
    },
    async markBriefCopyDeleted(exportId: string): Promise<BriefExports> {
      needSuper();
      await delay(80);
      const e = demoExports.find((x) => x.id === exportId);
      if (!e) throw new ApiRequestError("not_found", 404);
      if (e.copy_deleted_at) throw new ApiRequestError("copy_already_deleted", 409);
      const at = new Date().toISOString();
      demoExports = demoExports.map((x) => (x.recipient === e.recipient && x.path === e.path && x.exported_at <= e.exported_at && !x.copy_deleted_at ? { ...x, copy_deleted_at: at } : x));
      return demoExportsView();
    },
    async listClients(query = {}): Promise<AdminClientList> {
      await delay(150);
      needAdmin();
      const own = ((await this.me()) as Me).projects ?? [];
      const summaries = await this.sitesOverview().catch(() => null);
      const summary = (c: AdminClient) => clientSummary(summaries, c);
      const all: AdminClient[] = [...demoClients, ...own.filter((p) => !demoClients.some((c) => c.id === p.id)).map((p): AdminClient => ({
        ...demoClients[2], id: p.id, name: p.name, slug: `c-demo-${p.id}`, site_url: p.site_url, duplicates: [], plan: null, test: p.test === true, created_at: "2026-12-05T09:00:00Z", problem: false,
        owner: { ...demoClients[1].owner!, name: p.lead ?? "Иван Петров", is_staff: true }, ...(demoSiteRow(p.id) ? { stage: demoClient(p.id)!.stage } : {}),
      }))].map((c) => ({ ...c, ...demoMarks[c.id], summary: summary(c), stalls: DEMO_STALLS[c.id] ?? [], asks: demoAsksRow(c.id) }));
      const q = (query.q ?? "").trim().toLowerCase();
      const matched = all.filter((c) => !q || [c.name, c.site_url ?? "", c.owner?.email ?? "", c.owner?.name ?? "", demoContacts[c.id]?.name ?? "", demoContacts[c.id]?.email ?? "", demoContacts[c.id]?.phone ?? ""].some((t) => t.toLowerCase().includes(q)));
      const found = matched.filter((c) => !c.archived), archive = matched.filter((c) => c.archived);
      const mine = found.filter((c) => own.some((p) => p.id === c.id && p.role !== "team_viewer")), stalls = found.filter((c) => (c.stalls?.length ?? 0) > 0);
      const wait = stalls.filter((c) => c.stalls?.some((x) => x.who === "client")), tests = found.filter((c) => c.test);
      const hit = { all: found, mine, stalls, wait, tests, archive }[query.view ?? "all"];
      const counts = { registered: 0, site_added: 0, connecting: 0, analytics_connected: 0, problem: hit.filter((c) => c.problem).length, no_email: hit.filter((c) => !c.owner?.email).length, dup: hit.filter((c) => (c.duplicates?.length ?? 0) > 0).length,
        views: { all: found.length, mine: mine.length, stalls: stalls.length, wait: wait.length, tests: tests.length, archive: archive.length } };
      for (const c of hit) counts[c.stage] += 1;
      const rows = hit.filter((c) => (!query.stage || c.stage === query.stage) && (!query.problem || c.problem) && (!query.noEmail || !c.owner?.email) && (!query.dup || (c.duplicates?.length ?? 0) > 0)
        // демо не считает причины движка: показывает клиентов, которым нужно внимание
        && (!query.reason || Boolean(c.problem)));
      const key = (c: (typeof all)[number]): string | null => (query.sort === "name" ? c.name.toLowerCase() : query.sort === "email" ? (c.owner?.email ?? null) : query.sort === "activity" ? c.last_activity_at
        : query.sort === "waiting" ? (c.stalls?.length ? String(100_000 - c.stalls[0].hours) : null) : query.sort === "domain" ? c.site_url : query.sort === "visits" ? (c.summary?.visits ? String(c.summary.visits.count).padStart(9, "0") : null)
        : query.sort === "plan" ? (c.plan?.title ?? null) : query.sort === "lead" ? ((c.owner?.is_staff && c.owner.name) || null) : c.created_at);
      const sign = query.dir === "asc" ? 1 : -1;
      const have = rows.filter((c) => key(c) !== null).sort((a, b) => sign * String(key(a)).localeCompare(String(key(b))));
      const sorted = [...have, ...rows.filter((c) => key(c) === null)].sort((a, b) => Number(a.test === true) - Number(b.test === true));
      return { total: all.filter((c) => (query.view === "archive") === (c.archived === true)).length, new: 1, with_site: all.filter((c) => c.site_url).length, yandex_connected: 1, matched: sorted.length, counts, can_rename_slug: state.scenario === "admin", items: sorted.slice(query.offset ?? 0, (query.offset ?? 0) + 100) };
    },
    async getAdminCompanyProfile(clientId: string): Promise<AdminCompanyProfile> {
      await delay(120);
      needAdmin();
      if (!demoClient(clientId)) throw new ApiRequestError("not_found", 404);
      // Демо: «О компании» включено у первого клиента (ВентПром) в выбранном виде ?mock_company=, у остальных выключено.
      const s = clientId === demoClients[0]?.id ? demoGet() : "off";
      // Вне выключателя сервер отвечает 200 с enabled: false (решение 967, п. 12).
      if (s === "off") return { profile: { ...demoCompanyProfile("ready"), enabled: false, fields: [], questions: [] }, runs: [], dropped: {}, confirms: [], changes: [], facts: [] };
      return {
        profile: s,
        runs: [{ status: s.analysis.status, reason: s.analysis.status === "partial" ? "script_site" : s.analysis.status === "unavailable" ? "server_error" : null, reason_text: s.analysis.reason_text, trigger: "site_saved", pages_read: s.analysis.pages_read, facts: s.analysis.facts, extractor_version: "1", started_at: NOW, finished_at: s.analysis.finished_at }],
        dropped: { injection: 0, pii: 2, hidden: 1 },
        confirms: s.confirmed_at ? [{ confirmed_at: s.confirmed_at, fields: ["company", "services", "regions"], brief_sha_before: "a1b2c3d", brief_sha_after: "d4e5f6a" }] : [],
        changes: demoPendingChanges(),
        facts: demoAdminFacts(s),
      };
    },
    async getProjectHandoff(id) {
      needSuper();
      const done = handedOver.has(id);
      const people = [{ id: "u-olga", name: "Ольга", login: "olga" }, { id: "u-anna", name: "Анна", login: "anna" }];
      const [owner, other] = done ? [people[1], people[0]] : people;
      return { reason: null, owner, personal: [], staff: [{ ...other, problem: null }] };
    },
    async handoffProject(id, body) {
      needSuper();
      handedOver.add(id);
      return { id, owner_id: body.to_user_id };
    },
    async getDomainMove(id) {
      needAdmin();
      return moveExample && id === "c2" ? { available: true, pending: moveTarget } : { available: false, pending: null };
    },
    async prepareDomainMove(id, body) {
      needSuper();
      if (!moveExample || id !== "c2" || moveTarget) throw new ApiRequestError("demo_only", 409);
      moveTarget = { id: "c-new", url: body.url };
      return moveTarget;
    },
    async activateDomainMove(id, body) {
      needSuper();
      if (!moveExample || id !== "c2" || moveTarget?.id !== body.project_id) throw new ApiRequestError("demo_only", 409);
      throw new ApiRequestError("payment_required", 409);
    },
    async cancelDomainMove(id, body) {
      needSuper();
      if (!moveExample || id !== "c2" || !moveTarget || moveTarget.id !== body.project_id) throw new ApiRequestError("demo_only", 409);
      const old = moveTarget;
      moveTarget = null;
      return old;
    },
    async getAiPlaces(clientId: string) {
      await delay(120);
      needAdmin();
      return demoAiPlaces(clientId);
    },
    async getClientAsks(clientId: string): Promise<ClientAsks> {
      await delay(120);
      needAdmin();
      const c = demoClient(clientId);
      if (!c) throw new ApiRequestError("not_found", 404);
      return {
        head: `Нужна ваша помощь с сайтом ${new URL(c.site_url ?? "https://example").hostname}`, intro: "Почти все по продвижению мы делаем сами. Здесь без вас не обойтись:",
        outro: "Непонятно или некому сделать? Напишите нам, поможем. Больше от вас ничего не нужно.",
        version: "demo", items: demoAsks(clientId), nothing: "ok", can_send: true, bot: true,
        groups: DEMO_ASKS[clientId] ? [{ id: `${clientId}-chat`, title: "Клиент и Echo AI", state: "active" }] : [],
      };
    },
    async getIndexGate(clientId) {
      await delay(120);
      needAdmin();
      return demoGate(clientId);
    },
    async setIndexGate(clientId, input) {
      await delay(120);
      needAdmin();
      demoGates[clientId] = input;
      return demoGate(clientId);
    },
    async getGoogleCheck(clientId: string): Promise<GoogleCheck> {
      await delay(120);
      needAdmin();
      return demoGoogleCheck(clientId);
    },
    async markGoogleCheck(clientId: string, result: "clean" | "found", note = ""): Promise<GoogleCheck & { paused_now: boolean }> {
      await delay(120);
      needAdmin();
      if (result === "found" && !note.trim()) throw new ApiRequestError("reason_required", 400);
      demoGoogle[clientId] = { at: new Date().toISOString(), result, note: note.trim() };
      return { ...demoGoogleCheck(clientId), paused_now: result === "found" };
    },
    async clientAsksPdf(): Promise<Blob> {
      await delay(120);
      needAdmin();
      return new Blob(["%PDF-1.4 demo"], { type: "application/pdf" });
    },
    async sendClientAsks(clientId: string, _chatId: string, codes: string[]): Promise<{ result: "sent" | "unknown" }> {
      await delay(200);
      needAdmin();
      if (codes.some((code) => demoAsksSent[`${clientId}:${code}`])) throw new ApiRequestError("already_sent", 409);
      for (const code of codes) demoAsksSent[`${clientId}:${code}`] = new Date().toISOString();
      return { result: "sent" };
    },
    async getClientOverview(clientId: string): Promise<AdminClientCard> {
      await delay(120);
      needAdmin();
      seedPackage(clientId);
      const c = demoClient(clientId);
      if (!c) throw new ApiRequestError("not_found", 404);
      const part = (key: string, title: string, status: string, observed: string | null, have: number, total: number) => ({ key, title, status, reason: null, observed_at: observed, have, total });
      return {
        id: c.id,
        name: c.name,
        slug: c.slug,
        created_at: c.created_at,
        site: c.site_url ? { url: c.site_url, engine: "wordpress", blog_place: null } : null,
        owner: c.owner && { ...c.owner, yandex_login: c.owner.email ? null : "demo-login", disabled: false, last_login_at: c.last_login_at, last_activity_at: c.last_activity_at },
        plan: c.plan && { title: c.plan.title, articles_per_month: 8, term_months: 3, started_on: "2026-12-10" },
        stage: c.stage,
        ready: c.ready,
        sources: [
          { key: "metrika", state: c.sources.metrika, ...c.source_details.metrika, parts: c.sources.metrika === "ok" ? [part("goals", "Цели и визиты", "ok", "2026-12-17T06:00:00Z", 3, 4)] : [] },
          { key: "webmaster", state: c.sources.webmaster, ...c.source_details.webmaster, parts: c.sources.webmaster === "ok" ? [part("webmaster", "Права на сайт в Вебмастере", "ok", "2026-12-16T06:00:00Z", 0, 1), part("search", "Показы и клики в Яндексе", "ok", "2026-12-17T06:00:00Z", 3, 3)] : [] },
          { key: "gsc", state: c.sources.gsc, ...c.source_details.gsc, parts: [] },
          { key: "ga4", state: c.sources.ga4, ...c.source_details.ga4, parts: [] },
        ],
        publish: c.publish ? { state: c.publish, kind: "wordpress", reason: "no_access", fix: "no_access", handoff: null, blog_place: null } : null,
        problems: c.publish === "error" ? [{ where: "publish", reason: "no_access" }] : [],
        next_action: c.stage === "site_added" ? { code: "connect_yandex", who: "client" } : c.sources.metrika === "no_visits" ? { code: "visits_delayed", who: "none", reason: "metrika_no_visits" } : { code: "none", who: "none" },
        next_publish: !c.site_url ? { code: "add_site", who: "client" } : c.publish === "connected" || c.publish === "manual" ? { code: "none", who: "none" } : { code: "publish_action_required", who: "client", reason: "no_access" },
        row: { ...c, ...demoMarks[c.id], asks: demoAsksRow(c.id), summary: clientSummary(await this.sitesOverview().catch(() => null), c) },
        can_rename_slug: state.scenario === "admin",
        login: demoLogin(c.id, c.owner?.is_staff === true),
        owner_state: c.owner_state,
        referred_by: demoReferrers[c.id] ?? null,
        contacts: demoContacts[c.id] ?? null,
        duplicates: !c.duplicates?.length ? [] : [c, ...demoClients.filter((x) => c.duplicates?.includes(x.id))].map((x) => ({
          id: x.id, name: x.name, slug: x.slug, created_at: x.created_at,
          owner: x.owner && { login_methods: x.owner.login_methods, is_staff: x.owner.is_staff, email_state: x.owner.email_state ?? (x.owner.email ? "verified" : "no_email"), members: x.owner.members, last_activity_at: x.last_activity_at },
          stage: x.stage, sources: x.sources, publish: x.publish, plan: x.plan,
          history_days: x.id === "c1" ? 90 : 88, articles: 0, published: 0, brief: x.id === "c1", site_off: false,
        })),
        progress: demoProgress(c.site_url !== null, c.stage === "analytics_connected"),
        facts: c.id !== "c2" ? null : { enough: 14, need: 30, wait: null, asked_at: null, questions: ["Монтаж вентиляции: расскажите один случай из работы. С чем к вам пришли и что вы сделали?", "Чистка воздуховодов: какую гарантию вы даете и что она покрывает?", "Проектирование: о чем чаще всего спрашивают до покупки и что вы отвечаете?"] },
      };
    },
    async openClientLogin(clientId, email) {
      await delay();
      needAdmin();
      if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/i.test(email)) throw new ApiRequestError("invalid_email", 400);
      const at = Date.now();
      return (demoLogins[clientId] = { status: "invited", invite_id: `seat-${clientId}`, login: email.toLowerCase(), expires_at: new Date(at + 14 * 86_400_000).toISOString(),
        mail_status: "accepted", can_resend: true, resend_after: new Date(at + 10 * 60_000).toISOString() });
    },
    async closeClientLogin(clientId) {
      await delay();
      needAdmin();
      return (demoLogins[clientId] = { status: "none", can_invite: true });
    },
    async getClientForm(sale) {
      await delay(120);
      needAdmin();
      const form: ClientForm = { me: demoStaff[0].id, signup_closed: params.get("mock_signup") === "closed", staff: demoStaff };
      if (state.scenario === "admin") Object.assign(form, { plans: demoPlans.filter((p) => p.active), receipts: demoReceipts.filter((x) => !x.bound).map(({ bound: _, suggestion: __, ...x }) => x) });
      const lead = sale === undefined ? null : demoLeads.find((x) => x.id === sale);
      if (sale !== undefined) form.sale = lead ? { id: lead.id, host: lead.domain, lead_at: lead.lead_at ?? "", revision: saleEvents[lead.id]?.[0]?.revision ?? null, owner_id: saleEvents[lead.id]?.[0]?.owner_id ?? null } : { error: "not_found" };
      return structuredClone(form);
    },
    async findClientBySite(site) {
      await delay(80);
      needAdmin();
      return { client_id: [...demoClients, ...state.extraProjects].find((x) => x.site_url && siteHost(x.site_url) === siteHost(site))?.id ?? null };
    },
    async addClient(input) {
      await delay(250);
      needAdmin();
      const host = siteHost(input.site);
      if (!host || !host.includes(".")) throw new ApiRequestError("bad_url", 422);
      const same = [...demoClients, ...state.extraProjects].find((x) => x.site_url && siteHost(x.site_url) === host);
      if (same) throw new ApiRequestError("client_exists", 409, { client_id: same.id });
      if (input.contact_email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(input.contact_email)) throw new ApiRequestError("bad_email", 422);
      const paid = input.receipt && demoReceipts.find((x) => x.id === input.receipt!.id && !x.bound);
      if (input.receipt && !paid) throw new ApiRequestError("receipt_not_open", 409);
      const name = input.company ?? host, site_url = `https://${host}`, plan = demoPlans.find((p) => p.id === input.plan?.plan_id);
      const lead = demoStaff.find((x) => x.id === input.lead_id), mine = lead?.id === demoStaff[0].id;
      const id = mine ? `p${state.extraProjects.length + 2}` : `new${demoClients.length + 1}`;
      if (mine) {
        state.extraProjects.push({ id, name, site_url });
        save();
      } else demoClients.unshift({ ...demoClients.find((x) => x.id === "c1")!, id, name, slug: id, slug_locked: null, site_url, created_at: new Date().toISOString(), publishing_paused: null, baseline: { state: "none", waiting: 0 },
        owner: { name: lead?.name ?? null, email: null, email_state: "no_email", yandex_email: null, login_methods: ["yandex"], is_staff: true, members: 1 }, plan: null, stage: "site_added" });
      if (plan) await this.assignClientPackage(id, { plan_id: plan.id, started_on: DEMO_TODAY, carry_over: false, kind: input.plan!.kind, price_minor: input.plan!.price_minor, ...(input.plan!.kind === "trial" ? { ends_on: DEMO_TODAY } : {}) });
      if (paid) paid.bound = { client_name: name, period_from: DEMO_TODAY, period_to: DEMO_TODAY };
      if (input.contact_name || input.contact_email || input.contact_phone) demoContacts[id] = { name: input.contact_name ?? null, email: input.contact_email ?? null, phone: input.contact_phone ?? null, updated_at: new Date().toISOString() };
      const by = demoStaff.find((x) => x.id === input.referred_by);
      if (by) demoReferrers[id] = by;
      const won = demoLeads.find((x) => x.id === input.sale?.id);
      if (won) won.status = "done";
      if (input.invite) await this.openClientLogin(id, input.contact_email ?? "");
      return { id, name, login: input.invite ? "invited" : null, mail_status: input.invite ? "accepted" : null };
    },
    async setClientContacts(clientId, patch) {
      await delay(100);
      needAdmin();
      if (!demoClients.some((x) => x.id === clientId)) throw new ApiRequestError("not_found", 404);
      if (patch.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(patch.email)) throw new ApiRequestError("bad_email", 422);
      if (patch.phone && (patch.phone.replace(/\D/g, "").length < 5 || !/^\+?[0-9][0-9 ()-]+$/.test(patch.phone))) throw new ApiRequestError("bad_phone", 422);
      if (patch.referred_by !== undefined) {
        const by = demoStaff.find((x) => x.id === patch.referred_by);
        if (by) demoReferrers[clientId] = by; else delete demoReferrers[clientId];
      }
      const was = demoContacts[clientId] ?? { name: null, email: null, phone: null, updated_at: null };
      const next = { ...was };
      for (const k of ["name", "email", "phone"] as const) if (k in patch) next[k] = patch[k]?.trim() || null;
      const changed = next.name !== was.name || next.email !== was.email || next.phone !== was.phone;
      if (changed) next.updated_at = new Date().toISOString();
      if (next.name || next.email || next.phone) demoContacts[clientId] = next;
      else delete demoContacts[clientId];
      return { contacts: demoContacts[clientId] ?? null, changed };
    },
    // Оплаты клиентов (Issue #93): демо только у суперадмина (у staff раздел «ДДС и финансы» закрыт), данные выдуманные.
    async listPaymentClients(): Promise<FinClientList> {
      needSuper();
      await delay(150);
      const items = demoFin.clients.map((c) => ({ ...c, ...demoTariff(c.id), payment: demoState(c.id), commerce: demoCommerce(c.id) }));
      const count = (k: string) => items.filter((c) => c.payment.state === k).length;
      const priced = items.filter((c) => c.commerce.price_minor !== null && c.commerce.finance_status !== "free");
      const marked = demoFin.payments.filter((p) => p.client_id !== "c1" && !p.voided_at &&
        p.paid_on >= DEMO_TODAY.slice(0, 7) + "-01" && p.paid_on <= DEMO_TODAY);
      const monthly = priced.reduce((n, c) => n + (c.commerce.price_minor ?? 0), 0);
      return {
        total: items.length,
        active: items.filter((c) => c.status === "active").length,
        status_unset: items.filter((c) => c.status === null).length,
        paid_now: count("paid") + count("expiring"),
        expiring: count("expiring"),
        expired: count("expired"),
        upcoming: count("upcoming"),
        no_data: count("no_data"),
        today: DEMO_TODAY,
        // демо: выдуманные цены, не тариф владельца
        commerce: {
          paying: priced.length,
          mrr_minor: monthly,
          business: {
            paid_organizations: 0,
            covered_without_organization: priced.filter((c) => ["paid", "expiring"].includes(c.commerce.finance_status ?? "")).length,
            covered_today: priced.filter((c) => ["paid", "expiring"].includes(c.commerce.finance_status ?? "")).length,
            expected_missing: 0, annual_minor: monthly * 12,
            estimated_month_minor: null, estimated_debt_minor: null, estimate_missing: 0,
            marked_minor: marked.length ? marked.reduce((n, p) => n + p.amount_minor, 0) : null,
            marked_count: marked.length, statement_minor: null, statement_complete: false,
            unassigned_minor: null, difference_minor: null,
            ...(state.scenario === "admin" && params.get("mock_business_chart") === "1" ? {
              statement_complete: true, statement_minor: 4500000, unassigned_minor: 0,
              statement_daily: [
                { date: "2026-12-01", amount_minor: 1500000 },
                { date: "2026-12-04", amount_minor: 2000000 },
                { date: "2026-12-09", amount_minor: 1000000 },
              ],
              difference_minor: marked.length ? marked.reduce((n, p) => n + p.amount_minor, 0) - 4500000 : null,
              estimated_month_minor: Math.floor(monthly * 11 / 31), estimated_debt_minor: 0,
            } : {}),
          },
          avg_minor: priced.length ? Math.floor(priced.reduce((n, c) => n + (c.commerce.price_minor ?? 0), 0) / priced.length) : null,
          expected_30d_minor: priced.filter((c) => c.commerce.finance_status !== "paid").reduce((n, c) => n + (c.commerce.price_minor ?? 0), 0),
          price_missing: 0,
          internal: items.filter((c) => c.commerce.finance_status === "free").length,
        },
        items,
      };
    },
    async getPaymentClient(clientId: string): Promise<FinClientCard> {
      needSuper();
      await delay(120);
      const other = demoClient(clientId);
      const c = demoFin.clients.find((x) => x.id === clientId) ?? (other && { id: other.id, name: other.name, site_url: other.site_url, status: null, status_changed_at: null, created_at: other.created_at, last_login_at: null });
      if (!c) throw new ApiRequestError("not_found", 404);
      return { ...c, ...demoTariff(c.id), commerce: demoCommerce(c.id), payment: demoState(c.id), payments: demoFin.payments.filter((p) => p.client_id === c.id).map((p) => ({ ...p })), candidates: [], today: DEMO_TODAY };
    },
    async setClientStatus(clientId: string, status: ClientStatus): Promise<void> {
      needFresh();
      await delay(100);
      const c = demoFin.clients.find((x) => x.id === clientId);
      if (!c) throw new ApiRequestError("not_found", 404);
      if (c.status === status) throw new ApiRequestError("status_unchanged", 409);
      c.status = status;
      c.status_changed_at = new Date().toISOString();
    },
    async addClientPayment(clientId: string, input: PaymentInput): Promise<ClientPayment> {
      needFresh();
      await delay(120);
      const overlap = demoFin.payments.some((p) => p.client_id === clientId && !p.voided_at && p.period_from <= input.period_to && p.period_to >= input.period_from);
      if (overlap && !input.allow_overlap) throw new ApiRequestError("period_overlap", 409);
      const p: ClientPayment = {
        id: `pay-${demoFin.payments.length + 1}`,
        client_id: clientId,
        amount_minor: input.amount_minor,
        currency: input.currency,
        paid_on: input.paid_on,
        period_from: input.period_from,
        period_to: input.period_to,
        product_label: input.product_label,
        note: input.note,
        created_at: new Date().toISOString(),
        voided_at: null,
        void_reason: null,
        monthly: [{ from: input.period_from, to: input.period_to, amount_minor: input.amount_minor }],
        link: "none",
        transaction: null,
      };
      demoFin.payments.push(p);
      return { ...p };
    },
    async voidClientPayment(paymentId: string, reason: string): Promise<ClientPayment> {
      needFresh();
      await delay(100);
      const p = demoFin.payments.find((x) => x.id === paymentId);
      if (!p) throw new ApiRequestError("not_found", 404);
      if (p.voided_at) throw new ApiRequestError("already_voided", 409);
      p.voided_at = new Date().toISOString();
      p.void_reason = reason;
      return { ...p };
    },
    async linkClientPayment(): Promise<ClientPayment> {
      needFresh();
      throw new ApiRequestError("transaction_not_found", 404); // в демо выписок нет
    },
    async getReconciliation(): Promise<Reconciliation> {
      needSuper();
      await delay(100);
      const waiting = demoFin.payments.filter((p) => !p.voided_at).map((p) => ({ ...p, client_name: demoFin.clients.find((c) => c.id === p.client_id)?.name ?? "" }));
      return { waiting: { total: waiting.length, items: waiting }, no_period: { total: 0, items: [] }, mismatch: { total: 0, items: [] } };
    },
    async getSignup(): Promise<SignupSettings> {
      needSuper();
      await delay(150);
      return { ...state.signup, allowlist: state.signup.allowlist.map((x) => ({ ...x })), fresh_until: teamFreshUntil() };
    },
    async setSignupMode(mode: SignupMode): Promise<SignupSettings> {
      needFresh();
      await delay();
      if (mode !== "closed" && mode !== "allowlist" && mode !== "open") throw new ApiRequestError("invalid_mode", 400);
      state.signup = { ...state.signup, mode, mode_source: "interface" };
      save();
      return { ...state.signup, allowlist: state.signup.allowlist.map((x) => ({ ...x })), fresh_until: teamFreshUntil() };
    },
    async addSignupLogin(raw: string): Promise<SignupAllowItem> {
      needFresh();
      await delay();
      const key = canon(raw);
      const login = raw.trim();
      if (state.signup.allowlist.some((x) => canon(x.login) === key)) throw new ApiRequestError("already_listed", 409);
      const item: SignupAllowItem = { id: `s${Date.now()}`, login: login, created_at: new Date().toISOString(), used_at: null };
      state.signup.allowlist.push(item);
      save();
      return { ...item };
    },
    async removeSignupLogin(id: string) {
      needFresh();
      await delay();
      if (!state.signup.allowlist.some((x) => x.id === id)) throw new ApiRequestError("not_found", 404);
      state.signup.allowlist = state.signup.allowlist.filter((x) => x.id !== id);
      save();
    },
    ...demoAiProbeApi(needFresh, () => delay(200)),
    async getThreadsApp() {
      needAdmin();
      await delay(150);
      return { ...demoThreadsApp };
    },
    async setThreadsApp(appId: string, secret: string) {
      needFresh();
      await delay(300);
      if (!/^\d{5,32}$/.test(appId) || !/^[A-Za-z0-9]{16,128}$/.test(secret)) throw new ApiRequestError("app_format", 400);
      demoThreadsApp = { ...demoThreadsApp, configured: true, app_id: appId, updated_at: new Date().toISOString() };
      return { ...demoThreadsApp };
    },
    async removeThreadsApp() {
      needFresh();
      await delay(150);
      demoThreadsApp = { ...demoThreadsApp, configured: false, app_id: null, updated_at: null };
      return { ...demoThreadsApp };
    },
    async getEngineState() {
      needSuper();
      await delay(150);
      return {
        generated_at: new Date().toISOString(),
        clients: { total: 13, deleted: 1, failed: 0 },
        connections: {
          yandex: { active: 6, needs_action: 1, revoked: 2, none: 4 },
          google: { active: 5, needs_action: 0, revoked: 0, none: 8 },
        },
        site: { connected: 5, action_required: 3, developer_pending: 1, error: 1, no_site: 3 },
        channels: { tg: 2, vk: 1, threads: 0 },
        channels_broken: 0,
        sources: {
          goals: { ok: 4, no_data: 4, not_connected: 5 },
          indexing: { ok: 5, error: 1, no_data: 2, not_connected: 5 },
          google_search: { ok: 4, no_data: 1, not_connected: 8 },
          google_traffic: { ok: 2, not_connected: 11 },
          speed: { ok: 8, no_data: 2, not_connected: 3 },
        },
        publications: { statuses: { published: 19, pending: 48 }, publisher: demoGuard.held ? "hold" as const : "on" as const, restore_check: demoGuard.restore_check, alerts_overdue: 0 },
        attention: { unknown: 0, unknown_needs_human: 0, failed: 1, awaiting_needs_human: 0, revision_requested: 2, rejected: 0 },
        jobs: {
          total: 20, known: 20, last_run_at: new Date().toISOString(), silent: [],
          failing: [{ title: "Операции банка в «Финансах»", errors: 4, overdue: true, last_ok_at: new Date(Date.now() - 8 * 3600_000).toISOString() }],
        },
      };
    },
    async getPublisherGuard() {
      needSuper();
      await delay(150);
      return { ...demoGuard };
    },
    async holdPublisherGuard({ window_from }) {
      needFresh();
      await delay(150);
      if (Date.parse(window_from) > Date.now()) throw new ApiRequestError("bad_request", 400, { detail: "bad_window" });
      const from = demoGuard.held && demoGuard.window_from && demoGuard.window_from < window_from ? demoGuard.window_from : window_from;
      demoGuard = { ...demoGuard, held: true, hold_since: new Date().toISOString(), hold_reason: "manual", window_from: from, missing_imports: ["release", "ext"], restore_check: 3 };
      return { ...demoGuard };
    },
    async releasePublisherGuard({ note, confirmed, without_ext }) {
      needFresh();
      await delay(150);
      if (!demoGuard.held) throw new ApiRequestError("not_held", 409);
      if (!confirmed) throw new ApiRequestError("bad_request", 400, { detail: "not_confirmed" });
      if (note.replace(/\s/g, "").length < 10) throw new ApiRequestError("bad_request", 400, { detail: "note_short" });
      if (demoGuard.missing_imports.some((x) => !(x === "ext" && without_ext && demoGuard.imports.ext === null)))
        throw new ApiRequestError("bad_request", 400, { detail: "import_needed" });
      demoGuard = { ...demoGuard, held: false, hold_since: null, hold_reason: "", missing_imports: [] };
      return { ...demoGuard };
    },
    async getDraftRewrite() {
      needAdmin();
      await delay(150);
      return { ...demoRewrite };
    },
    async setDraftRewrite(enabled) {
      needAdmin();
      await delay(300);
      demoRewrite.enabled = enabled;
      return { ...demoRewrite };
    },
    async setDraftPictures(enabled) {
      needAdmin();
      await delay(300);
      demoRewrite.pictures = { enabled, kop: enabled ? 672 : null };
      return { ...demoRewrite };
    },
    async getVkKey() {
      needAdmin();
      await delay(150);
      return { ...demoVkKey };
    },
    async setVkKey(key: string) {
      needFresh();
      await delay(300);
      if (!/^[A-Za-z0-9._-]{40,512}$/.test(key)) throw new ApiRequestError("bad_key", 400);
      demoVkKey = { configured: true, key_hint: `…${key.slice(-4)}`, updated_at: new Date().toISOString() };
      return { ...demoVkKey };
    },
    async removeVkKey() {
      needFresh();
      await delay(150);
      demoVkKey = { configured: false, key_hint: "", updated_at: null };
      return { ...demoVkKey };
    },
    async getNotifyBot(): Promise<NotifyBot> {
      needAdmin();
      await delay(200);
      const b = state.notifyBot;
      if (!b) return { configured: false, bot: null, key_hint: "", status: "unchecked", check_error: null, updated_at: null, webhook: null };
      return {
        configured: true,
        bot: b.bot,
        key_hint: b.key_hint,
        status: b.status,
        check_error: b.status === "failed" ? "webhook_failed" : null,
        updated_at: b.updated_at,
        webhook:
          b.status === "failed"
            ? { state: "ok", url_ours: false, pending_update_count: 0, last_error_at: null, last_error_message: null }
            : { state: "ok", url_ours: true, pending_update_count: 0, last_error_at: null, last_error_message: null },
      };
    },
    async setNotifyBotToken(token: string): Promise<NotifyBot> {
      needFresh();
      await delay(400);
      if (!TG_TOKEN_RE.test(token.trim())) throw new ApiRequestError("bad_token", 400);
      // Демо: по тексту токена виден каждый исход. Сам токен нигде не сохраняется, только маска.
      if (/rejected/.test(token)) throw new ApiRequestError("token_rejected", 400);
      if (/unavailable/.test(token)) throw new ApiRequestError("telegram_unavailable", 502);
      state.notifyBot = { bot: "@echo_demo_bot", key_hint: `…${token.trim().slice(-4)}`, status: /nowebhook/.test(token) ? "failed" : "ok", updated_at: new Date().toISOString() };
      save();
      return this.getNotifyBot();
    },
    async removeNotifyBot() {
      needFresh();
      await delay(250);
      state.notifyBot = null;
      save();
    },
    async getTeamAlertChat(): Promise<TeamAlertChat> {
      needAdmin();
      await delay(150);
      const t = (state.teamAlert ??= { linked_at: null, polls: null });
      if (t.polls !== null && t.linked_at === null) {
        t.polls += 1;
        if (t.polls >= 3) {
          t.linked_at = new Date().toISOString();
          t.polls = null;
          save();
        }
      }
      const linked = t.linked_at !== null;
      return {
        linked,
        chat_type: linked ? "supergroup" : null,
        topic: linked ? (t.topic ?? null) : null,
        chat_title: linked ? "Echo AI, команда" : null,
        topic_name: linked && t.topic ? "Отчеты ботов" : null,
        topic_url: linked && t.topic ? `https://t.me/c/1234567890/${t.topic}` : null,
        linked_at: t.linked_at,
        code_pending: t.polls !== null && !linked,
        code_expires_at: t.polls !== null && !linked ? new Date(Date.now() + 25 * 60_000).toISOString() : null,
        env_fallback: false,
      };
    },
    async issueTeamAlertCode(): Promise<TeamAlertCode> {
      needFresh();
      await delay(250);
      if (!state.notifyBot) throw new ApiRequestError("not_configured", 409);
      const t = (state.teamAlert ??= { linked_at: null, polls: null });
      t.polls = 0;
      save();
      return {
        link: "https://t.me/echo_demo_bot?start=team-demo",
        group_link: "https://t.me/echo_demo_bot?startgroup=team-demo",
        expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      };
    },
    async testTeamAlertChat() {
      needFresh();
      await delay(300);
      if (!state.teamAlert?.linked_at) throw new ApiRequestError("not_linked", 409);
      return { sent: true, topic_lost: false };
    },
    async setTeamAlertTopic(link: string) {
      needFresh();
      await delay(200);
      if (!state.teamAlert?.linked_at) throw new ApiRequestError("not_linked", 409);
      state.teamAlert.topic = mockTopic(link);
      save();
      return this.getTeamAlertChat();
    },
    async unlinkTeamAlertChat() {
      needFresh();
      await delay(200);
      state.teamAlert = { linked_at: null, polls: null };
      save();
    },
    async getBankIncome() {
      needAdmin();
      await delay(150);
      const b = (state.bankIncome ??= bankOff());
      if (b.code_pending) Object.assign(b, { code_pending: false, linked: true, group: true, topic: null, show_payer: false, ok_at: new Date().toISOString() });
      save();
      return { ...b };
    },
    async setBankToken(token: string) {
      needFresh();
      await delay(300);
      if (token.includes("bad")) throw new ApiRequestError("bank_rejected", 400);
      state.bankIncome = {
        ...(state.bankIncome ?? bankOff()),
        configured: true,
        key_hint: `…${token.slice(-4)}`,
        error: null,
        accounts: [
          { key: "a1", name: "Расчетный счет", last4: "1111", error: null, picked: true, shown: true, notify: true },
          { key: "a2", name: "Копилка проекта", last4: "2222", error: null, picked: true, shown: true, notify: true },
        ],
      };
      save();
      return { ...state.bankIncome, checked: { incomes: 3, unclear: 0, shape: "" } };
    },
    async setBankShowPayer(on: boolean) {
      needFresh();
      await delay(150);
      if (!state.bankIncome?.configured) throw new ApiRequestError("bank_not_configured", 409);
      state.bankIncome = { ...state.bankIncome, show_payer: on };
      save();
      return { ...state.bankIncome };
    },
    async setBankAccounts({ keys, show, notify }: BankPick) {
      needFresh();
      await delay(150);
      const b = state.bankIncome;
      if (!b?.configured) throw new ApiRequestError("bank_not_configured", 409);
      if (!keys.length || !show.length) throw new ApiRequestError("bad_accounts", 409);
      state.bankIncome = { ...b, accounts: b.accounts.map((a) => ({ ...a, picked: keys.includes(a.key), shown: show.includes(a.key), notify: notify.includes(a.key) })) };
      save();
      return { ...state.bankIncome };
    },
    async issueBankCode() {
      needFresh();
      await delay(200);
      if (!state.notifyBot) throw new ApiRequestError("not_configured", 409);
      if (!state.bankIncome?.configured) throw new ApiRequestError("bank_not_configured", 409);
      state.bankIncome = { ...state.bankIncome, code_pending: true };
      save();
      return { link: "https://t.me/echo_demo_bot?start=bank-demo", group_link: "https://t.me/echo_demo_bot?startgroup=bank-demo", expires_at: new Date(Date.now() + 30 * 60_000).toISOString() };
    },
    async setBankTopic(link: string) {
      needFresh();
      await delay(200);
      if (!state.bankIncome?.linked) throw new ApiRequestError("not_linked", 409);
      state.bankIncome = { ...state.bankIncome, topic: mockTopic(link) };
      save();
      return { ...state.bankIncome };
    },
    async testBankChat() {
      needFresh();
      await delay(200);
      if (!state.bankIncome?.linked) throw new ApiRequestError("not_linked", 409);
      return { sent: true };
    },
    async removeBankIncome() {
      needFresh();
      await delay(200);
      state.bankIncome = bankOff();
      save();
    },
    async getMailNotify() {
      need();
      if (state.scenario === "member" && params.get("mock_seat") !== "1") throw new ApiRequestError("owner_only", 403);
      await delay(100);
      return { available: true, address: "owner@example.ru", on: mailOn, reports: true, reports_on: mailReportsOn, asked: mailAsked };
    },
    async setMailNotify(input) {
      need();
      await delay(150);
      if (input.on !== undefined) mailOn = input.on;
      if (input.reports_on !== undefined) mailReportsOn = input.reports_on;
      mailAsked = true;
      return { available: true, address: "owner@example.ru", on: mailOn, reports: true, reports_on: mailReportsOn, asked: true };
    },
    async notifyOverview(): Promise<NotifyOverview> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(150);
      const pend = state.notifyPending;
      if (pend && ++pend.polls >= 2) {
        state.notifyChats.push({
          id: `n${Date.now()}`,
          chat_type: pend.purpose === "private" ? "private" : pend.purpose === "group" ? "supergroup" : "channel",
          title: pend.purpose === "private" ? null : pend.purpose === "group" ? "Команда сайта" : "Новости ВентПром",
          status: "active",
          status_reason: null,
          needs_relink: false,
          frequency: "daily1",
          kinds: [],
          consent_at: null,
          paused: false,
          linked_at: new Date().toISOString(),
          last_sent_at: null,
        });
        state.notifyPending = null;
      }
      save();
      return {
        configured: state.notifyBot !== null,
        bot: state.notifyBot?.bot ?? null,
        frequencies: [...NOTIFY_FREQS],
        kinds: [...NOTIFY_KINDS.map((kind) => ({ kind, available: true })), { kind: "positions", available: false }],
        max_chats: 5,
        chats: state.notifyChats.map((c) => ({ ...c, kinds: [...c.kinds] })),
      };
    },
    async notifyNewCode(purpose: NotifyPurpose): Promise<NotifyCode> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(250);
      if (!state.notifyBot) throw new ApiRequestError("bot_not_configured", 409);
      if (state.notifyChats.filter((c) => !c.needs_relink).length >= 5) throw new ApiRequestError("chat_limit", 409);
      state.notifyPending = { purpose, polls: 0 };
      save();
      const code = "DEMO-CODE-ONLY-NOT-REAL";
      const bare = state.notifyBot.bot.replace(/^@/, "");
      return {
        code,
        link: purpose === "private" ? `https://t.me/${bare}?start=${code}` : purpose === "group" ? `https://t.me/${bare}?startgroup=${code}` : null,
        purpose,
        expires_at: new Date(Date.now() + 30 * 60_000).toISOString(),
        instruction:
          purpose === "channel"
            ? `Сначала добавьте бота ${state.notifyBot.bot} администратором канала с правом публикации, потом опубликуйте в канале сообщение: /start ${code}. После привязки этот пост можно удалить. Код действует 30 минут и работает один раз.`
            : "Откройте ссылку в Telegram и нажмите «Start». Код действует 30 минут и работает один раз.",
      };
    },
    async notifyPatchChat(id: string, patch: NotifyChatPatch): Promise<NotifyChat> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(200);
      const c = state.notifyChats.find((x) => x.id === id);
      if (!c) throw new ApiRequestError("not_found", 404);
      if (patch.kinds !== undefined) {
        if (patch.kinds.includes("positions")) throw new ApiRequestError("kind_unavailable", 400);
        c.kinds = [...new Set(patch.kinds)];
        if (c.kinds.length && !c.consent_at) c.consent_at = new Date().toISOString();
      }
      if (patch.frequency !== undefined) c.frequency = patch.frequency;
      if (patch.paused !== undefined) c.paused = patch.paused;
      save();
      return { ...c, kinds: [...c.kinds] };
    },
    async notifyUnlinkChat(id: string) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(200);
      if (!state.notifyChats.some((x) => x.id === id)) throw new ApiRequestError("not_found", 404);
      state.notifyChats = state.notifyChats.filter((x) => x.id !== id);
      save();
    },
    async checkAiKey(id: string) {
      needAdmin();
      await delay(400);
      const k = keyById(id);
      const r = mockCheck(k);
      Object.assign(k, r.item);
      save();
      return { item: { ...k }, models: r.models };
    },
  };
}

/** Демо хода работы клиента (client_progress): слова как у сервера, данные выдуманные. */
function demoProgress(hasSite: boolean, analytics: boolean): ClientProgress {
  const step = (key: string, title: string, state: ClientProgressStep["state"], who: ClientProgressStep["who"], text: string, after: string[] = []): ClientProgressStep => ({ key, title, done: state === "done", state, who, text, code: "demo", at: null, after, since: state === "blocked" ? "2026-12-16T09:00:00Z" : null });
  const steps: ClientProgressStep[] = [
    step("service", "Работа по клиенту не остановлена", "done", null, ""),
    hasSite ? step("site", "Сайт добавлен", "done", null, "") : step("site", "Сайт добавлен", "blocked", "client", "Клиент еще не сохранил адрес сайта в «Подключениях»."),
    analytics ? step("yandex", "Яндекс подключен", "done", null, "Счетчик Метрики и сайт Вебмастера выбраны.") : step("yandex", "Яндекс подключен", hasSite ? "blocked" : "wait", hasSite ? "client" : null, "Яндекс не подключен.", hasSite ? [] : ["Сайт добавлен"]),
    step("company", "Информация о компании подтверждена", "blocked", "client", "Клиенту нужно подтвердить сведения в «О компании». Их может одобрить и команда в карточке клиента."),
    step("package", "Тариф назначен", "done", null, "30 статей в месяц по тарифу «Демо»."),
    step("plan", "План месяца согласован", "wait", null, "", ["Стратегия готова"]),
    step("published", "Статьи выходят на сайте", "wait", null, "", ["Статьи подготовлены"]),
  ];
  return { steps, blockers: steps.filter((s) => s.state === "blocked").map((s) => s.key), done: steps.filter((s) => s.done).length, total: steps.length, articles: {}, pubs: {} };
}
