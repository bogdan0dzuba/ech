// Что делать дальше по каждому сайту: тексты и адреса для сводки «Мои сайты» (Issue #1316).
// Решение принимает сервер (app/echo_api/sites_overview.py), здесь только слова и место, где это делается.
import { ACCESS_INVITE_PATH } from "../accessLink";
import type { IndexStop, Me, Project, SiteService, SiteServiceState, SiteSummary } from "../api/types";
import { canSetPlan, hasSection } from "../roles";
import { setupLine, SITE_SETUP_PATH } from "../siteSetup";
import { fmtDate, plural } from "../ui/kit";
import { releaseStopText } from "../ui/status";

export interface SiteStep {
  text: string;
  /** Для блока «Дальше» и верха «Подключений»: свой заголовок и подробность под строкой (пауза выпуска). */
  title?: string;
  note?: string;
  /** Одна кнопка к нужному месту. `account`: экран управления, а не кабинет сайта, переключать сайт не нужно. */
  /** `plan`: дело решает окно тарифа; в «Моих сайтах» оно открывается под строкой, из других мест ведем в карточку. */
  action?: { label: string; to: string; account?: boolean; plan?: boolean };
  /** Второй путь к тому же: подключить может не этот человек, а тот, у кого доступ. */
  other?: { label: string; to: string };
}

const METRIKA = "/connect?step=metrika", WEBMASTER = "/connect?step=webmaster", BLOG = "/connect?step=access";

/** Ответ клиента по ссылке, после которого нужна новая ссылка. */
const LINK_ANSWER: Record<string, string> = {
  skipped: "Клиент отложил доступ к Яндексу",
  failed: "Клиент не смог дать доступ к Яндексу",
  missing: "В Яндексе клиента нет этого сайта",
};

/** Ссылка клиенту действует: что по ней уже было. Коды: sites_overview._LINK_OPEN. */
const LINK_WAIT: Record<string, string> = {
  pending: "Ссылка создана, Яндекс по ней еще не подключали",
  opened: "Клиент открыл ссылку, но Яндекс еще не подключил",
  waiting: "Клиент начал вход в Яндекс, ждем доступ",
  expired: "Клиент начал вход в Яндекс и не закончил: попросите войти еще раз по той же ссылке",
};

/** Почему согласованная статья не выходит: коды очереди (client_progress.QUEUE_STOP) и работа публикатора. */
const QUEUE_STOP: Record<string, string> = {
  no_publication: "Согласованная статья не встала в очередь",
  auto_blocked: "Статья принята, но ее выпуск сейчас не разрешен",
  baseline_missing: "Нет исходного среза сайта, без него статья не выйдет",
  baseline_unsealed: "Исходный срез сайта не зафиксирован, без него статья не выйдет",
  index_share_hold: "Новые статьи ждут: Google берет мало страниц или последних статей, или свежей проверки нет",
  limit_zero: "Дневной предел публикаций равен нулю",
  work_access: "Публикация остановлена: нет допуска к работе",
  restore_hold: "Статьи готовы, публикации остановлены после восстановления базы",
  publisher_off: "Статьи готовы, автоматическая публикация пока выключена",
};
/** Подготовка первых статей ждет сотрудника (sites_overview._STUCK). */
const PREPARE_STUCK: Record<string, string> = {
  topics: "Темы статей ждут решения команды",
  no_topics: "Темы для статей закончились, нужен новый набор",
  pages: "Сайт прочитан не полностью, план статей ждет",
  limit: "План статей не собрать: нет объема по тарифу",
  folder: "Папке статей клиента нужно имя, его задает суперадмин",
  error: "План статей не собрался, нужна помощь разработчика",
};
/** Почему Google держит выпуск, коротко (release_stop.index_detail). */
const INDEX_SHORT: Record<IndexStop["why"], string> = {
  share: "в поиске Google мало страниц сайта",
  low: "в поиске Google мало страниц сайта",
  recent: "Google не берет в поиск последние статьи",
  both: "в поиске Google мало страниц и последних статей",
  unchecked: "в Google проверены не все страницы",
  stale: "нет свежей проверки страниц в Google",
  no_data: "страницы еще не проверены в Google",
};

