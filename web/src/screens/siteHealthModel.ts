import type { HealthItem, HealthSource, HealthStatus } from "../api/types";
import type { Tone } from "../ui/kit";

/** Подписи статусов страницы «Здоровье сайта». Тон: зеленый только у «в порядке», серый у «нет данных». */
/** Блок Google на странице отдельный: числа Google и Яндекса не складываются (AGENTS.md, «Отчеты клиентам»). Ключи как у сервера. */
export const GOOGLE_SOURCE_KEYS = ["google_search", "google_genai", "google_traffic"];
export const isGoogleSource = (key: string): boolean => GOOGLE_SOURCE_KEYS.includes(key);

export const HEALTH_STATUS: Record<HealthStatus, { label: string; tone?: Tone }> = {
  ok: { label: "Данные свежие", tone: "ok" },
  pending: { label: "Идет проверка", tone: "accent" },
  stale: { label: "Данные устарели", tone: "warn" },
  no_data: { label: "Нет данных" },
  error: { label: "Сбой сбора данных", tone: "crit" },
  action_required: { label: "Нужно действие", tone: "warn" },
  not_connected: { label: "Яндекс не подключен" },
};

/** Числа скрыты от смотрящего (чужой кабинет, решение 1666, п. 4). Есть ли они, сервер не говорит: не пишем и «нет данных». */
export const hiddenNumbers = (s: Pick<HealthSource, "reason">): boolean => s.reason === "support_hidden";

/** Подпись состояния источника. */
export const statusLabel = (s: Pick<HealthSource, "status" | "reason">): string => (hiddenNumbers(s) ? "Скрыто" : HEALTH_STATUS[s.status].label);

// За подключение отвечает менеджер. Сохраняем причину без задания клиенту.
const managedReasons = new Map([
  ["site_missing", "Адрес сайта не указан."],
  ["host_not_selected", "Не выбран сайт в Вебмастере."],
  ["counter_not_selected", "Не выбран счетчик Метрики."],
  ["sitemap_not_found", "Карта сайта не найдена ни в robots.txt, ни по адресу /sitemap.xml."],
  ["other_site", "Проверка относится к другому адресу."],
  ["wm_not_indexed", "По данным Яндекса сайта пока нет в поиске. Для нового сайта это обычно. Проверяем раз в сутки."],
  ["subject_changed", "Сайт или счетчик изменился. Прежние числа не показываем, новых пока нет."],
  ["verification_needed", "Права на сайт в Вебмастере не подтверждены."],
  ["google_not_connected", "Google не подключен. Подключение по желанию."],
  ["google_scope_not_granted", "Нет доступа к данным этого сервиса Google."],
  ["verification_failed", "Яндекс не смог подтвердить права на сайт."],
  ["scopes_missing", "При подключении выданы не все права."],
  ["refresh_rejected", "Доступ к Яндексу отозван или истек."],
  ["no_refresh_token", "Доступ к Яндексу перестал работать."],
  ["token_expiring", "Доступ к Яндексу скоро истечет, и продлить его не удалось."],
  ["api_rejected", "Метрика или Вебмастер не принимают доступ."],
  ["google_scopes_missing", "При подключении Google выданы не все права."],
  ["google_refresh_rejected", "Доступ к Google отозван или истек."],
  ["google_no_refresh_token", "Доступ к Google перестал работать."],
  ["google_api_rejected", "Search Console или Google Analytics не принимают доступ."],
  ["google_unknown", "Подключение Google требует действия."],
  ["yandex_revoked", "Доступ к Яндексу отозван."],
  ["ga4_not_selected", "Google Analytics 4 не подключен. Он необязателен."],
]);

const managedGoogleReasons = new Map([
  ["scope_missing", "Google не дал доступ к этому сервису при последнем сборе."],
  ["forbidden", "Google не дал доступ к выбранному сайту или ресурсу."],
  ["token_rejected", "Google отклонил доступ при последнем сборе."],
]);

