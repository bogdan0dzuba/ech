// «Обзор» (Issue #568): что сказать в шапке и какое одно действие просить у клиента. Чистые функции, каждый случай проверяется тестом.
// Правило честности: «все в порядке» только когда это известно; нет данных = «нет данных»; утвержденная статья, которой некуда выйти,
// важнее любого подключения по желанию. Блок «Нужно от вас» по решению 134 (docs/SERVICE-CABINET.md): одно действие, только когда оно нужно.
import { type NextStep, stepTitle } from "./screens/nextStep";
import type { ArticleSummary } from "./api/types";
import { type ReadinessTrack, type SetupStep, TRACK } from "./setup";
import { formatPending, needsDecision, NO_SUBDOMAIN_NOTE, noSubdomain, publishBlocked, publishBlockLink, publishBlockText, releaseStatus, serverPending } from "./ui/status";

/** Ответ сервера со списком статей: loading и failed = нет данных о статьях. */
export type ArticlesLoad = { status: "loading" } | { status: "failed" } | { status: "ready"; data: ArticleSummary[] };

export const STEP_LINKS: Partial<Record<SetupStep["id"], string>> = {
  site: "/connect?step=site",
  metrika: "/connect?step=metrika",
  webmaster: "/connect?step=webmaster",
  search_console: "/connect?step=google",
  ga4: "/connect?step=google",
  access: "/connect?step=access",
  brief: "/brief",
};

/** Утвержденные и запланированные статьи, которым выйти некуда (площадки нет или доступ не работает, Issue #574). */
export function blockedArticles(articles: ArticlesLoad): ArticleSummary[] {
  return articles.status === "ready" ? articles.data.filter((a) => publishBlocked(releaseStatus(a), a.publish_target)) : [];
}

/** Утвержденные статьи, которые ждут не клиента, а нас: формат статьи канала «репозиторий сайта» еще не подтвердила команда Echo AI. */
export function formatPendingArticles(articles: ArticlesLoad): ArticleSummary[] {
  return articles.status === "ready" ? articles.data.filter((a) => formatPending(releaseStatus(a), a.publish_target)) : [];
}

/** Утвержденные статьи, которые ждут нас: подключение блога на Тильде на сервере еще настраиваем мы (решение 813). */
export function serverPendingArticles(articles: ArticlesLoad): ArticleSummary[] {
  return articles.status === "ready" ? articles.data.filter((a) => serverPending(releaseStatus(a), a.publish_target)) : [];
}

const plural = (n: number, one: string, few: string, many: string) => {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
};

/** Одно действие для блока «Нужно от вас». */
export interface Need {
  /** Откуда действие: статьи не выходят, шаг запуска, статьи ждут решения. */
  kind: "blocked" | "step" | "review" | "next";
  title: string;
  note: string;
  /** Пусто: помеху называем, а кнопки у этого сотрудника нет (решают в другом разделе). */
  link: string;
  linkText: string;
  /** Код шага сервера у kind «next». */
  code?: string;
  /** Шаг запуска, если действие это шаг. */
  stepId?: SetupStep["id"];
  /** Шаг обязательный (не «по желанию»). */
  required?: boolean;
  /** К какой готовности относится шаг (решение 926): для всего, для аналитики или для статей. */
  track?: ReadinessTrack;
}

/**
 * То же дело, что в строке «Моих сайтов» и вверху «Подключений» (Issue #1206, замечание 16): сотруднику шаг выбирает сервер.
 * undefined: сервер не ответил или экран открыл клиент, действует порядок needFromYou. null: дело не за сотрудником, чего ждем, скажет calmText.
 */
export function needFromNext(next: NextStep): Need | null | "loading" | undefined {
  if (next.status === "off") return undefined;
  if (next.status === "loading") return "loading";
  const { action, text } = next.step;
  return next.mine ? { kind: "next", code: next.code, title: text, note: "", link: action?.to ?? "", linkText: action?.label ?? "" } : null;
}

/** Что происходит, пока от сотрудника ничего не нужно: те же слова, что в «Моих сайтах», или подробность шага (пауза выпуска). null: сервер шаг не назвал. */
export function calmText(next: NextStep): string | null {
  return next.status === "ready" && !next.mine ? `${stepTitle(next)}. ${next.step.note ?? `${next.step.text}.`}` : null;
}

