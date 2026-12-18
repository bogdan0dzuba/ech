import type { BlogPlace, Engine, Site, SiteProbe } from "./api/types";
import { ENGINE_LABEL } from "./guides";
import { hostOf, probeIsFor } from "./wizard";

/**
 * Где выходят статьи (решение 768): сначала спрашиваем клиента, потом показываем шаги по ответу. Поддомен по умолчанию
 * не предлагаем: blog.<домен> появляется, только если клиент сам его выбрал или ответил «блога нет».
 */

/** Подсказка ответа по последней пробе сайта: клиент подтверждает ее одним нажатием, сама она ничего не сохраняет. */
export interface PlaceHint {
  place: BlogPlace;
  /** Адрес раздела (у path) или найденного блога на поддомене (у subdomain); у none null. */
  url: string | null;
}

const bare = (h: string) => h.replace(/^www\./, "");

/**
 * Подсказка по пробе (Issue #496, поле blog): раздел на самом сайте = path, блог на поддомене этого домена = subdomain
 * (только как сведение: там уже чей-то сайт), «проверено, признаков нет» = none. Проба не этого сайта, сбой, нет данных: null.
 */
export function placeHint(probe: SiteProbe | null, siteUrl: string | null | undefined): PlaceHint | null {
  if (!siteUrl || !probe || !probeIsFor(probe, siteUrl) || probe.status !== "ok" || !probe.blog) return null;
  const b = probe.blog;
  if (b.status === "none") return { place: "none", url: null };
  if (b.status !== "found" && b.status !== "subdomain_found") return null;
  if (!b.url) return null;
  let u: URL;
  try {
    u = new URL(b.url);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") return null;
  const site = bare(hostOf(siteUrl));
  const host = bare(u.hostname.toLowerCase());
  if (host === site) {
    const path = u.pathname.replace(/\/+$/, "");
    return path ? { place: "path", url: `https://${hostOf(siteUrl)}${path}/` } : null;
  }
  if (host.endsWith("." + site)) return { place: "subdomain", url: `https://${host}/` };
  return null;
}

/** Адрес раздела для поля ввода: сохраненный, затем подсказка пробы; иначе пусто (пример показывает placeholder). */
export function initialPathUrl(site: Site | null, hint: PlaceHint | null): string {
  if (site?.blog_place === "path" && site.blog_url) return site.blog_url;
  if (hint?.place === "path" && hint.url) return hint.url;
  return "";
}

/** Пример адреса раздела и поддомена с доменом клиента: lida-ai.ru/blog/ и blog.lida-ai.ru. */
export function placeExamples(siteUrl: string | null | undefined): { path: string; subdomain: string } {
  const host = siteUrl ? bare(hostOf(siteUrl)) : "";
  return host ? { path: `${host}/blog/`, subdomain: `blog.${host}` } : { path: "ваш-сайт.ru/blog/", subdomain: "blog.ваш-сайт.ru" };
}

/** Короткий итог ответа для строки «Статьи выходят: …». */
export function placeSummary(site: Site | null): string | null {
  switch (site?.blog_place) {
    case "path":
      return site.blog_url ? `в разделе вашего сайта ${site.blog_url}` : "в разделе вашего сайта";
    case "subdomain":
      return "в блоге на поддомене вашего домена";
    case "none":
      return "блога на сайте нет: блог на поддомене ведем мы";
    default:
      return null;
  }
}

/**
 * Что делать дальше по ответу (вид шага «Как будут выходить статьи»): ask = ответа нет, только вопрос; repo = раздел сайта
 * из репозитория GitHub (запрос на слияние, решение 131); manual = раздел сайта, куда сами класть статьи мы пока не умеем
 * (публикует клиент, решение 94: адрес вводит человек, сервер сверяет домен, страницу не открывает); blog = блог на поддомене, который ведем мы (subdomain или none).
 */
export type PlaceFlow = "ask" | "repo" | "manual" | "blog";

export function placeFlow(engine: Engine | null | undefined, place: BlogPlace | null | undefined, repoKept = false): PlaceFlow {
  // доступ к репозиторию сохранен: публикатор шлет PR при любом движке (решение 131), поэтому шаг ведет по нему, а не
  // по движку; иначе клиент ставил бы руками статью, которая уже пришла запросом на слияние (решение 768)
  const repo = engine === "static" || repoKept;
  if (place === "path") return repo ? "repo" : "manual";
  if (place === "subdomain" || place === "none") return "blog";
  // сайт из репозитория без ответа: путь статей через репозиторий (решение 131), раздел подскажет задание для ИИ
  return repo ? "repo" : "ask";
}

/**
 * Задание для ИИ, когда статьи выходят в разделе сайта, а класть их туда сами мы не умеем (движок без канала): ИИ или
 * помощник размещает утвержденную статью в разделе и возвращает адрес в кабинет. Секретов и доступов в задании нет.
 */
export function sectionAiTask(blogUrl: string, engineLabel: string | null): string {
  const base = blogUrl.replace(/\/+$/, "") + "/";
  // «Другое» и «Не знаю» о сайте ничего не говорят: движок называем, только если он известен
  if (engineLabel === ENGINE_LABEL.other || engineLabel === ENGINE_LABEL.unknown) engineLabel = null;
  return [
    `Задание: помочь Echo AI публиковать статьи в разделе ${base} сайта${engineLabel ? ` (по нашим данным: ${engineLabel})` : ""}`,
    "",
    "Цель. Echo AI готовит статьи, владелец утверждает их в кабинете Echo AI. Сами класть статьи в раздел сайта Echo AI пока не умеет: каждую утвержденную статью размещает владелец или ты, а Echo AI сверяет, что адрес страницы на этом сайте (саму страницу Echo AI не открывает).",
    "",
    "Что известно. Владелец указал раздел " + base + ". Адрес раздела и движок сайта мы взяли из ответа владельца и автоматической проверки, они могут быть неточными. Как устроен сайт, где лежат страницы раздела и как их добавлять, выясни сам по сайту и по тому доступу, который у тебя уже есть.",
    "Паролей и доступов к сайту в этом задании нет и Echo AI их не просит.",
    "",
    "Что сделать:",
    `1. Проверь, что раздел ${base} существует и как в нем устроены страницы (адреса, оформление, мета-теги). Если раздела или его адреса на самом деле другие, скажи, какие.`,
    "2. Для каждой утвержденной статьи (в кабинете Echo AI: статья, блок «Публикация статьи») возьми заголовок, описание и текст и опубликуй страницу в этом разделе так, как принято на этом сайте.",
    "3. Вставь адрес опубликованной страницы в кабинет Echo AI (тот же блок «Публикация статьи»). Echo AI сверит, что адрес на этом сайте, и отметит статью вышедшей. Страницу Echo AI не открывает, поэтому адрес должен быть точным.",
    "",
    "Нельзя: менять факты, цены и обещания в тексте; закрывать страницу от поиска (noindex); ставить страницу вне раздела.",
    "",
    "Отчет: где на самом деле находится блог и как устроен сайт (если отличается от сказанного выше), адрес опубликованной страницы, что не получилось.",
  ].join("\n");
}

/**
 * Чем у этого сайта выходят статьи: доступом WordPress, запросами на слияние в репозиторий сайта (static, решение 131) или
 * без доступа в сайт (blog: ответ клиента «где выходят статьи», решение 768, затем блог на поддомене или раздел, где публикует
 * сам клиент). Сайт из репозитория, где клиент выбрал поддомен или «блога нет», идет как blog. repoKept (site.repo_kept):
 * доступ к репозиторию сохранен при другом движке (движок сменили, проба не узнала генератор): идет как repo, как у публикатора.
 */
export type PublishKind = "wordpress" | "repo" | "blog";
export const publishKind = (engine: string | null | undefined, place?: BlogPlace | null, repoKept = false): PublishKind =>
  engine === "wordpress" ? "wordpress" : (engine === "static" || repoKept) && place !== "subdomain" && place !== "none" ? "repo" : "blog";