export function managedReasonText(s: HealthSource): string | null {
  if (!s.reason || s.status === "ok") return null;
  if (isGoogleSource(s.key)) return managedGoogleReasons.get(s.reason) ?? managedReasons.get(s.reason) ?? null;
  if (s.reason === "token_rejected") return "Яндекс не принял доступ при сборе.";
  if (s.reason === "forbidden") return "Нет доступа к источнику, выбранному сайту или счетчику Яндекса.";
  if (s.reason === "not_found") return "Выбранного сайта или счетчика нет в аккаунте Яндекса.";
  return managedReasons.get(s.reason) ?? null;
}

/**
 * Тексты общих кодов сбоя сбора (ERROR_CODES сервера) для источников Google. Коды общие для всех источников, поэтому
 * текст берется по источнику (reasonText): сбой Яндекса не называет Google, сбой Google не называет Яндекс.
 * Тексты Яндекса под теми же кодами добавляются в REASON отдельно (сборщики Вебмастера и Метрики) и с этими не пересекаются.
 */
const GOOGLE_REASON: Record<string, string> = {
  not_collected_yet: "Чисел Google пока нет. Первые числа собираем сразу после выбора сайта в Search Console, дальше обновляем раз в сутки.",
  // metric_days._baseline: у Google в исходном срезе своего источника нет
  no_baseline: "Для Google исходного среза нет: в срез до начала работы входят только Яндекс и Метрика, поэтому сравнения нет.",
  unavailable: "Google не ответил при последнем сборе. Прежние числа, если они есть, показаны с датой.",
  scope_missing: "Google не дал доступ к этому сервису при последнем сборе. Что сделать, написано на шаге Google в «Подключениях».",
  app_unavailable: "Сбой на нашей стороне при обращении к Google: мы это видим и исправляем. Ваше подключение не менялось.",
  forbidden: "Google не дал доступ к выбранному сайту или ресурсу. Проверьте выбор на странице «Подключения».",
  token_rejected: "Google отклонил доступ при последнем сборе. Если так повторится, подключите Google заново.",
  rate_limited: "Google ограничил число запросов. Данные появятся при следующем сборе.",
  bad_response: "Google вернул числа, которые не прошли проверку, поэтому они не показаны.",
};

