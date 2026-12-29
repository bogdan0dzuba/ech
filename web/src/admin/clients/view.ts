// Подписи и правила показа раздела «Клиенты» (админка, 18.12.2026). Без React и сети.
// Решает всегда сервер: здесь слова для админа. Нет данных = «нет данных», а не ноль и не «все хорошо».
import type { AdminClient, AdminClientCard, ClientLoginMethod, ClientSourceDetail, OwnerState, ClientSourceKey, ClientSourceState, ClientStage } from "../../api/types";
import { setupLine } from "../../siteSetup";
import type { Tone } from "../../ui/kit";
import { decodeHost } from "../../domain";

/** Этапы подключения. «Приглашен» этапом клиента не является: приглашение живет до регистрации (блок приглашений). */
export const STAGE: Record<ClientStage, { label: string; hint: string }> = {
  registered: { label: "Зарегистрирован", hint: "Вошел в кабинет, сайт еще не добавил" },
  site_added: { label: "Добавил сайт", hint: "Сайт указан, ничего не подключено" },
  connecting: { label: "Подключает аналитику", hint: "Подключение начато: не выбраны счетчик или сайт в Вебмастере, не подтверждены права на сайт или доступ требует действия" },
  analytics_connected: { label: "Аналитика подключена", hint: "Метрика и Вебмастер выбраны: клиент готов к сбору чисел; публикация статей готовится отдельно" },
};
/** Готовность подключений: аналитика и подключенный либо ручной канал, сервер дает поле ready. */
export const READY_LABEL = "Подключения готовы";
/** Этап это готовность аналитики (решение 926): публикация статей своей строкой и своим следующим действием. */
export const STAGES: ClientStage[] = ["registered", "site_added", "connecting", "analytics_connected"];

export const SOURCE: Record<ClientSourceKey, { label: string; short: string; optional?: boolean }> = {
  metrika: { label: "Яндекс Метрика", short: "Метрика" },
  webmaster: { label: "Яндекс Вебмастер", short: "Вебмастер" },
  gsc: { label: "Google Search Console", short: "Google Search Console", optional: true },
  ga4: { label: "Google Analytics 4", short: "Google Analytics 4", optional: true },
};
export const SOURCE_KEYS: ClientSourceKey[] = ["metrika", "webmaster", "gsc", "ga4"];

/**
 * Состояния источника (решение 946). mark: значок рядом с названием, чтобы состояние читалось не только цветом.
 * Нулевые показатели и короткая история не ошибка: «визитов нет» нейтрально, красный только там, где нужно действие.
 */
export const STATE: Record<ClientSourceState, { label: string; tone?: Tone; mark: string }> = {
  ok: { label: "Данные поступают", tone: "ok", mark: "✓" },
  stale: { label: "Данные давние", tone: "warn", mark: "~" },
  waiting: { label: "Подключено, данные ожидаются", mark: "…" },
  no_visits: { label: "Подключено, визитов за период нет", mark: "○" },
  todo: { label: "Клиент не выбрал", tone: "warn", mark: "?" },
  reauth: { label: "Нужно заново разрешить доступ", tone: "crit", mark: "↻" },
  problem: { label: "Нужно действие клиента", tone: "crit", mark: "!" },
  error: { label: "Техническая ошибка", tone: "crit", mark: "×" },
  off: { label: "Не подключено", mark: "–" },
  paused: { label: "Сбор остановлен", mark: "‖" },
};

/**
 * Вид значка с учетом источника. Необязательные GSC и GA4 (решение 802) не красные никогда: сбой желтый, «не выбран» и
 * «не подключен» нейтральные (это выбор клиента, не неисправность). Google без чисел и дат для админа (решение 110): у него
 * «данные поступают» звучит как «подключено и выбрано».
 */
export function sourceLook(source: ClientSourceKey, state: ClientSourceState, d?: Pick<ClientSourceDetail, "grace"> & { reason?: string | null }): { label: string; tone?: Tone; mark: string } {
  // числа были, а теперь Яндекс отвечает, что сайта нет в поиске: это не наша ошибка (№1206, замечание 50)
  if (state === "error" && d?.reason === "wm_not_indexed") return { label: "Сайта нет в поиске Яндекса", tone: d.grace ? "warn" : "crit", mark: "!" };
  // разовая техническая ошибка при недавних числах (приемка PR 946, Н3): желтая, сбор повторится сам
  const s = state === "error" && d?.grace && !SOURCE[source].optional ? { label: "Разовый сбой сбора", tone: "warn" as Tone, mark: "×" } : STATE[state];
  if (!SOURCE[source].optional) return s;
  if (state === "ok") return { ...s, label: "Подключено и выбрано" };
  if (state === "todo") return { label: "Не выбрано (необязательно)", mark: "–" };
  if (state === "off") return { ...s, label: "Не подключено (необязательно)" };
  if (s.tone === "crit") return { ...s, tone: "warn" };
  return s;
}

