// Тексты и правила экрана «Ждет решения» (Issue #621, решение 150). Без React и без сети.
import { FORMAT_REASON_OTHER, formatReasonTexts } from "../repoAccess";
import { ApiRequestError, type AdminAttention, type AdminAttentionArticle, type AdminAttentionPublication, type AttentionChannel, type BlogFileKind } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";
import { REAUTH_TEXT } from "./totpModel";

export const CHANNEL_LABEL: Record<AttentionChannel, string> = {
  site: "Сайт",
  tg: "Telegram",
  max: "MAX",
  vk: "ВКонтакте",
  threads: "Threads",
  ok: "Одноклассники",
  dzen: "Дзен",
};

export const PUBLICATION_STATUS: Record<AdminAttentionPublication["status"], { label: string; tone: "warn" | "crit" }> = {
  unknown: { label: "Неясно, вышла ли", tone: "warn" },
  failed: { label: "Не вышла", tone: "crit" },
  awaiting: { label: "Ждет слияния изменения на сайте", tone: "warn" },
};

/** Тильда ведет `awaiting` без PR: строка ждет открытия публичной страницы (решение 813), причина кодом `tilda_page_*`. */
export const TILDA_PAGE_REASON: Record<string, string> = {
  tilda_page_wait: "страница статьи в блоге Тильды еще не открывается",
  tilda_page_mismatch: "страница открывается, но заголовок или начало текста не совпали с нашей статьей",
  tilda_page_not_live_6h: "страница не открылась за 6 часов: проверьте запись в потоке Тильды",
  tilda_page_not_live_48h: "страница не открылась за 48 часов: запись в потоке есть, повторный импорт не запускается",
};

export const isTildaWait = (p: Pick<AdminAttentionPublication, "status" | "reason">): boolean =>
  (p.status === "awaiting" || p.status === "failed") && p.reason.startsWith("tilda_page");

/** Блог на поддомене (Issue #620): `awaiting` без PR, строка ждет страницу, которую кладет доставка блогов. */
export const BLOG_PAGE_REASON: Record<string, string> = {
  blog_export: "страница статьи в блоге на поддомене еще не открывается",
  blog_page_mismatch: "страница открывается, но заголовок или начало текста не совпали с нашей статьей",
  blog_not_live_48h: "страница не открылась за 48 часов: проверьте доставку блогов",
  blog_mismatch_48h: "за 48 часов страница открылась, но заголовок или начало текста не совпали с нашей статьей: проверьте ее",
  blog_target_gone: "блог выключен, не подтвержден или сменил имя: страница не выйдет, решите судьбу статьи",
};