/** Пауза выпуска из-за Google: статьи готовы, а выпуск стоит. Кто делает следующий шаг и когда проверка: releaseStopText. */
function indexStep(index: IndexStop | undefined, staff: boolean): SiteStep {
  const pages = { label: "Страницы в поиске", to: staff ? "/analytics?tab=pages#team-tools" : "/analytics?tab=pages" };
  if (!index || !INDEX_SHORT[index.why]) return { text: QUEUE_STOP.index_share_hold, action: pages };
  const own = index.checking || index.starts_itself;
  return {
    title: own ? "Статьи готовы, выпуск на паузе. От вас ничего не нужно" : "Статьи готовы, выпуск на паузе",
    text: `Выпуск на паузе: ${INDEX_SHORT[index.why]}`,
    note: releaseStopText("index", index, fmtDate),
    action: index.needs_google ? { label: "Подключить Google", to: "/connect?step=google" } : pages,
  };
}

/** Остановки на сервере: карточка клиента их не снимает, вести туда незачем. */
const SERVER_STOP = ["restore_hold", "publisher_off"];

/** Место действия у сотрудника с нужным разделом; без раздела остается только текст. */
function inAdmin(me: Me, section: string, label: string, to: string): SiteStep["action"] {
  return hasSection(me, section) ? { label, to, account: true } : undefined;
}

/** Тариф назначает и продлевает тот, кому это открыто: без права кнопка вела бы в карточку, где этого действия нет. */
function tariffStep(me: Me, text: string, label: string, card: string): SiteStep {
  return hasSection(me, "clients") && canSetPlan(me) ? { text, action: { label, to: card, account: true, plan: true } }
    : { text: `${text} (назначает сотрудник, которому открыты тарифы)` };
}

/** Дело сотрудника по коду шага. Ссылку создали, но клиент по ней не заходил, или вход не закончен вовремя: передать ее или попросить снова. Дальше ждем клиента. */
export const ownStep = ({ group, next }: SiteSummary): boolean => group === "act" || (next.code === "wait_access" && ["pending", "expired"].includes(next.reason ?? "pending"));

/** Google и соцсети необязательны и группу сайта не меняют, но при их сбое «ничего не нужно» неправда. Яндекс берем только при ok: пока его настраиваем или ждем клиента, он требует действия по праву. */
export function brokenService(site: SiteSummary) {
  return site.group === "stopped" || ownStep(site) ? undefined : SERVICES.find((s) => (site.next.code === "ok" || ["google", "telegram", "vk", "threads"].includes(s.key)) && site.services[s.key] === "act");
}

/** Шаги о сведениях о компании: в «Клиентах» нажатие по самим словам открывает их, и на просмотр тоже. */
export const COMPANY_STEPS = ["Не заполнены сведения о компании", "Уберите личные данные из сведений о компании", "Сведения о компании собраны с сайта, подтвердите их", "Сведения о компании собраны с сайта не все: дополните и подтвердите"];

/** Дела сотрудника, которые не видны за следующим шагом: те же слова и места, что у самого шага. */
export const siteGaps = (site: SiteSummary, project: Project, me: Me): SiteStep[] =>
  (site.gaps ?? []).map((g) => siteStep({ ...site, group: "act", next: { reason: null, date: null, ...g } }, project, me));