/** Что делать по источнику: одна фраза для админа. Решает сервер (состояние и причина), здесь только слова. */
export function sourceAdvice(source: ClientSourceKey, state: ClientSourceState, d: Pick<ClientSourceDetail, "reason" | "fresh_visits" | "grace">): string {
  const optional = SOURCE[source].optional === true;
  const google = source === "gsc" || source === "ga4";
  const service = google ? "Google" : "Яндекс";
  const tail = optional ? " Источник необязательный: работу не останавливает." : "";
  switch (state) {
    case "ok":
      return google ? "Ничего. Числа и даты Google видит только сам клиент." : "Ничего делать не нужно.";
    case "stale":
      return "Разобраться нам: подключение живо, а сбор давно не писал данные.";
    case "waiting":
      if (d.reason === "wm_not_loaded") return "Ничего: Яндекс еще собирает данные по сайту, так бывает, если он недавно добавлен в Вебмастер.";
      if (d.reason === "wm_not_indexed") return "У нового сайта подождать. Если сайт работает давно, попросить клиента проверить, не закрыт ли он от поиска.";
      return "Ничего: сбор идет раз в сутки, первые данные появятся после ближайшего сбора. Если их нет больше суток, откройте карточку.";
    case "no_visits":
      if (d.fresh_visits === true) return "Ничего: визиты за последние дни есть, в числа для анализа они попадут через несколько дней (анализ заканчивается за 3 дня до сегодня).";
      if (d.fresh_visits === false) return "Попросить клиента проверить, что счетчик стоит на всех страницах сайта и визиты видны в Метрике. Если счетчик поставлен только что, подождать.";
      return "Если счетчик поставлен недавно, подождать: анализ заканчивается за 3 дня до сегодня. Иначе попросить клиента проверить, что счетчик стоит на сайте.";
    case "todo":
      if (optional) return "Ничего: ресурс не выбран, это выбор клиента, а не ошибка.";
      return source === "metrika" ? "Клиенту выбрать счетчик Метрики в «Подключениях»." : "Клиенту выбрать сайт Вебмастера в «Подключениях».";
    case "reauth":
      return `Клиенту открыть «Подключения», подключить ${service} заново и разрешить доступ.${tail}`;
    case "problem":
      if (d.reason === "verification_needed" || d.reason === "verification_failed") return "Клиенту подтвердить права на сайт в Вебмастере (кнопка в «Подключениях»).";
      if (d.reason === "host_mismatch") return "Клиенту выбрать в Вебмастере сайт с адресом своего сайта.";
      if (d.reason === "host_not_found" || d.reason === "not_found") return `Клиенту проверить, что ${source === "metrika" ? "счетчик" : "сайт"} существует, и выбрать заново в «Подключениях».${tail}`;
      return `Клиенту открыть «Подключения» и выполнить шаг, который там предложен.${tail}`;
    case "error":
      if (d.reason === "wm_not_indexed") return "Числа были, а теперь Яндекс отвечает, что сайта нет в поиске. Проверить с клиентом, не закрыт ли сайт от поиска. Прежние числа сохранены.";
      // grace бывает только у Яндекса: у Google свежесть чисел не раскрывается (решение 110)
      if (d.grace && !google) return "Ничего пока: прежние данные получены меньше полутора суток назад, сбор повторится сам. Если сбой продлится дольше, значок станет красным.";
      return `Разобраться нам: сбой сбора или сервиса. Сбор повторится сам; если ошибка держится дольше полутора суток, смотреть журнал сервера.${tail}`;
    case "off":
      if (d.reason === "site_missing") return "Сначала клиент добавляет сайт.";
      if (optional) return d.reason === "google_scope_not_granted" ? "Ничего: это право Google клиент не выдал, работа идет без него." : "Ничего: подключается по желанию клиента.";
      return "Клиенту подключить Яндекс в «Подключениях».";
    case "paused":
      return "Ничего: сайт отключен, включить его клиент может в «Настройках».";
  }
}