/** Почему статьи не выходят, коротко: подробно и с кнопкой на странице статьи. */
function blockedNote(a: ArticleSummary, siteUrl?: string | null): string {
  const t = a.publish_target;
  if (t && noSubdomain(t, siteUrl)) return NO_SUBDOMAIN_NOTE;
  if (t?.kind === "tilda" && t.reason !== null) return publishBlockText(t); // у Тильды конфликт и «нужно внимание» значат другое (решение 813)
  if (t?.reason === "place_conflict") return t.kind === "repo" ? "Ответ «на поддомене» спорит с подключенным блогом на GitHub: отключите его или поменяйте ответ на экране «Подключение блога». До этого статьи ждут." : "Ответ «в разделе сайта» спорит с включенным блогом на поддомене: выключите блог или поменяйте ответ. До этого статьи ждут.";
  if (t?.reason === "engine_unknown" || t?.reason === "engine_changed") return "Не совпадает движок сайта и доступ: проверьте шаг «Сайт».";
  if (t?.kind === "repo") {
    return t.reason === "needs_attention"
      ? "Подключение блога не работает: проверка не прошла или оно сделано для другого адреса. Откройте «Подключение блога» и нажмите «Проверить подключение», и статьи встанут в очередь публикации."
      : "Блог не подключен. Подключите его на экране «Подключение блога», и статьи встанут в очередь публикации.";
  }
  if (t?.reason === "place_unknown") return "Блог не подключен. Откройте «Подключение блога» и нажмите главную кнопку подключения, и статьи встанут в очередь публикации.";
  if (t?.reason === "needs_attention") return "Подключение блога не работает: проверка не прошла или доступ выдан для другого адреса. Обновите доступ, и статьи встанут в очередь публикации.";
  if (t?.kind === "blog") return "Не подключен блог на поддомене: на ваш сайт мы публиковать не можем. Подключите блог, и статьи встанут в очередь публикации.";
  return "Блог не подключен. Выдайте доступ WordPress на экране «Подключение блога», и статьи встанут в очередь публикации.";
}

function blockedLinkText(t: ArticleSummary["publish_target"], siteUrl?: string | null): string {
  if (t && noSubdomain(t, siteUrl)) return "Открыть «Подключение блога»";
  if (t?.kind === "tilda" && t.reason === "needs_attention") return "Открыть «Подключение блога»";
  if (t?.reason === "place_conflict") return "Открыть «Подключение блога»";
  if (t?.reason === "engine_unknown" || t?.reason === "engine_changed") return "Открыть шаг «Сайт»";
  if (t?.kind === "repo" || t?.reason === "place_unknown") return "Открыть «Подключение блога»";
  if (t?.reason === "needs_attention") return "Открыть «Подключение блога»";
  return "Подключить блог";
}

/** Шаг публикации (доступ WordPress или блог на поддомене) отмечен «пропущено»: без него статьи не выйдут (Issue #568). */
const isSkippedPublishing = (s: SetupStep) => s.id === "access" && s.state === "skipped";

/**
 * Одно главное действие по порядку важности:
 * 1) перестали поступать числа (источник аналитики требует действия), затем не указан адрес сайта (Issue #903);
 * 2) утвержденные статьи не выходят (клиент уже сказал «да», а статьи стоят);
 * 3) нужно действие: доступ отозван или сломан (обязательные раньше); затем, пока не подключен ни один источник чисел, первый шаг аналитики
 *    (решение 926: блог, который еще не подключен, не загораживает Яндекс и Google); затем обязательный шаг статей;
 * 4) статьи ждут решения клиента;
 * 5) пропущен шаг публикации (доступ к сайту или блог): статьи не будут выходить, хотя клиент мог об этом забыть;
 * 6) обязательный шаг без данных (ответ не получен): просим открыть и проверить, не утверждаем «не сделано»;
 * 7) шаг по желанию не сделан.
 * null: от клиента ничего не нужно. Пока идут ответы (статьи, бриф, доступ или блог: pending), после известных «нужно действие»
 * и «не сделано» решения не принимаем (loading): шапка в это время пишет «Загружаем…», блок не должен ее опережать.
 */