export function siteStep(site: SiteSummary, project: Project, me: Me): SiteStep {
  const staff = me.platform_role !== "client";
  const { code, reason, count, who, date } = site.next;
  const card = `/admin/clients/${encodeURIComponent(project.id)}`;
  const steps: Record<string, () => SiteStep> = {
    site_off: () => ({ text: "Сайт отключен", action: { label: "Включить сайт", to: "/settings#site-off" } }),
    suspended: () => ({ text: "Работы приостановлены", action: inAdmin(me, "clients", "Карточка клиента", card) }),
    closed: () => ({ text: "Договор закрыт" }),
    deleted: () => ({ text: "Данные удалены" }),
    deletion_request: () => ({ text: "Подана заявка на удаление данных", action: inAdmin(me, "clients", "Открыть заявку", "/admin/clients#deletion") }),
    deletion_overdue: () => ({ text: "Заявка на удаление ждет решения", action: inAdmin(me, "clients", "Открыть заявку", "/admin/clients#deletion") }),
    deletion_approved: () => ({ text: "Данные готовятся к удалению" }),
    add_site: () => ({ text: "Адрес сайта не указан", action: { label: "Указать адрес", to: "/connect?step=site&guided=1" } }),
    publish_problem: () => ({
      text: staff ? "Публикация статьи не прошла" : "Публикация статьи задержалась, мы разбираемся",
      action: inAdmin(me, "clients", "Разобрать", "/admin/clients#decisions"),
    }),
    // отправил ли сотрудник ссылку, сервер не знает: говорим только «создана» (№1206)
    wait_access: () => ({
      text: LINK_WAIT[reason && Object.hasOwn(LINK_WAIT, reason) ? reason : "pending"],
      action: { label: !reason || reason === "pending" ? "Передать клиенту" : "Карточка ссылки", to: ACCESS_INVITE_PATH },
    }),
    ask_access: () => staff
      ? { text: (reason && LINK_ANSWER[reason]) ?? "Нет доступа к Яндексу", action: { label: "Запросить доступы", to: ACCESS_INVITE_PATH } }
      : { text: "Яндекс не подключен", action: { label: "Подключить свой", to: METRIKA }, other: { label: "Ссылка владельцу", to: ACCESS_INVITE_PATH } },
    ask_access_again: () => ({
      text: (staff && reason && LINK_ANSWER[reason]) || "Доступ к Яндексу перестал работать",
      action: staff ? { label: "Запросить снова", to: ACCESS_INVITE_PATH } : { label: "Восстановить", to: "/connect" },
    }),
    fix_metrika: () => ({ text: "Метрика не отдает данные", action: { label: "Исправить", to: METRIKA } }),
    fix_webmaster: () => ({
      text: reason === "verification_needed" ? "Сайт не подтвержден в Вебмастере" : "Вебмастер не отдает данные",
      action: { label: "Исправить", to: WEBMASTER },
    }),
    // настройка сайта знает, чего не хватает: слова и кнопка той же причины стоят в ее карточке
    site_setup: () => ({ text: setupLine(reason), action: { label: "Что сделать", to: SITE_SETUP_PATH } }),
    setup_running: () => ({ text: "Настраиваем счетчик и Вебмастер сами" }),
    pick_counter: () => ({ text: "Не выбран счетчик Метрики", action: { label: "Выбрать счетчик", to: METRIKA } }),
    pick_host: () => ({ text: "Не выбран сайт в Вебмастере", action: { label: "Выбрать сайт", to: WEBMASTER } }),
    check_counter: () => ({ text: "Метрика не видит посещений сайта", action: { label: "Проверить счетчик", to: METRIKA } }),
    paused: () => who === "me"
      ? { text: "Публикации на паузе", action: { label: "Снять паузу", to: "/settings#publishing" } }
      : { text: who === "team" ? "Публикации приостановила команда Echo AI" : "Публикации приостановил другой владелец сайта", action: inAdmin(me, "clients", "Карточка клиента", card) },
    // блог заведен: запись домена видит и клиент по своей ссылке
    publish_action_required: () => reason === "format_confirm" ? { text: "Подтвердите формат статей", action: { label: "Открыть", to: BLOG } }
      : reason === "format_article" ? { text: "Нужна одна статья на сайте", action: { label: "Что осталось", to: BLOG } }
      : reason === "dns_pending" ? { text: "Добавьте запись домена для блога", action: { label: "Показать запись", to: BLOG } } : ({ text: "Некуда публиковать статьи", action: { label: "Подключить блог", to: BLOG } }),
    publish_error: () => ({ text: "Подключение блога нужно исправить", action: { label: "Исправить", to: BLOG } }),
    wait_helper: () => ({ text: "Ждем настройку блога на сайте", action: { label: "Что осталось", to: BLOG } }),
    wait_merge: () => ({ text: staff ? "Статья отправлена, ждем сборку на сайте клиента" : "Статья отправлена на ваш сайт и ждет сборки", action: { label: "Открыть статьи", to: "/articles" } }),
    publish_unknown: () => ({ text: "Нет данных о публикации", action: { label: "Проверить", to: BLOG } }),
    revision_requested: () => ({ text: "Статья на доработке" }),
    nothing_approved: () => ({ text: "Согласованных статей нет" }),
    publish_team_pending: () => ({ text: "Проверяем публикацию на сайте" }),
    fill_company: () => ({ text: COMPANY_STEPS[0], action: { label: "Заполнить", to: "/brief" } }),
    confirm_company: () => ({ text: COMPANY_STEPS[2], action: { label: "Проверить", to: "/brief" } }),
    complete_company: () => ({ text: COMPANY_STEPS[3], action: { label: "Проверить", to: "/brief" } }),
    wait_company: () => ({ text: "Собираем сведения о компании с сайта" }),
    fix_company: () => ({ text: COMPANY_STEPS[1], action: { label: "Исправить", to: "/brief" } }),
    // чужую анкету одобряет только суперадмин, в карточке клиента; свою владелец проекта у себя в «О компании»
    approve_brief: () => ({ text: staff ? "Сведения о компании ждут проверки" : "Сведения о компании не подтверждены",
      action: me.platform_role === "super_admin" && project.role !== "owner" ? { label: "Проверить", to: `${card}#brief`, account: true } : { label: "Проверить", to: "/brief" } }),
    no_package: () => staff ? tariffStep(me, "Тариф не назначен", "Назначить", card) : { text: "Тариф не подключен, свяжитесь с менеджером" },
    no_access: () => staff ? tariffStep(me, "Работы стоят: у проекта нет допуска", "Проверить тариф", card) : { text: "Работы приостановлены, свяжитесь с менеджером" },
    approve_plan: () => ({ text: "План статей на месяц ждет согласования", action: { label: "Открыть план", to: "/strategy" } }),
    review_articles: () => ({
      text: `${count ? `${plural(count, "статья", "статьи", "статей")} на согласовании` : "Статьи на согласовании"}${who === "seat" ? " у клиента" : ""}`,
      action: { label: who === "seat" ? "Посмотреть" : "Согласовать", to: "/articles" },
    }),
    managed: () => ({ text: "Подключения и настройку ведет ваш менеджер" }),
    package_ended: () => staff ? tariffStep(me, "Тариф закончился", "Продлить", card) : { text: "Срок тарифа закончился, свяжитесь с менеджером" },
    renew_package: () => tariffStep(me, (site.package?.days_left ?? 1) > 0 ? "Тариф скоро закончится" : "Тариф закончился", "Продлить", card),
    manual_ready: () => ({ text: "Статья готова, ее нужно выложить на сайт", action: { label: "Открыть статьи", to: "/articles" } }),
    // запрет включил владелец проекта или сама проверка (решения 1344, 1546): причина и доля видны ему самому
    queue_stopped: () => reason === "index_share_hold" ? indexStep(site.next.index, staff) : ({
      text: staff ? (reason && QUEUE_STOP[reason]) || "Согласованная статья не выходит" : "Публикация статьи задержалась, напишите нам",
      action: reason && SERVER_STOP.includes(reason) ? undefined : inAdmin(me, "clients", "Разобрать", card),
    }),
    scheduled: () => ({ text: date ? `Следующая статья выйдет ${fmtDate(date)}` : "Статья выйдет по календарю" }),
    starts: () => ({ text: date ? `Статьи начнут выходить ${fmtDate(date)}, с начала пакета` : "Статьи начнут выходить с начала пакета" }),
    queued: () => ({ text: "Статья в очереди на публикацию" }),
    wait_first_data: () => ({ text: reason === "wm_not_indexed" ? "Яндекс отвечает, что сайта нет в поиске" : reason === "wm_not_loaded" ? "Яндекс еще собирает данные по сайту" : "Ждем первые данные" }),
    visits_delayed: () => ({ text: "Метрика задерживает данные, проверяем сами" }),
    data_stale: () => ({ text: "Данные обновятся сами" }),
    tech_error_metrika: () => ({ text: "Метрика не ответила, повторим сами" }),
    tech_error_webmaster: () => ({ text: "Вебмастер не ответил, повторим сами" }),
    preparing: () => ({ text: "Готовим первые статьи" }),
    // проверку сайта запускает только владелец проекта
    prepare_stuck: () => reason === "pages"
      ? project.role === "owner" ? { text: PREPARE_STUCK.pages, action: { label: "Проверить сайт", to: "/plan" } } : { text: `${PREPARE_STUCK.pages}: проверку сайта запускает владелец` }
      : reason === "limit" ? tariffStep(me, PREPARE_STUCK.limit, "Проверить тариф", card)
      : { text: (reason && PREPARE_STUCK[reason]) || "Подготовка статей остановилась", action: inAdmin(me, "clients", "Карточка клиента", card) },
    ok: () => reason === "google_missing" ? { text: "Все работает, но сайта нет в Google Search Console", action: { label: "Как добавить", to: ACCESS_INVITE_PATH } }
      : reason === "google_choice" ? { text: "Все работает, но в Google выбрано не все", action: { label: "Проверить", to: "/connect?step=google" } }
        : { text: "Все работает" },
  };
  const usual = Object.prototype.hasOwnProperty.call(steps, code) ? steps[code]() : { text: "Нет данных о следующем шаге" };
  const broken = code === "managed" ? undefined : brokenService(site); // клиенту чинить нечего: сайт ведет сотрудник (Issue #1671)
  const step: SiteStep = broken ? { text: `${broken.name}: нужно действие${code === "ok" ? "" : `. ${usual.text}`}`, action: { label: "Проверить", to: broken.to } } : usual;
  // Менять подключения может только владелец проекта: участнику остается текст. Согласует тот, кого назвал сервер.
  if (project.role === "owner" || (code === "review_articles" && who === "me") || step.action?.account) return step;
  const { action, other, ...words } = step;
  return words;
}