/** Когда проверяли: «данные» (сбор чисел) или «доступ» (у Google только доступ, решение 110). Нет проверки: «нет данных». */
export function checkedText(d: Pick<ClientSourceDetail, "checked_at" | "checked">, fmt: (iso: string | null) => string): string {
  const what = d.checked === "access" ? "доступа" : "данных";
  return d.checked_at ? `Последняя проверка ${what}: ${fmt(d.checked_at)}` : "Последняя проверка: нет данных";
}

export const LOGIN: Record<ClientLoginMethod, string> = {
  yandex: "Яндекс ID",
  email: "Почта и одноразовый код",
  password: "Почта и пароль",
};

/** Способ входа одной строкой. Нет способов: «нет данных». */
export function loginText(methods: ClientLoginMethod[] | undefined): string {
  if (!methods || methods.length === 0) return "нет данных";
  return methods.map((m) => LOGIN[m]).join(", ");
}

export const PUBLISH: Record<string, { label: string; tone?: Tone }> = {
  connected: { label: "Канал подключен", tone: "ok" },
  manual: { label: "Публикует клиент", tone: "ok" },
  team_pending: { label: "Настраиваем мы", tone: "warn" },
  developer_pending: { label: "Ждем помощника клиента", tone: "warn" },
  action_required: { label: "Не подключена", tone: "warn" },
  error: { label: "Сбой доступа", tone: "crit" },
};
/** Нет состояния публикации (нет сайта или проверка не прочиталась) это не «не готова»: честно «нет данных». */
export const publishLabel = (state: string | null | undefined) => (state ? (PUBLISH[state] ?? { label: "Нет данных" }) : { label: "Нет данных" });

/** Что не так с источником: причина с сервера словами. Неизвестная причина показывается кодом, а не выдумкой. */
const REASON: Record<string, string> = {
  site_missing: "У клиента нет сайта",
  site_off: "Сайт отключен клиентом",
  not_connected: "Яндекс не подключен",
  google_not_connected: "Google не подключен",
  google_scope_not_granted: "Google подключен без этого права",
  counter_not_selected: "Счетчик Метрики не выбран",
  host_not_selected: "Сайт в Вебмастере не выбран",
  gsc_not_selected: "Сайт Search Console не выбран",
  ga4_not_selected: "Ресурс GA4 не выбран",
  not_collected_yet: "Сбор идет раз в сутки, первых чисел еще нет",
  not_checked_yet: "Права еще не проверялись",
  verification_needed: "Права на сайт в Вебмастере не подтверждены",
  verification_failed: "Яндекс не подтвердил права на сайт",
  verification_running: "Яндекс проверяет права на сайт",
  host_not_found: "Сайта нет в Вебмастере",
  host_mismatch: "В Вебмастере выбран сайт с другим адресом",
  yandex_error: "Яндекс не ответил",
  wm_not_loaded: "Яндекс еще собирает данные по сайту",
  wm_not_indexed: "Яндекс отвечает, что сайта нет в поиске",
  yandex_unavailable: "Яндекс не ответил при сборе",
  sitemap_send_failed: "Яндекс не принял карту сайта",
  diagnostics_not_checked: "Яндекс еще не проверил сайт",
  diagnostics_partial: "Яндекс проверил сайт не полностью, проблем пока не нашел",
  token_rejected: "Яндекс отклонил доступ, нужно подключить заново",
  refresh_rejected: "Доступ к Яндексу истек, нужно подключить заново",
  no_refresh_token: "Яндекс не выдал право на продление доступа",
  scopes_missing: "Выданы не все права",
  api_rejected: "Яндекс отклонил запрос",
  rate_limited: "Слишком частые запросы к сервису",
  timeout: "Сбор не уложился в срок",
  forbidden: "Доступ к данным запрещен",
  not_found: "Данных по этому объекту нет",
  unavailable: "Сервис не ответил",
  no_rows: "Сервис не вернул данных за период",
  metrika_no_visits: "Метрика проверена: визитов за период анализа нет",
  unknown: "Подключение требует действия",
  quota_exceeded: "Исчерпан лимит запросов к сервису",
  scope_missing: "Не выдано нужное право",
  app_unavailable: "Приложение сервиса недоступно",
  google_unknown: "Подключение Google требует действия",
  google_token_rejected: "Google отклонил доступ, нужно подключить заново",
  google_no_refresh_token: "Google не выдал право на продление доступа",
  google_api_rejected: "Google отклонил запрос",
  google_no_rows: "Google пока не вернул данных за период",
  google_refresh_rejected: "Доступ к Google истек, нужно подключить заново",
  google_scopes_missing: "Google выдан не полностью",
  support_hidden: "Числа Google админам не показываются",
  no_numbers: "Ответ без чисел",
  error: "Сбой сбора",
};
export const reasonText = (code: string | null | undefined): string | null => (code ? (REASON[code] ?? `Причина: ${code}`) : null);