/** Коды причин публикатора (app/echo_api/publishing/publisher.py) словами (Issue #905). Свободный текст ошибки показываем как есть. */
export const REASON_TEXT: Record<string, string> = {
  stale_publishing: "запуск публикации оборвался: неизвестно, вышла ли статья",
  published_without_url: "площадка ответила успехом, но не дала адрес записи",
  published_without_awaiting: "неясно, создан ли запрос на изменение сайта",
  article_page_not_ok: "страница статьи на сайте пока не открывается",
  article_page_not_ok_24_checks: "страница статьи на сайте не открылась за 24 проверки",
  media_unresolved: "не подобрались картинки статьи",
  awaiting_merge: "запрос на изменение сайта клиента ждет слияния",
  awaiting_no_access_7d: "7 дней нет доступа к репозиторию сайта, проверить слияние нечем",
  auto_merge_failed: "автоматическое слияние не удалось",
  pr_closed_unmerged: "запрос на изменение сайта закрыт без слияния",
  pr_open_7d: "запрос на изменение сайта клиента ждет слияния 7 дней",
  pr_open_14d: "запрос на изменение сайта клиента не слит за 14 дней",
  pr_files_foreign: "изменение на сайте слито, и в нем кроме статьи есть другие файлы: проверьте, что слито",
  pr_files_foreign_7d: "изменение на сайте слито, и в нем кроме статьи есть другие файлы: за 7 дней никто не решил, слежение остановлено, проверьте, что слито",
  merged_held_48h: "изменение слито с правкой владельца сайта, блог 48 часов не выпускает файл: решите в «Ждет решения» (файлы блога)",
  merged_held_rejected: "изменение слито с правкой владельца сайта, ее не выпустили: статьи на сайте нет, решите судьбу публикации",
  merged_not_live_48h: "изменение слито, но страница не открылась за 48 часов",
  merged_not_live_7d: "изменение слито, но страница не открылась за 7 дней",
  restore_awaiting: "после восстановления из копии: запрос на изменение ждет слияния",
  restore_found: "после восстановления из копии: статья найдена на площадке",
  awaiting_no_access: "нет доступа к репозиторию сайта, проверить слияние пока нечем",
  merged_held: "изменение слито, статья придержана",
  merged_waiting_live: "изменение слито, ждем, пока страница откроется",
  target_changed_since_attempt: "после прошлой попытки сменилось место публикации: где статья, надо проверить самим",
  not_found_again_after_auto_retry: "статьи нет на площадке и после автоматического повтора",
  "restore_window: no_adapter": "база восстановлена из копии, а сверить самим нечем, площадка не подключена: проверьте, вышла ли публикация",
  "restore_window: manual": "база восстановлена из копии: проверьте, не выложил ли клиент материал сам",
  reconcile_bad_outcome: "сверка с площадкой вернула непонятный ответ",
  price_changed: "в брифе сменились цены, а в тексте прежние: нужна новая версия. Если цена в тексте верна, повторите",
  price_changed_pr: "в брифе сменились цены, а в запросе на изменение сайта прежние: сами его не сольем, попросите владельца сайта закрыть",
  // отметка человека (publishing/content.py)
  "human:published": "отмечено человеком: вышла",
  "human:not_published": "отмечено человеком: не вышла",
  "human:failed": "отмечено человеком: не выйдет",
  "human:retry": "человек запустил повтор",
  "human:manual": "клиент ставит статью сам",
  "human:manual_released": "ручная публикация отменена",
  "human:manual_taken": "статью забрали на ручную публикацию",
  "human:published_undone": "отметку «вышла» отменили: проверьте, где статья",
  "human:manual_undone": "отметку «вышла» отменили",
};

/** Приставки причин публикатора «что_не_вышло: подробности». */
const REASON_PREFIX: Record<string, string> = {
  reconcile_failing: "сверить с площадкой не удается",
  reconcile_first: "сверка перед повтором",
  reconcile_first_failing: "сверка перед повтором не удалась",
  restore_reconcile: "сверка после восстановления из копии",
  restore_window: "после восстановления из копии",
  dead_link: "статья ждет: на сайте нет страницы, на которую она ссылается",
  dead_link_stop: "статья 7 дней ждала страницу сайта, на которую ссылается, исправьте ссылку или верните страницу и повторите",
  follow_failing: "проверить запрос на изменение сайта не удается",
  ambiguous: "на площадке нашлось несколько похожих записей",
};
/** Имена классов ошибок площадки (publishing/base.py): человеку они ничего не говорят. */
const ERROR_CLASS = /\b(?:PublishError|NotSent|NotSentFree|Rejected|Unknown|UnknownNeedsHuman|AccessProblem|ReconcileError|ReconcileTooEarly)(?::\s*|$)/g;