/** Тариф строкой: название и до какого дня. `warn`: пора продлевать или уже закончился. */
export function siteTariff(plan: SiteSummary["package"]): { title: string; until: string; warn: boolean } | null {
  if (!plan) return null;
  if (plan.awaits_first_article) return { title: plan.title, until: `срок начнется с первой статьи${Date.parse(plan.started_on) > Date.now() ? `, не раньше ${fmtDate(plan.started_on)}` : ""}`, warn: false };
  const day = fmtDate(plan.ends_on);
  const until = plan.days_left <= 0 ? `закончился ${day}`
    : plan.renew ? `до ${day}, осталось ${plan.days_left} дн.`
      : Date.parse(plan.started_on) > Date.now() ? `с ${fmtDate(plan.started_on)} до ${day}` : `до ${day}`;
  return { title: plan.title, until, warn: plan.renew };
}

/** Изменение визитов к прошлой неделе. Процент считает сервер и только при достаточной базе, иначе прошлое число. */
export function visitsChange(v: NonNullable<SiteSummary["visits"]>): string {
  if (v.pct !== null) return `${v.pct > 0 ? "+" : ""}${Math.round(v.pct)}%`.replace("-", "−");
  return v.before === null ? "" : `было ${v.before}`;
}

/** Что бот сделал с недельным отчетом сайта. warn: последняя отправка не прошла или не подтверждена. */
export function reportNote(r: NonNullable<SiteSummary["report"]>): { text: string; warn: boolean } {
  const parts = [r.sent_at ? `бот отправил ${fmtDate(r.sent_at)}` : r.auto && !r.problem ? "бот еще не отправлял" : null,
    r.problem === "failed" ? "последняя отправка не прошла" : r.problem === "unknown" ? "отправка не подтверждена, проверьте чат" : null,
    r.auto ? null : r.sent_at || r.problem ? "сам не приходит" : "автоотчет не включен"];
  return { text: parts.filter(Boolean).join(", "), warn: r.problem !== null };
}

