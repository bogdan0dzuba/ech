// Подписи и правила показа раздела «Клиенты» (админка, 18.12.2026). Без React и сети.
// Решает всегда сервер: здесь слова для админа. Нет данных = «нет данных», а не ноль и не «все хорошо».
import type { AdminClient, AdminClientCard, ClientLoginMethod, OwnerState, ClientSourceKey, ClientSourceState, ClientStage } from "../../api/types";
import type { Tone } from "../../ui/kit";

/** Этапы подключения. «Приглашен» этапом клиента не является: приглашение живет до регистрации (блок приглашений). */
export const STAGE: Record<ClientStage, { label: string; hint: string }> = {
  registered: { label: "Зарегистрирован", hint: "Вошел в кабинет, сайт еще не добавил" },
  site_added: { label: "Добавил сайт", hint: "Сайт указан, ничего не подключено" },
  connecting: { label: "Подключает аналитику", hint: "Подключение начато, счетчик или сайт в Вебмастере не выбраны" },
  analytics_connected: { label: "Аналитика подключена", hint: "Метрика и Вебмастер выбраны: клиент готов к сбору чисел; публикация статей готовится отдельно" },
};
/** «Готов к работе» (поручение владельца 18.12, п. 4): не этап, а итог двух готовностей, сервер дает поле ready. */
export const READY_LABEL = "Готов к работе";
/** Этап это готовность аналитики (решение 926): публикация статей своей строкой и своим следующим действием. */
export const STAGES: ClientStage[] = ["registered", "site_added", "connecting", "analytics_connected"];

export const SOURCE: Record<ClientSourceKey, { label: string; short: string; optional?: boolean }> = {
  metrika: { label: "Яндекс Метрика", short: "Метрика" },
  webmaster: { label: "Яндекс Вебмастер", short: "Вебмастер" },
  gsc: { label: "Google Search Console", short: "GSC", optional: true },
  ga4: { label: "Google Analytics 4", short: "GA4", optional: true },
};
export const SOURCE_KEYS: ClientSourceKey[] = ["metrika", "webmaster", "gsc", "ga4"];

/** mark: значок рядом с названием, чтобы состояние читалось не только цветом. */
export const STATE: Record<ClientSourceState, { label: string; tone?: Tone; mark: string }> = {
  ok: { label: "Данные идут", tone: "ok", mark: "✓" },
  stale: { label: "Данные давние", tone: "warn", mark: "~" },
  waiting: { label: "Ждем первые данные", mark: "…" },
  todo: { label: "Клиент не выбрал", tone: "warn", mark: "?" },
  problem: { label: "Нужно действие", tone: "crit", mark: "!" },
  off: { label: "Не подключено", mark: "–" },
};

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
  connected: { label: "Автоматически", tone: "ok" },
  manual: { label: "Клиент ставит сам", tone: "ok" },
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
  yandex_unavailable: "Яндекс не ответил при сборе",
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
  repo_needs_action: "Доступ к репозиторию сайта перестал работать",
  wp_needs_attention: "Доступ к WordPress перестал работать",
};
export const publishFixText = (code: string | null | undefined): string | null => (code ? (PUBLISH_FIX[code] ?? `Причина: ${code}`) : null);

/** Следующее действие по коду сервера: кто должен сделать и что. */
export interface NextText {
  title: string;
  hint: string;
}
export function nextActionText(action: AdminClientCard["next_action"]): NextText {
  const { code, reason } = action;
  const why = reasonText(reason) ?? publishFixText(reason);
  switch (code) {
    case "add_site":
      return { title: "Клиент еще не добавил сайт", hint: "Напишите клиенту: сайт добавляется на первом шаге в «Подключениях». Пока его нет, остальное не начнется." };
    case "connect_yandex":
      return { title: "Клиент не подключил Яндекс", hint: "Нужен вход через Яндекс ID, у которого есть доступ к Метрике и Вебмастеру: кнопка «Подключить Яндекс» в «Подключениях»." };
    case "fix_metrika":
      return { title: "Подключение Метрики требует действия клиента", hint: why ?? "Клиент должен открыть «Подключения» и подключить Яндекс заново." };
    case "fix_webmaster":
      return { title: "Подключение Вебмастера требует действия клиента", hint: why ?? "Клиент должен открыть «Подключения» и проверить права на сайт." };
    case "pick_counter":
      return { title: "Клиент не выбрал счетчик Метрики", hint: "В «Подключениях» нужно выбрать счетчик сайта. Если счетчика нет, его нужно создать в Метрике." };
    case "pick_host":
      return { title: "Клиент не выбрал сайт в Вебмастере", hint: "В «Подключениях» нужно выбрать сайт или добавить его в Вебмастер." };
    case "publish_action_required":
      return { title: "Публикация статей не подключена", hint: why ?? "Клиенту нужно выбрать, как статьи будут выходить на его сайт." };
    case "publish_developer_pending":
      return { title: "Публикацию подключает помощник клиента", hint: "Клиент передал задачу ИИ-агенту или разработчику. Если долго тихо, напишите клиенту." };
    case "publish_team_pending":
      return { title: "Публикацию настраиваем мы", hint: "Доступ клиент дал, остальное за Echo AI: формат статьи или подключение на сервере." };
    case "publish_unknown":
      return { title: "Состояние публикации не прочиталось", hint: "Нет данных. Откройте карточку позже или проверьте подключение блога у клиента." };
    case "publish_error":
      return { title: "Доступ к сайту для публикации перестал работать", hint: why ?? "Клиенту нужно обновить доступ в «Подключениях»." };
    case "wait_first_data":
      return { title: "Ждем первые данные", hint: "Сбор идет раз в сутки. Если данных нет больше суток, откройте источник ниже и посмотрите причину." };
    case "data_stale":
      return { title: "Данные давно не обновлялись", hint: "Проверьте источник ниже: подключение живо, а сбор давно не писал числа. Это на нашей стороне." };
    case "fix_google":
      return { title: "Подключение Google требует действия клиента", hint: (why ?? "Клиент должен подключить Google заново в «Подключениях».") + " Google необязателен для работы." };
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
  return SOURCE[where as ClientSourceKey]?.label ?? where;
}

/** Домен для списка: без схемы, пути и www. Нет сайта: null. */
export function domainOf(url: string | null): string | null {
  if (!url) return null;
  const host = url.replace(/^[a-z]+:\/\//i, "").split("/")[0].toLowerCase();
  return host.replace(/^www\./, "") || null;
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