/** Публикация: что мешает (код `fix` сервера). */
const PUBLISH_FIX: Record<string, string> = {
  no_site: "Сайта нет",
  no_access: "Доступа к сайту нет",
  place_unknown: "Клиент не ответил, где выходят статьи",
  engine_unknown: "Движок сайта не определен",
  engine_changed: "Движок сайта сменился",
  place_conflict: "Доступ спорит с ответом клиента",
  dns_pending: "Не добавлена запись в DNS",
  blog_dns: "Домен блога подтвержден, но запись домена не дает ему открыться",
  blog_address: "Домен блога подтвержден, а его адрес не готов с нашей стороны (наша запись или разрешение на сертификат)",
  repo_needs_action: "Доступ к репозиторию сайта перестал работать",
  wp_needs_attention: "Доступ к WordPress перестал работать",
  format_confirm: "Формат статей ждет подтверждения владельца кабинета",
  format_article: "На сайте нет ни одной статьи: адрес статей не проверить",
};
export const publishFixText = (code: string | null | undefined): string | null => (code ? (PUBLISH_FIX[code] ?? `Причина: ${code}`) : null);

/** Следующее действие по коду сервера: кто должен сделать и что. */
export interface NextText {
  title: string;
  hint: string;
}
export function nextActionText(action: AdminClientCard["next_action"]): NextText {
  const { code, reason, who } = action;
  const why = code.startsWith("publish_") ? publishFixText(reason) : reasonText(reason);
  switch (code) {
    case "add_site":
      return { title: "Клиент еще не добавил сайт", hint: "Напишите клиенту: сайт добавляется на первом шаге в «Подключениях». Пока его нет, остальное не начнется." };
    case "connect_yandex":
      return { title: "Яндекс не подключен", hint: "Нужен доступ к Метрике и Вебмастеру. Проект ведет сотрудник: «Подключения», «Запросить доступы», ссылку отправить клиенту. Клиент ведет сам: кнопка «Подключить Яндекс» там же." };
    case "reconnect_metrika":
    case "reconnect_webmaster":
      return { title: "Клиенту нужно заново разрешить доступ Яндекса", hint: (why ? why + ". " : "") + "В «Подключениях» нажать «Подключить Яндекс» и разрешить доступ." };
    case "tech_error_metrika":
    case "tech_error_webmaster":
      return { title: `Техническая ошибка сбора ${code.endsWith("metrika") ? "Метрики" : "Вебмастера"}`, hint: (why ? why + ". " : "") + "Это на нашей стороне: сбор повторится сам; если держится больше суток, смотреть журнал сервера." };
    case "tech_error_google":
      return { title: "Техническая ошибка сбора Google", hint: (why ? why + ". " : "") + "Google необязателен для работы. Сбор повторится сам." };
    case "visits_delayed":
      return { title: "Визиты есть, анализ их еще не включил", hint: "Метрика подключена, визиты за последние дни есть. Числа для анализа заканчиваются за 3 дня до сегодня: визиты появятся в них сами." };
    case "check_counter":
      return { title: "Метрика подключена, визитов за период нет", hint: "Это не сбой. Если счетчик поставлен недавно, подождать; иначе попросить клиента проверить, что счетчик стоит на всех страницах сайта." };
    case "fix_metrika":
      return { title: "Подключение Метрики требует действия клиента", hint: why ?? "Клиент должен открыть «Подключения» и подключить Яндекс заново." };
    case "fix_webmaster":
      return { title: "Подключение Вебмастера требует действия клиента", hint: why ?? "Клиент должен открыть «Подключения» и проверить права на сайт." };
    case "site_setup":
      return { title: setupLine(reason), hint: "Что именно сделать, написано в «Подключениях», карточка «Настройка сайта». После этого настройка продолжится сама." };
    case "setup_running":
      return { title: "Настройка сайта идет", hint: "Счетчик и права в Вебмастере проверяем сами. Делать ничего не нужно." };
    case "pick_counter":
      return { title: "Клиент не выбрал счетчик Метрики", hint: "В «Подключениях» нужно выбрать счетчик сайта. Если счетчика нет, его нужно создать в Метрике." };
    case "pick_host":
      return { title: "Клиент не выбрал сайт в Вебмастере", hint: "В «Подключениях» нужно выбрать сайт или добавить его в Вебмастер." };
    case "publish_action_required":
      if (reason === "format_confirm") return who === "team"
        ? { title: "Подтвердите формат статей", hint: "Предложение готово. Подтвердите его за клиента: «Подключения», «Подключение блога»." }
        : { title: "Клиенту нужно подтвердить формат статей", hint: "Предложение готово: владелец кабинета подтверждает его на экране «Подключение блога»." };
      if (reason === "format_article") return { title: "На сайте нужна одна статья", hint: (who === "team" ? "Попросите клиента" : "Клиенту нужно") + " опубликовать на сайте хотя бы одну статью: без нее адрес статей не проверить. Затем репозиторий изучают заново на экране «Подключение блога»." };
      if (who === "team") return { title: "Публикация статей не подключена", hint: "Выберите за клиента, как статьи будут выходить на сайт: «Подключения», «Подключение блога»." };
      return { title: "Публикация статей не подключена", hint: why ?? "Клиенту нужно выбрать, как статьи будут выходить на его сайт." };
    case "publish_developer_pending":
      return { title: "Публикацию подключает помощник клиента", hint: "Клиент передал задачу ИИ-агенту или разработчику. Если долго тихо, напишите клиенту." };
    case "publish_team_pending":
      return { title: "Публикацию настраиваем мы", hint: reason === "blog_address" && why ? why + "." : "Доступ клиент дал, остальное за Echo AI: формат статьи или подключение на сервере." };
    case "publish_unknown":
      return { title: "Состояние публикации не прочиталось", hint: "Нет данных. Откройте карточку позже или проверьте подключение блога у клиента." };
    case "publish_error":
      if (reason === "blog_dns") return { title: "Блог клиента пока не откроется", hint: why + ". Что исправить, написано на экране «Подключение блога»." };
      return { title: "Подключение блога перестало работать", hint: why ?? "Клиенту нужно обновить доступ в «Подключениях»." };
    case "wait_first_data":
      if (why && reason?.startsWith("wm_")) return { title: "Ждем данные Вебмастера", hint: `${why}. Проверяем раз в сутки.${reason === "wm_not_indexed" ? " Если сайт работает давно, проверить, не закрыт ли он от поиска." : ""}` };
      return { title: "Ждем первые данные", hint: "Сбор идет раз в сутки. Если данных нет больше суток, откройте источник ниже и посмотрите причину." };
    case "data_stale":
      return { title: "Данные давно не обновлялись", hint: "Проверьте источник ниже: подключение живо, а сбор давно не писал числа. Это на нашей стороне." };
    case "fix_google":
      return { title: "Подключение Google требует действия клиента", hint: (why ?? "Клиент должен подключить Google заново в «Подключениях».") + " Google необязателен для работы." };
    case "site_off":
      return { title: "Сайт отключен клиентом", hint: "Чинить ничего не нужно. Включить сайт клиент может в «Настройках»." };
    case "none":
      return { title: "Все в порядке", hint: "Ничего делать не нужно." };
    default:
      return { title: "Нужно разобраться", hint: `Код действия: ${code}` };
  }
}