export const SERVICES: { key: SiteService; name: string; to: string }[] = [
  { key: "yandex", name: "Яндекс", to: "/connect" },
  { key: "google", name: "Google", to: "/connect?step=google" },
  { key: "site", name: "Публикация", to: BLOG },
  { key: "telegram", name: "Telegram", to: "/connect#telegram" },
  { key: "vk", name: "ВКонтакте", to: "/connect#vk" },
  { key: "threads", name: "Threads", to: "/connect#threads" },
];

export const SERVICE_STATE: Record<SiteServiceState, { mark: string; text: string }> = {
  on: { mark: "✓", text: "работает" },
  wait: { mark: "…", text: "ждем" },
  act: { mark: "!", text: "нужно действие" },
  off: { mark: "+", text: "не подключено" },
  unknown: { mark: "?", text: "нет данных" },
};

export const ALL_CONNECTED = "Все подключено";

/**
 * Подключения сайта одной строкой. «Работает» и «сервисов», а не «Подключено N из M»: так считает экран «Подключения» у клиента, и
 * там другие строки (вход в Яндекс, счетчик и Вебмастер отдельно, без соцсетей; у сотрудника счета там нет). «Ждем»: клиенту нажать
 * нечего, ждем данных, ответа сервиса, разработчика сайта или нашу команду. `named`: сотруднику неподключенное называем по имени.
 */