const REASON: Record<string, string> = {
  site_missing: "Адрес сайта не указан.",
  not_checked_yet: "Эту проверку еще не запускали.",
  not_collected_yet: "Эти данные еще не собирались: сбор еще не подключен или первый сбор не прошел. Пока чисел нет.",
  first_collect: "Собираем первые числа прямо сейчас, обычно это несколько минут. Обновите страницу чуть позже.",
  sitemap_not_found: "Карта сайта не найдена: ни в robots.txt (строка Sitemap), ни по адресу /sitemap.xml. Добавьте ее на сайт.",
  sitemap_site_unreachable: "Сайт не ответил при чтении карты. Это временно или сайт закрыт от нашей проверки; повторим при следующем сборе.",
  sitemap_empty: "Карта сайта найдена, но в ней нет адресов страниц.",
  sitemap_unreadable: "Карту сайта не удалось прочитать целиком (сжата, слишком большая или часть недоступна), поэтому не отправляем.",
  sitemap_permission_missing:
    "Карту сайта в Вебмастер не отправляем: при подключении Яндекса дан доступ только на чтение. Яндекс обычно находит карту сам, если она указана в robots.txt.",
  sitemap_send_unknown: "Отправка карты сайта начата, но результат не записан. Он выяснится при следующем сборе, повтор не раньше чем через сутки.",
  sitemap_send_failed: "Яндекс не принял карту сайта. Попробуем снова при следующем сборе, не чаще раза в сутки.",
  sitemap_not_sent_yet: "Карта прочитана, но еще не отправлена в Вебмастер: отправляем при ближайшем сборе, не чаще раза в сутки.",
  diagnostics_not_checked: "Яндекс еще не проверил сайт. Как только проверит, найденные проблемы появятся здесь. От вас ничего не нужно.",
  diagnostics_partial: "Яндекс проверил сайт не полностью. Среди проверенного проблем нет, остальное пока неизвестно. От вас ничего не нужно.",
  history_stalled: "Яндекс отвечает, но новых данных в своей истории по сайту не присылает (дата в пояснении ниже). Числа могут не отражать текущее состояние сайта.",
  rate_limited: "Яндекс просит не обращаться слишком часто. Сбор повторится позже; прежние числа показаны с датой.",
  wm_not_loaded: "Яндекс еще собирает данные по сайту: так бывает, если сайт недавно добавлен в Вебмастер. От вас ничего не нужно.",
  wm_not_indexed: "Яндекс отвечает, что сайта нет в поиске, поэтому новых чисел нет. Для нового сайта это обычно, проверяем раз в сутки. Если сайт работает давно, проверьте, не закрыт ли он от поиска.",
  yandex_unavailable: "Яндекс не ответил при сборе. Прежние числа показаны с датой, новый сбор повторится.",
  token_rejected: "Яндекс не принял доступ при сборе. Если так будет и дальше, подключите Яндекс заново.",
  bad_response: "Яндекс вернул данные не в том виде, который мы ожидаем. Числа не записаны, прежние показаны с датой.",
  forbidden: "У вашего подключения нет права на этот источник или на выбранный сайт или счетчик.",
  not_found: "Выбранного сайта или счетчика нет в вашем аккаунте Яндекса. Проверьте выбор на странице «Интеграции».",
  timeout: "Сбор не уложился во время. Повторится позже.",
  quota_exceeded: "Исчерпан лимит запросов Яндекса. Сбор повторится позже.",
  error: "При сборе произошел сбой на нашей стороне. Прежние числа показаны с датой.",
  subject_changed: "Вы сменили сайт, счетчик или сайт в Вебмастере: числа прежнего не показываются. Новых данных пока нет.",
  no_numbers: "Источник не передал ни одного числа.",
  data_unreadable: "Сохраненные числа не удалось прочитать, поэтому они не показаны.",
  last_check_failed: "Последняя проверка доступа не удалась (сеть, Яндекс или наш сбой). Работает ли доступ, неизвестно; подключение не менялось.",
  unknown: "Причина неизвестна.",
  other_site: "Проверка относится к другому адресу. Запустите ее заново для текущего сайта.",
  site_unreachable: "Сайт не удалось проверить.",
  host_not_selected: "Не выбран сайт в Вебмастере.",
  counter_not_selected: "Не выбран счетчик Метрики.",
  host_mismatch: "Выбранный сайт в Вебмастере не совпадает с адресом сайта.",
  verification_needed: "Права на сайт в Вебмастере не подтверждены. Подтвердите их на странице «Подключения».",
  verification_failed: "Яндекс не смог подтвердить права на сайт. Подробности на странице «Подключения».",
  verification_running: "Яндекс проверяет права на сайт. Обычно это занимает до нескольких часов.",
  yandex_error: "Яндекс ответил внутренней ошибкой. Данные появятся при следующей проверке.",
  scopes_missing: "При подключении выданы не все права. Подключите Яндекс заново.",
  refresh_rejected: "Доступ к Яндексу отозван или истек. Подключите Яндекс заново.",
  no_refresh_token: "Доступ к Яндексу перестал работать. Подключите Яндекс заново.",
  token_expiring: "Доступ к Яндексу скоро истечет, и продлить его не удалось. Подключите Яндекс заново, пока он еще работает.",
  api_rejected: "Метрика или Вебмастер не принимают доступ. Подключите Яндекс заново.",
  google_not_connected: "Google не подключен. Это по желанию: Search Console подключается в «Подключениях», GA4 необязателен.",
  google_scope_not_granted: "При подключении Google вы не выдали доступ к этому сервису. Как добавить этот доступ, написано на странице «Подключения»: там видно, что выдано сейчас и что изменится после повторного подключения.",
  gsc_not_selected: "Не выбран сайт в Google Search Console.",
  ga4_not_selected: "Google Analytics 4 не подключен. Он необязателен: если счетчик уже стоит на сайте, выберите ресурс в шаге Google.",
  google_scopes_missing: "При подключении Google выданы не все права. Подключите Google заново.",
  google_refresh_rejected: "Доступ к Google отозван или истек. Подключите Google заново.",
  google_no_refresh_token: "Доступ к Google перестал работать. Подключите Google заново.",
  google_api_rejected: "Search Console или Google Analytics не принимают доступ. Подключите Google заново.",
  support_hidden: "Числа Google видит только тот, кто ведет сайт.",
  google_no_rows: "Google пока не вернул данных за период: у нового сайта или ресурса без визитов их может не быть. Это не ноль, а отсутствие данных. Проверка идет раз в сутки.",
  metrika_no_visits: "Метрика не зафиксировала ни одного визита за период для анализа: он кончается за 3 дня до сегодня, последние дни Метрика еще дорабатывает. Так бывает, если счетчик создан недавно или его код еще не стоит на сайте. Это не ноль, а отсутствие данных. Свежие визиты, если они есть, видны в блоке «Сейчас на сайте» с пометкой «предварительные».",
  google_unknown: "Подключение Google требует действия. Подключите Google заново.",
  internal: "Не удалось собрать этот блок. Остальные блоки показаны.",
  // причины экрана «Аналитика» (периоды, сравнение, визиты по источникам)
  start_unknown: "Дата начала работы неизвестна, поэтому период «с начала работы» посчитать нельзя. Показываем 28 и 90 дней.",
  too_early: "С начала работы прошло меньше 28 дней: средний месяц из нескольких дней не считаем, чтобы не вводить в заблуждение.",
  start_before_history: "Начало работы раньше, чем у нас есть собранная история: период «с начала работы» целиком посчитать нельзя. Показываем 28 и 90 дней.",
  incomplete_period: "За часть дней периода данных нет, поэтому итог не показываем: неполная сумма была бы занижена. Это не ноль.",
  incomplete_window: "За часть дней периода данных нет, поэтому итог не показываем: неполная сумма была бы занижена. Это не ноль.",
  history_short: "Сервис присылает числа не за весь период: в начале периода данных у него нет (счетчика или сайта в поиске тогда еще не было). Итог за весь период не показываем, чтобы не занизить его.",
  days_not_collected_yet: "Сбор работает, но числа по дням для анализа еще не собраны. Обычно они приходят вместе с первым сбором после подключения, иначе после ближайшего сбора: он идет раз в сутки. Свежие числа видны в блоке «Сейчас на сайте».",
  no_previous_period: "Прошлого периода той же длины в нашей истории еще нет, сравнивать не с чем.",
  no_previous_window: "Прошлого периода той же длины в нашей истории еще нет, сравнивать не с чем.",
  before_first_visit: "Прошлый период начался раньше первого визита на сайте: сравнивать не с чем.",
  no_baseline: "Исходного среза до начала работы нет, поэтому сравнения нет.",
  no_visits_yet: "Визитов на сайте пока нет, поэтому разбить их по источникам нечего. Это не ноль, а отсутствие данных.",
  no_visits_in_window: "За выбранный период визитов без роботов нет. Попробуйте период 90 дней.",
  yandex_revoked: "Доступ к Яндексу отозван. Подключите Яндекс заново на странице «Подключения».",
};