export function needFromYou(steps: SetupStep[], articles: ArticlesLoad, pending: boolean, canDecide = true, siteUrl?: string | null): Need | null | "loading" {
  const step = (s: SetupStep | undefined): Need | null =>
    s ? { kind: "step", title: s.title, note: s.note, link: s.lead?.to ?? STEP_LINKS[s.id] ?? "/connect", linkText: s.lead?.label ?? "Открыть", stepId: s.id, required: !s.optional, track: TRACK[s.id] } : null;
  const pick = (f: (x: SetupStep) => boolean) => steps.find((x) => !x.lead?.self && f(x)); // что настройка сайта делает сама, от человека не просим
  // Числа перестали собираться или адрес сайта не указан: без этого остальное не имеет смысла (Issue #903).
  const first = step(pick((x) => (x.id === "metrika" || x.id === "webmaster") && x.state === "attention") ?? pick((x) => x.id === "site" && x.state === "todo"));
  if (first) return first;
  const blocked = blockedArticles(articles);
  if (blocked.length > 0) {
    const first = blocked[0];
    const n = blocked.length;
    return {
      kind: "blocked",
      title: `${n} ${plural(n, "готовая статья не выйдет", "готовые статьи не выйдут", "готовых статей не выйдут")}`,
      note: blockedNote(first, siteUrl),
      link: first.publish_target ? publishBlockLink(first.publish_target) : "/connect?step=access",
      linkText: blockedLinkText(first.publish_target, siteUrl),
    };
  }
  const attention = step(pick((x) => !x.optional && x.state === "attention") ?? pick((x) => x.state === "attention"));
  if (attention) return attention;
  const base = step(pick((x) => !x.optional && TRACK[x.id] === "base" && x.state === "todo"));
  if (base) return base;
  const noNumbers = !steps.some((x) => TRACK[x.id] === "analytics" && x.state === "done");
  // Google по желанию (решение 110): в «Нужно от вас» он не просится, его шаг виден в «Запуске» и «Подключениях».
  const asked = (x: SetupStep) => !(x.optional && (x.id === "search_console" || x.id === "ga4"));
  const analytics = noNumbers ? step(pick((x) => TRACK[x.id] === "analytics" && x.state === "todo" && asked(x))) : null;
  if (analytics) return analytics;
  const todo = step(pick((x) => !x.optional && x.state === "todo"));
  if (todo) return todo;
  if (articles.status === "loading" || pending) return "loading";
  const review = canDecide ? needReview(articles) : null;
  if (review) return review;
  const skippedPublishing = step(pick(isSkippedPublishing));
  if (skippedPublishing) return skippedPublishing;
  const unknown = step(pick((x) => !x.optional && x.state === "unknown" && Boolean(STEP_LINKS[x.id])));
  if (unknown) return unknown;
  return step(pick((x) => Boolean(x.optional) && x.state === "todo" && asked(x)));
}

/** Статьи ждут решения этого человека. Клиенту в кабинете, который ведет сотрудник, больше ничего делать не нужно (Issue #1671). */
export function needReview(articles: ArticlesLoad): Need | null | "loading" {
  if (articles.status === "loading") return "loading";
  const review = articles.status === "ready" ? articles.data.filter(needsDecision).length : 0;
  if (review === 0) return null;
  return { kind: "review", title: `${review} ${plural(review, "статья ждет", "статьи ждут", "статей ждут")} вашего решения`, note: "Прочитайте и утвердите или отправьте на правки.", link: "/articles", linkText: "Открыть статьи" };
}

/** Общая строка про нашу настройку публикации: Главная не повторяет ее рядом с причиной остановки публикатора. */
export const PUBLISHING_SETUP_NOTE = "Публикацию статей еще настраиваем мы, от вас ничего не нужно.";