/** Незнакомый код и голое имя ошибки строкой не показываем: они остаются в подсказке. */
export function reasonText(reason: string): string {
  const text = reason.replace(ERROR_CLASS, "").trim();
  const known = REASON_TEXT[text];
  if (known) return known;
  const [, head, rest] = /^([a-z]+(?:_[a-z]+)*):\s*(.*)$/.exec(text) ?? [];
  const prefix = head ? REASON_PREFIX[head] : undefined;
  if (prefix) return rest ? `${prefix}: ${reasonText(rest)}` : prefix;
  // коды со строчными буквами и имена ошибок вида ReadTimeout, KeyError
  if (!text || /^(?:[a-z0-9_]+|(?:[A-Z][a-z0-9]*){2,}|[A-Z][A-Za-z]*(?:Error|Exception))$/.test(text)) return "причина не расшифрована";
  return text.replace(/^telegram: /, "Telegram: ");
}

/** Причины, при которых изменение на сайте уже слито (publisher.py): «ждет слияния» про них было бы неправдой. */
const MERGED_WAIT = new Set(["pr_files_foreign", "merged_not_live_48h", "merged_held", "merged_held_48h", "merged_waiting_live"]);

/** Метка и причина строки: у строк Тильды и блога на поддомене не ожидание слияния, а ожидание страницы. */
export function publicationStatusView(p: Pick<AdminAttentionPublication, "status" | "reason">): { label: string; tone: "warn" | "crit"; reason: string } {
  if (isTildaWait(p)) {
    const reason = TILDA_PAGE_REASON[p.reason] ?? p.reason;
    return p.status === "failed" ? { label: "Не вышла: страница Тильды не открылась", tone: "crit", reason } : { label: "Ждет страницы Тильды", tone: "warn", reason };
  }
  const blog = p.status === "awaiting" ? BLOG_PAGE_REASON[p.reason] : undefined;
  if (blog) return { label: "Ждет страницы блога", tone: "warn", reason: blog };
  if (p.status === "awaiting" && MERGED_WAIT.has(p.reason)) return { label: "Изменение слито, ждет проверки", tone: "warn", reason: reasonText(p.reason) };
  return { ...PUBLICATION_STATUS[p.status], reason: p.reason && reasonText(p.reason) };
}

export const ARTICLE_STATUS: Record<AdminAttentionArticle["status"], { label: string; tone: "warn" | "crit" }> = {
  revision_requested: { label: "Просит правки", tone: "warn" },
  rejected: { label: "Отказ", tone: "crit" },
};

export const CONFIRM_NOT_PUBLISHED = "Я проверил площадку: статьи там нет. Повтор создаст пост";
export const CONFIRM_RETRY = "Прошлая попытка могла выйти. Я проверил площадку: поста нет";
export const PII_NOTE = "В комментарии есть личные данные, которые не удалось заменить метками: автору он не выгрузится";

/** Адрес для ссылки: только https, иначе null (ничего подозрительного в href не попадает). */
export function safeHttpsUrl(v: string | null | undefined): string | null {
  if (!v) return null;
  try {
    const u = new URL(v.trim());
    return u.protocol === "https:" && u.hostname ? u.toString() : null;
  } catch {
    return null;
  }
}

export function attentionErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "reauth_required":
        return REAUTH_TEXT;
      case "section_closed":
        return "Раздел «Клиенты» вам не открыт.";
      case "not_found":
        return "Такой публикации нет. Обновите список.";
      case "not_waiting":
        return "Публикацию уже решили: обновите список.";
      case "bad_outcome":
        return "Такого решения для этой публикации нет.";
      case "confirm_required":
        return "Нужно подтверждение: отметьте, что проверили площадку.";
      case "autopost_off":
        return "Анонсы в этом канале выключены: клиент включает их в «Подключениях», после этого повторите решение.";
      case "invalid_url":
        return "Адрес: полный, с https://, без логина, до 400 знаков, без # и utm_ (адрес сайта станет ссылкой в анонсах).";
      case "foreign_host":
        return "Адрес не на сайте клиента и не на площадке этого канала.";
      case "not_material":
        return "Нужна ссылка на саму публикацию в Дзене (статью, пост или видео), а не на канал или главную страницу.";
      case "super_admin_only":
        return "Правки для автора выгружает только владелец платформы (суперадмин).";
      case "service_hold":
        return "У клиента остановлены процессы по заявке на удаление данных: выгрузка недоступна.";
    }
  }
  return aiKeyErrorText(e);
}