/** Текст причины по коду, без статуса (причина сравнения, причина у числа). Незнакомый код: null, не выдумываем. */
export function reasonByCode(reason: string | null | undefined, key?: string): string | null {
  if (!reason) return null;
  if (key && isGoogleSource(key) && GOOGLE_REASON[reason]) return GOOGLE_REASON[reason];
  return REASON[reason] ?? null;
}

/** Объяснение для источника простыми словами. Незнакомый код не выдумываем: общий текст без кода. */
export function reasonText(s: Pick<HealthSource, "status" | "reason"> & { key?: string }): string | null {
  if (s.status === "not_connected") return "Яндекс не подключен: без него нет данных Метрики и Вебмастера.";
  if (s.status === "ok") return null;
  if (s.status === "stale" && !s.reason) return "Данные давно не обновлялись. Это не значит, что с сайтом что-то не так: новых чисел просто нет.";
  if (!s.reason && s.status !== "error") return null;
  if (s.reason && s.key && isGoogleSource(s.key) && GOOGLE_REASON[s.reason]) return GOOGLE_REASON[s.reason];
  if (s.reason && REASON[s.reason]) return REASON[s.reason];
  if (s.status === "error") return "При последнем сборе произошел сбой. Если прежние числа есть, они показаны с датой.";
  return null;
}