export function servicesLine(states: { name: string; state: SiteServiceState }[], named = false): string {
  const on = states.filter((s) => s.state === "on").length;
  if (on === states.length) return ALL_CONNECTED;
  const waits = states.filter((s) => s.state === "wait").map((s) => s.name).join(", ");
  const off = named ? states.filter((s) => s.state === "off").map((s) => s.name).join(", ") : "";
  if (on && off) return `Работает ${on} из ${states.length}, ${waits && `ждем: ${waits}, `}не подключено: ${off}`;
  if (on) return waits ? `Работает ${on} из ${states.length}, ждем: ${waits}` : `Работает ${on} из ${states.length} сервисов`;
  if (waits) return `Ждем: ${waits}`;
  if (states.some((s) => s.state === "act")) return "Пока не работает";
  return states.some((s) => s.state === "unknown") ? "Нет данных" : "Не подключено";
}

const SITE_SCREENS = ["/overview", "/analytics", "/ai", "/articles", "/strategy", "/published", "/settings", "/brief", "/notifications",
  "/connect", "/audit", "/health", "/plan", "/edit"];

/** Раздел, который остается открытым при смене сайта. Адрес записи и шаг мастера относятся к прежнему сайту и отбрасываются. */
export function sectionFor(pathname: string, home: string): string {
  return SITE_SCREENS.find((s) => s !== "/overview" && (pathname === s || pathname.startsWith(`${s}/`))) ?? home;
}