/** Где проблема словами для списка проблем карточки. */
export function problemWhere(where: string): string {
  if (where === "publish") return "Публикация статей";
  if (where === "paused") return "Публикации на паузе";
  const src = SOURCE[where as ClientSourceKey];
  return src ? src.label + (src.optional ? " (необязательно)" : "") : where;
}

/** Домен для списка: без схемы, пути и www. Нет сайта: null. */
export function domainOf(url: string | null): string | null {
  if (!url) return null;
  const host = url.replace(/^[a-z]+:\/\//i, "").split("/")[0].toLowerCase();
  return decodeHost(host.replace(/^www\./, "")) || null;
}

/** Давность: «сегодня», «вчера», «5 дн. назад»; нет данных (нет входов) честно словами. */
export function agoText(iso: string | null | undefined, nowMs = Date.now()): string {
  if (!iso) return "нет данных";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "нет данных";
  const days = Math.floor((nowMs - t) / 86_400_000);
  if (days <= 0) return "сегодня";
  if (days === 1) return "вчера";
  return `${days} дн. назад`;
}

const MSK_PARTS = new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });

function mskParts(ms: number) {
  const p = Object.fromEntries(MSK_PARTS.formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, text: `${p.day}.${p.month}.${p.year}`, time: `${p.hour === "24" ? "00" : p.hour}:${p.minute}` };
}