/** Файлы блога, которые держит выкладка (решение 895, часть 5в): что изменилось и что даст одобрение. */
export const BLOG_FILE_KIND: Record<BlogFileKind, { label: string; tone: "warn" | "crit"; approve: string }> = {
  new: { label: "Новая статья", tone: "warn", approve: "статья выйдет на сайт" },
  edit: { label: "Правка", tone: "warn", approve: "правка выйдет на сайт" },
  delete: { label: "Удаление", tone: "crit", approve: "статья пропадет с сайта" },
};

export const BLOG_FILES_NOTE =
  "Эти изменения внес кто-то мимо сервиса, без вашего решения они на сайт не выйдут. Прочитайте текст и решите. Выпущенное выйдет в течение 15 минут.";
/** Сам текст статьи вместо истории правок: сервер отдает только адрес истории вида .../commits/main/blog/<имя>.md. */
export const blogTextUrl = (history: string | null) => history && history.replace("/commits/main/", "/blob/main/");
export const CONFIRM_BLOG_APPROVE = "Текст прочитан, его можно выпустить";
export const CONFIRM_BLOG_DELETE = "Статью удалили намеренно, ее можно убрать с сайта";
export const NO_HISTORY_NOTE = "Ссылки на текст нет: хранилище статей клиента отключено";
export const CONFIRM_BLOG_REJECT = "На сайт это не выйдет, и спрашивать больше не будем. Если текст поправят, он появится здесь снова.";

export const OLD_PRICES_NOTE =
  "Клиент сменил цены в брифе, а на сайте статья с прежними. Сами мы текст на сайте не меняем: поправьте цену на странице или попросите об этом клиента.";
export const CONFIRM_OLD_PRICES = "Я открыл страницу: цены на ней верны";

export function oldPricesErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && e.code === "not_waiting") return "Эту статью уже проверили: обновите список.";
  if (e instanceof ApiRequestError && e.code === "prices_changed") return "Цены в брифе снова сменились. Обновите список и сверьте страницу заново.";
  return attentionErrorText(e);
}

export function blogFileErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "not_found":
        return "Такого файла в очереди нет. Обновите список.";
      case "not_waiting":
        return "По файлу уже решили: обновите список.";
      case "bad_outcome":
        return "Такого решения для файла нет.";
      case "confirm_required":
        return "Нужно подтверждение: отметьте, что прочитали текст в репозитории.";
    }
  }
  return attentionErrorText(e);
}

/** Сколько строк ждут решения. cut: список сервера обрезан пределом, точного числа нет. */
export function attentionCount({ publications, articles, files, formats, exhausted = [], old_prices = [], limit }: AdminAttention): { count: number; cut: boolean } {
  const lists = [publications, articles, files, formats, exhausted, old_prices];
  return { count: lists.reduce((n, rows) => n + rows.length, 0), cut: lists.some((rows) => rows.length >= limit) };
}

/** Почему формат статей ждет команду (Issue #1020): причины предложения одной фразой. */
export function formatRequestText(reasons: string[]): string {
  if (reasons.includes("format_unfit")) return "Подтвержденный формат не подходит к адресу сайта: составьте его заново.";
  // поля, которые мы не заполняем, клиенту не называем; прочее, чему нет слов, последним
  const own = reasons.includes("unfilled_keys") ? ["в статьях есть поля, которые мы не заполняем"] : [];
  const texts = formatReasonTexts(reasons.filter((r) => r !== "unfilled_keys"));
  const text = [...own, ...texts.filter((t) => t !== FORMAT_REASON_OTHER), ...(texts.includes(FORMAT_REASON_OTHER) || !reasons.length ? [FORMAT_REASON_OTHER] : [])].join("; ");
  return text[0].toUpperCase() + text.slice(1) + ".";
}