/** Причина «еще не подключено» коротко: такие источники показываются одной карточкой, а не блоком на каждый (Issue #569). */
const SETUP: Record<string, string> = {
  site_missing: "не указан адрес сайта",
  not_connected: "Яндекс не подключен",
  google_not_connected: "Google не подключен",
};

/** Источник без данных только потому, что еще не подключено (нет сайта, Яндекса или Google). Ключ причины или null. */
export function setupReason(s: Pick<HealthSource, "status" | "reason" | "items" | "observed_at">): string | null {
  if (s.items.length > 0 || s.observed_at) return null;
  if (s.status === "not_connected") return "not_connected";
  if (s.status === "no_data" && (s.reason === "site_missing" || s.reason === "google_not_connected")) return s.reason;
  return null;
}

/** Строка для общей карточки: «не указан адрес сайта, Google не подключен». Порядок как у источников. */
export function setupText(sources: Pick<HealthSource, "status" | "reason" | "items" | "observed_at">[]): string {
  const keys = [...new Set(sources.map(setupReason).filter((k): k is string => !!k))];
  return keys.map((k) => SETUP[k]).join(", ");
}

/** Источник подключен, но чисел еще не было ни разу: пустая карточка о нем ничего не добавляет (Issue #1206). */
export function waitsFirst(s: Pick<HealthSource, "status" | "reason" | "items" | "observed_at">): boolean {
  return s.items.length === 0 && !s.observed_at && s.status === "no_data" && s.reason === "not_collected_yet";
}

/** Нужна ли ссылка на «Подключения» (подключить, выбрать сайт, подтвердить права). */
export function needsConnectLink(s: Pick<HealthSource, "status" | "reason">): boolean {
  if (s.reason?.startsWith("sitemap_")) return false; // карту сайта исправляют на сайте, а не в «Интеграциях»
  if (s.status === "not_connected" || s.status === "action_required") return true;
  return ["site_missing", "host_not_selected", "counter_not_selected", "google_not_connected", "google_scope_not_granted", "gsc_not_selected"].includes(s.reason ?? ""); // GA4 необязателен: «выберите ресурс GA4» не зовем (решение 802)
}

/** Найденные Вебмастером фатальные и критические проблемы: «данные свежие» не значит, что с сайтом все в порядке. */
export function foundProblems(s: Pick<HealthSource, "items">): string {
  return (s.items ?? [])
    .filter((i) => (i.key === "problems_fatal" || i.key === "problems_critical") && (i.value ?? 0) > 0)
    .map((i) => `${i.label}: ${i.value}`)
    .join(" · ");
}

/** «Нет данных», за которым стоит неполадка или шаг человека: сайт не открылся, его нет в поиске, проверен другой адрес. */
const TROUBLE_REASONS = new Set(["site_unreachable", "wm_not_indexed", "other_site"]);

/** Строка, на которую надо посмотреть: сбой, старые числа, найденная проблема, статьи не в поиске или шаг человека. Google подключают по желанию. */
export function needsLook(s: HealthSource): boolean {
  if (s.status === "error" || s.status === "action_required" || s.status === "stale" || foundProblems(s)) return true;
  if (s.items.some((i) => i.key === "articles_not_in_search_14d" && (i.value ?? 0) > 0)) return true;
  if (TROUBLE_REASONS.has(s.reason ?? "")) return true;
  // проверка сайта прошла, но счетчик в коде не тот или не подтвержден: числам Метрики верить рано
  if (s.items.some((i) => i.key === "metrika_in_code" && /другой счетчик|не подтверждена/.test(i.text ?? ""))) return true;
  return needsConnectLink(s) && s.reason !== "google_not_connected";
}

const nf = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

/** Значение показателя. Нет данных = «нет данных», не 0. */
export function itemValue(i: HealthItem): string {
  if (i.value !== null) return i.unit ? `${nf.format(i.value)} ${i.unit}` : nf.format(i.value);
  if (i.text) return i.text;
  return "нет данных";
}

export function periodText(p: HealthSource["period"]): string | null {
  if (!p) return null;
  const f = (iso: string) => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Europe/Moscow" });
  };
  const a = f(p.from);
  const b = f(p.to);
  return a && b ? `за период ${a} - ${b}` : null;
}