/** Дата и время по Москве (решение 945): «Сегодня, 15:42», «Вчера, 11:20», «15.12.2026, 09:35». Нет данных: null. */
export function whenText(iso: string | null | undefined, nowMs = Date.now()): string | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return null;
  const at = mskParts(t);
  if (at.day === mskParts(nowMs).day) return `Сегодня, ${at.time}`;
  if (at.day === mskParts(nowMs - 86_400_000).day) return `Вчера, ${at.time}`;
  return `${at.text}, ${at.time}`;
}

/** Последняя активность в кабинете: время по Москве; не входил: «Еще не входил»; входил, но активность еще не
 * записывалась (история с 18.12.2026): «нет данных», не дата регистрации. */
export function activityText(activity: string | null | undefined, lastLogin: string | null | undefined, nowMs = Date.now()): string {
  return whenText(activity, nowMs) ?? (lastLogin ? "нет данных" : "Еще не входил");
}

/** Строка нуждается во внимании админа: сбой источника, сломанная публикация, пауза или нет почты для связи. */
export function needsAttention(c: AdminClient): boolean {
  return c.problem || c.publishing_paused !== null;
}

/** Просьба клиенту привязать почту: текст для копирования (админ связывается с ним сам, любым известным способом). */
export const ASK_EMAIL_TEXT =
  "Здравствуйте! Чтобы мы могли написать вам по работе сайта и вы могли входить без Яндекс ID, привяжите почту: откройте кабинет Echo AI, раздел «Настройки», в строке «Почта» нажмите «Привязать почту» и введите код из письма.";

/** Владелец и почта (решение 949): различаем «нет людей», «почты нет», «ждет кода», «адрес из Яндекс ID», «подтверждена». */
export const OWNER_STATE: Record<OwnerState, { label: string; hint: string; tone?: Tone }> = {
  absent: { label: "Владельца нет", hint: "В кабинете нет ни одного человека: связаться не с кем.", tone: "crit" },
  no_email: { label: "Почта не указана", hint: "Владелец есть, но почту не указал. Он может привязать ее в «Настройках» кабинета кодом из письма.", tone: "warn" },
  pending: { label: "Почта ждет подтверждения", hint: "Владелец ввел адрес в «Настройках», код из письма еще не введен. Адрес покажем после подтверждения.", tone: "warn" },
  yandex_only: { label: "Почта из Яндекс ID", hint: "Адрес отдал Яндекс ID: для связи подходит, но кодом не подтвержден и для входа не используется." },
  verified: { label: "Почта подтверждена", hint: "Адрес подтвержден кодом из письма, по нему владелец входит в кабинет." },
};

/** Состояние владельца строки или карточки; старый ответ без поля: по самой почте, «ждет кода» не выдумываем. */
export function ownerStateOf(c: { owner_state?: OwnerState; owner: { email: string | null; email_state?: Exclude<OwnerState, "absent"> } | null }): OwnerState {
  if (c.owner_state) return c.owner_state;
  if (!c.owner) return "absent";
  return c.owner.email_state ?? (c.owner.email ? "verified" : "no_email");
}

/** Кто действует на шаге хода работы (client_progress): цвет и подпись бейджа. */
export const PROGRESS_WHO: Record<"client" | "team" | "system", { label: string; tone: Tone }> = {
  client: { label: "Ждем клиента", tone: "warn" },
  team: { label: "За Echo AI", tone: "accent" },
  system: { label: "Сделает сервер", tone: "ok" },
};

/** Статусы статей и публикаций словами для строки счетчиков хода работы. */
export const ARTICLE_STATUS: Record<string, string> = {
  in_review: "ждут клиента",
  automatic: "выйдут без решения клиента",
  approved: "согласованы",
  revision_requested: "на доработке",
  rejected: "отклонены",
};
export const PUB_STATUS: Record<string, string> = {
  published: "вышли",
  awaiting: "ждут сайта клиента",
  pending: "в очереди",
  publishing: "публикуются",
  failed: "сбой",
  unknown: "итог неизвестен",
};

/** «ждут клиента 2, вышли 1»; пусто: «нет». Неизвестный статус показывается кодом, а не выдумкой. */
export function countsText(counts: Record<string, number>, names: Record<string, string>): string {
  const parts = Object.entries(counts)
    .filter(([, n]) => n > 0)
    .map(([k, n]) => `${names[k] ?? k} ${n}`);
  return parts.length ? parts.join(", ") : "нет";
}
