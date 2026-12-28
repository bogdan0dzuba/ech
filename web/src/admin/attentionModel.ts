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
  awaiting: { label: "Ждет слияния PR", tone: "warn" },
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

/** Метка и причина строки: у строк Тильды и блога на поддомене не «Ждет слияния PR», а ожидание страницы. */
export function publicationStatusView(p: Pick<AdminAttentionPublication, "status" | "reason">): { label: string; tone: "warn" | "crit"; reason: string } {
  if (isTildaWait(p)) {
    const reason = TILDA_PAGE_REASON[p.reason] ?? p.reason;
    return p.status === "failed" ? { label: "Не вышла: страница Тильды не открылась", tone: "crit", reason } : { label: "Ждет страницы Тильды", tone: "warn", reason };
  }
  const blog = p.status === "awaiting" ? BLOG_PAGE_REASON[p.reason] : undefined;
  if (blog) return { label: "Ждет страницы блога", tone: "warn", reason: blog };
  return { ...PUBLICATION_STATUS[p.status], reason: p.reason };
}

export const ARTICLE_STATUS: Record<AdminAttentionArticle["status"], { label: string; tone: "warn" | "crit" }> = {
  revision_requested: { label: "Просит правки", tone: "warn" },
  rejected: { label: "Отказ", tone: "crit" },
};

export const CONFIRM_NOT_PUBLISHED = "Я проверил площадку: статьи там нет. Повтор создаст пост";
export const CONFIRM_RETRY = "Прошлая попытка могла выйти. Я проверил площадку: поста нет";
export const PII_NOTE = "В комментарии найдены персональные данные: автору он не выгрузится";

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
export function attentionCount({ publications, articles, files, formats, exhausted = [], limit }: AdminAttention): { count: number; cut: boolean } {
  const lists = [publications, articles, files, formats, exhausted];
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