/** Почему статьи не выходят, когда от клиента это не зависит или он сам пропустил шаг: видно на первом экране «Обзора». */
export function publishNotes(steps: SetupStep[], articles: ArticlesLoad): string[] {
  const parts: string[] = [];
  const waitingForUs = formatPendingArticles(articles).length;
  if (waitingForUs > 0) parts.push(`${plural(waitingForUs, "Утвержденная статья ждет", "Утвержденные статьи ждут", "Утвержденных статей ждут")} подтверждения формата: ${waitingForUs}. Чего не хватает, написано на экране «Подключение блога».`);
  const tildaWaiting = serverPendingArticles(articles).length;
  if (tildaWaiting > 0) parts.push(`Подключение к блогу на Тильде мы еще настраиваем, от вас ничего не нужно: статей ждет ${tildaWaiting}.`);
  // Клиент свое сделал, а статьи еще не выходят: говорим, кого ждем, а не «все пройдено» без оговорок (приемка PR 926, С1).
  const access = steps.find((s) => s.id === "access");
  if (access?.waitingUs && waitingForUs === 0 && tildaWaiting === 0) parts.push(PUBLISHING_SETUP_NOTE);
  if (access?.helper) parts.push("Подключение блога ждет помощника, которому вы его передали.");
  const skippedPub = steps.find(isSkippedPublishing);
  if (skippedPub) parts.push(`Статьи не будут выходить: пропущен шаг «${skippedPub.title}».`);
  return parts;
}

/**
 * Шапка «Обзора». «Все обязательные шаги запуска пройдены» только когда это известно: ни одного обязательного шага без данных,
 * шаг публикации не пропущен, статьи загружены и ни одна утвержденная не стоит без площадки. Шаги без данных называются по имени, не числом.
 * pending: еще идут ответы (бриф, доступ, блог); пока известного «не сделано» нет, пишем «Загружаем…», а не «нет данных».
 */
export function headline(steps: SetupStep[], articles: ArticlesLoad, pending: boolean): string {
  const blocked = blockedArticles(articles).length;
  const required = steps.filter((s) => !s.optional);
  const left = required.filter((s) => s.state === "todo" || s.state === "attention");
  const unknown = required.filter((s) => s.state === "unknown");
  const parts: string[] = [];
  if (blocked > 0) parts.push(`Готовые статьи не выходят: ${blocked}.`);
  // Две готовности раздельно (решение 926): шаги статей не называются «шагами до запуска», аналитика без них работает.
  const leftBase = left.filter((s) => TRACK[s.id] !== "articles");
  const leftArticles = left.filter((s) => TRACK[s.id] === "articles");
  if (leftBase.length > 0) parts.push(`Осталось шагов до запуска: ${leftBase.length} (${leftBase.map((s) => s.title).join(", ")}).`);
  const analytics = steps.filter((s) => TRACK[s.id] === "analytics" && s.state !== "not_offered");
  const siteDone = steps.some((s) => s.id === "site" && s.state === "done");
  if (siteDone && analytics.some((s) => s.state === "todo") && !analytics.some((s) => s.state === "done" || s.state === "attention")) {
    parts.push(`Аналитика не подключена: ${analytics.filter((s) => s.state === "todo").map((s) => s.title).join(", ")}.`);
  }
  // Нужное действие в аналитике не прячем за «все пройдено»: шаги аналитики по желанию, но сломанный источник надо чинить (приемка PR 926, С4).
  const analyticsAttention = analytics.filter((s) => s.state === "attention");
  if (analyticsAttention.length > 0) parts.push(`Аналитика: нужно действие (${analyticsAttention.map((s) => s.title).join(", ")}).`);
  if (leftArticles.length > 0) parts.push(`Для публикации статей осталось: ${leftArticles.length} (${leftArticles.map((s) => s.title).join(", ")}).`);
  // Пропуск шага публикации не «пройдено»: статьи без него не выйдут, даже если сейчас ни одной утвержденной нет.
  parts.push(...publishNotes(steps, articles));
  if (parts.length === 0 && (pending || articles.status === "loading")) return "Загружаем…";
  if (unknown.length > 0 && !pending) parts.push(`Нет данных: ${unknown.map((s) => s.title).join(", ")}.`);
  if (articles.status === "failed") parts.push("Нет данных о статьях.");
  return parts.length > 0 ? parts.join(" ") : "Все обязательные шаги запуска пройдены.";
}
