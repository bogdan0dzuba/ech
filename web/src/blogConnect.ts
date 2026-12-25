// Экран «Подключение блога» (docs/CONNECT-BLOG.md): чистые правила без экрана, чтобы каждый случай проверялся тестом.
// Что показать: адрес блога, лучший способ подключения, статус одной строкой и что исправить. Правило честности: сохраненный
// адрес блога подключением не считается, «Подключено» только по статусу сервера (/api/publish-connection).
import type { Engine, PublishConnection, PublishConnectionCheck, Site, SiteProbe } from "./api/types";
import type { ConnectContext, ConnectMethod } from "./connectPrompts";
import { placeHint } from "./blogPlace";
import { decodeHost } from "./domain";
import { platformOf } from "./found";
import { repoReasonText, WORDPRESS_SILENT, wordpressReasonText } from "./errors";
import { engineFromProbe, probeIsFor } from "./wizard";

/**
 * Движок для выбора способа. Выбор клиента главный (поручение владельца 18.12.2026, пункт 1): сохраненный у сайта движок,
 * кроме «не знаю», автоопределение не перекрывает. Только при «не знаю» или пустом берется уверенный ответ пробы.
 */
export function effectiveEngine(site: Site | null, probe: SiteProbe | null): Engine | null {
  const saved = site?.engine ?? null;
  if (saved && saved !== "unknown") return saved;
  const fromProbe = site && probe && probeIsFor(probe, site.url) ? engineFromProbe(probe) : null;
  return fromProbe ?? saved;
}

/** Откуда движок: client, указан у сайта (выбор клиента); probe, только по коду сайта; null, не знаем. */
export function engineSource(site: Site | null, probe: SiteProbe | null): "client" | "probe" | null {
  const saved = site?.engine ?? null;
  if (saved && saved !== "unknown") return "client";
  return effectiveEngine(site, probe) && effectiveEngine(site, probe) !== "unknown" ? "probe" : null;
}

/** Движок неизвестен: способ подключения выбрать нельзя, главное действие экрана = помочь его определить. */
export const engineUnknown = (e: Engine | null): boolean => e === null || e === "unknown";

/** Генератор сайта из файлов по пробе этого сайта (astro, hugo, next...), иначе null. */
export function generatorOf(site: Site | null, probe: SiteProbe | null): string | null {
  if (!site || !probe || !probeIsFor(probe, site.url) || probe.engine !== "static") return null;
  return typeof probe.generator === "string" && probe.generator ? probe.generator : null;
}

/**
 * Лучший способ подключения (первым на экране). Ответ клиента «где выходят статьи» решает между разделом сайта и блогом на
 * поддомене; без ответа решает проба (найденный раздел = раздел сайта). Раздел сайта: WordPress = разрешение WordPress,
 * сайт из файлов или сохраненный доступ к репозиторию = приложение GitHub, Тильда при включенной у нас учетной записи
 * (tildaReady, поле tilda_ready статуса) = Тильда, Тильда без нее = блог на поддомене (сами в Тильду мы тогда не ставим,
 * а главная кнопка не должна вести в тупик, решение 911), иначе «section» (подключает помощник).
 * Сайт на адресе платформы (client.tilda.ws, name.github.io) своего домена не имеет: записи добавить негде, поддомен не
 * предлагаем при любом ответе (№1206). Другого способа нет: null.
 * wordpress: доступ WordPress уже выдавали, место статей сам сайт (viaWordpress), прежний ответ о блоге способа не меняет.
 */
export function bestMethod(site: Site | null, probe: SiteProbe | null, tildaReady = false, wordpress = false): ConnectMethod | null {
  const own = ownMethod(site, probe, tildaReady, wordpress);
  // Битрикс и самописный без найденного раздела: своего канала нет, а блог на поддомене ведем сами. Помощник и
  // раздел сайта остаются рядом (№1206).
  return own ?? (site && platformOf(site.url) === null && !engineUnknown(effectiveEngine(site, probe)) ? "subdomain" : null);
}

/** То же без запасного поддомена: помощнику его не навязываем, он может поставить статьи в раздел сайта. */
function ownMethod(site: Site | null, probe: SiteProbe | null, tildaReady: boolean, wordpress: boolean): ConnectMethod | null {
  if (!site) return null;
  if (wordpress) return "wordpress";
  const engine = effectiveEngine(site, probe);
  const place = site.blog_place ?? null;
  const platform = platformOf(site.url) !== null;
  if (!platform && (place === "subdomain" || place === "none")) return "subdomain";
  if (engine === "wordpress") return "wordpress";
  if (engine === "static" || site.repo_kept) return "github_app";
  if (engine === "tilda") return tildaReady ? "tilda" : platform ? null : "subdomain";
  if (place === "path") return "section";
  const hint = placeHint(probe, site.url);
  if (hint?.place === "path") return "section";
  return null;
}

/** Адрес блога для заголовка: сохраненный раздел, затем найденный пробой; found: адрес нашла проба, клиент его не вводил. */
export function blogAddress(site: Site | null, probe: SiteProbe | null): { url: string; found: boolean } | null {
  if (!site) return null;
  if (site.blog_place === "path" && site.blog_url) return { url: site.blog_url, found: false };
  if (site.blog_place === "subdomain" || site.blog_place === "none") return null;
  const hint = placeHint(probe, site.url);
  if (hint?.place === "path" && hint.url) return { url: hint.url, found: true };
  return null;
}

/** Контекст для задания ИИ-агенту и ТЗ разработчику (connectPrompts.ts): только несекретные значения. */
export function connectContext(site: Site, probe: SiteProbe | null, origin: string, tildaReady = false, wordpress = false): ConnectContext {
  const addr = blogAddress(site, probe);
  return {
    siteUrl: site.url,
    blogUrl: addr?.url ?? null,
    engine: effectiveEngine(site, probe),
    engineBy: engineSource(site, probe),
    generator: generatorOf(site, probe),
    method: ownMethod(site, probe, tildaReady, wordpress),
    cabinetUrl: `${origin}/connect?step=access`,
  };
}

/** Есть ли у способа свое главное действие подключения; «раздел сайта» на чужом движке такого не имеет. */
export const hasAutoConnect = (m: ConnectMethod | null): boolean => m === "github_app" || m === "wordpress" || m === "subdomain" || m === "tilda";

/** Главная кнопка по способу (поручение владельца 18.12.2026, пункт 3): одно действие, названное по движку. */
export const AUTO_LABEL: Record<"github_app" | "wordpress" | "subdomain" | "tilda", string> = {
  github_app: "Подключить через GitHub",
  wordpress: "Разрешить доступ на сайте",
  tilda: "Подключить блог Тильды",
  subdomain: "Подключить блог на поддомене",
};

/**
 * Одно главное действие экрана: auto, кнопка способа (AUTO_LABEL); engine, движок неизвестен, спросить его (без ответа
 * способ не выбрать); agent, движок известен, статьи выходят в разделе сайта, а своего канала у нас нет (Битрикс, «другое»): подключает помощник;
 * later, на адресе платформы подключать сейчас нечего ни нам, ни помощнику.
 */
export function primaryAction(method: ConnectMethod | null, engine: Engine | null, platform: string | null = null): "auto" | "engine" | "agent" | "later" {
  if (hasAutoConnect(method)) return "auto";
  if (engineUnknown(engine)) return "engine";
  return platform && method === null ? "later" : "agent";
}

export type Tone = "ok" | "info" | "warn" | "crit" | "neutral";

export interface StatusView {
  tone: Tone;
  /** Однозначный статус (поручение владельца 18.12): пять вариантов плюс «настраиваем мы». */
  title: string;
  /** Что это значит и что сделать, одной-двумя фразами. */
  text: string;
}

const HANDOFF_WHO: Record<string, string> = { agent: "ИИ-агенту", developer: "разработчику" };

/** Что исправить по коду fix. Незнакомый код: общий совет, без догадок. */
export function fixText(pc: PublishConnection): string {
  const f = pc.fix;
  switch (f) {
    case "no_site":
      return "Сначала укажите адрес сайта на первом шаге.";
    case "place_unknown":
      return "Нажмите кнопку подключения ниже или укажите, где выходят статьи, в разделе «Другие способы и настройки».";
    case "no_access":
      return "Нажмите кнопку подключения ниже или передайте задачу помощнику.";
    case "dns_pending":
      return "Добавьте запись домена из блока подключения блога и нажмите «Проверить подключение». Запись обновляется до нескольких часов.";
    case "blog_dns":
      return "Домен подтвержден, но блог пока не откроется: мешает запись домена. Какая и что с ней сделать, написано ниже.";
    case "place_conflict":
      return "Подключенный способ не совпадает с ответом, где выходят статьи. Поменяйте ответ или отключите лишний способ в разделе «Другие способы и настройки».";
    case "engine_unknown":
      return "Не знаем, на чем сделан сайт, а доступ WordPress сохранен. Укажите, на чем сайт, на первом шаге или отключите доступ WordPress.";
    case "engine_changed":
      return "Доступ WordPress сохранен, а сайт указан не на WordPress. Исправьте это на первом шаге или отключите доступ WordPress.";
    case "repo_needs_action":
      return "Доступ к файлам сайта на GitHub перестал работать: подключите его заново кнопкой «Подключить через GitHub».";
    case "wp_needs_attention":
      return "Доступ WordPress перестал работать: подключите его заново кнопкой «Разрешить доступ на сайте».";
    case "tilda_needs_attention":
      return "Публикация в Тильду остановилась: напишите нам, мы проверим приглашение соавтора.";
    case null:
      return "";
    default:
      if (pc.kind === "repo") return (repoReasonText(f) ?? "") + " Затем нажмите «Проверить подключение».";
      if (pc.kind === "wordpress") return (wordpressReasonText(f) ?? "") + " Затем нажмите «Проверить подключение».";
      return "Нажмите кнопку подключения ниже или передайте задачу помощнику.";
  }
}

/**
 * Что мешает статьям выходить самим при рабочем канале (поручение владельца 18.12.2026, пункт 8): PR статьи сливает
 * владелец сайта, публикатор Echo AI не работает. Пусто: ничего не мешает.
 */
export function autoLimits(pc: PublishConnection): string[] {
  const out: string[] = [];
  if (pc.kind === "repo" && pc.merge === "manual")
    out.push("Статьи будут приходить запросом на слияние (pull request) в репозиторий сайта, и выходят, когда вы его сливаете. Чтобы они выходили сами, разрешите нам сливать их: «Другие способы и настройки», блок доступа к GitHub.");
  if (pc.publisher === "hold") out.push("Публикация статей у нас сейчас приостановлена для проверки. От вас ничего не нужно, статьи подождут.");
  else if (pc.publisher === "off") out.push("Автоматическая публикация на нашей стороне сейчас не запущена. От вас ничего не нужно: включим, и статьи пойдут сами.");
  return out;
}

/** Владение доменом подтверждено, а адрес блога не откроется (решение 1411): помеха видна сразу, подключать заново нечего. */
export const blogBlocked = (pc: PublishConnection | null): boolean => pc?.fix === "blog_dns" || pc?.reason === "blog_address";

/** Сайт на WordPress, а статьи пока идут в прежний блог на поддомене: доступ к самому сайту еще не выдан (№1206, замечание 54). */
export const wordpressWaits = (site: Site | null, pc: PublishConnection | null): boolean =>
  site?.engine === "wordpress" && pc?.kind === "blog" && (pc.state === "connected" || blogBlocked(pc));

/** Новые статьи идут на сам сайт через WordPress, что бы ни отвечали раньше о блоге (site_target на сервере). */
export const viaWordpress = (pc: PublishConnection | null): boolean => pc?.kind === "wordpress" && pc.reason !== "no_access";

/** Статус, пока доступ WordPress не выдан: где статьи выходят сейчас и что изменится. */
export function wordpressWaitsView(pc: PublishConnection): StatusView {
  const limits = autoLimits(pc);
  const host = pc.blog_host ? decodeHost(pc.blog_host) : "на поддомене";
  return { tone: "warn", title: "Доступ к сайту не подключен", text: [limits.length ? `Место для статей сейчас: блог ${host}.` : `Сейчас статьи выходят в блоге ${host}.`, ...limits, "Чтобы новые статьи выходили на самом сайте, подключите WordPress."].join(" ") };
}

/** Статьи выходят сами: канал рабочий и ничто из autoLimits не мешает. */
export const autoAvailable = (pc: PublishConnection): boolean => pc.state === "connected" && autoLimits(pc).length === 0;

/** Сайт на адресе платформы, и подключить блог сейчас нечем: почему и когда получится. */
export function noDomainText(engine: Engine | null, platform: string): string {
  const own = engine === "tilda" ? ", а публиковать в саму Тильду мы пока не можем" : "";
  const or = engine === "tilda" ? " или мы включим публикацию в Тильду" : "";
  return `Сайт открывается на адресе ${platform}, своего домена у него нет. Блог на поддомене на таком адресе не подключить${own}. Отложите подключение: вернетесь сюда, когда у сайта появится свой домен${or}. Аналитика работает и без блога.`;
}

/**
 * Почему автоматического подключения нет и что сделать (пункт 4): только для раздела сайта без нашего канала (state
 * manual). Ручную публикацию здесь не предлагаем: она в «Других способах».
 */
export function manualReason(engine: Engine | null, tildaReady: boolean, platform: string | null = null): string {
  const orBlog = platform ? "" : ", или подключите блог на поддомене";
  switch (engine) {
    case "tilda":
      return tildaReady
        ? "Блог Тильды подключает команда Echo AI после вашего приглашения соавтора. Нажмите «Подключить блог Тильды», там два шага."
        : "Публиковать в Тильду сами мы пока не можем: учетная запись Echo AI для Тильды еще не включена. Нажмите «Подключить блог на поддомене»: такой блог выходит сам. Когда включим Тильду, новые статьи можно будет переключить на нее здесь же.";
    case "bitrix":
      return `Для сайтов на 1С-Битрикс своего канала публикации у нас пока нет. Передайте задачу ИИ-агенту или разработчику: он один раз подготовит сайт${orBlog}.`;
    case "other":
      return `Для этого движка своего канала публикации у нас нет. Передайте задачу ИИ-агенту или разработчику: он найдет способ${orBlog}.`;
    case "wordpress":
    case "static":
      return "Нажмите кнопку подключения ниже.";
    default:
      return "Мы не знаем, на чем сделан сайт, поэтому не можем выбрать способ подключения. Укажите это ниже: одно нажатие.";
  }
}

/** Ход за человеком, а не за нами: нужна статья на сайте или подтверждение формата. */
export const formatNeedsYou = (pc: Pick<PublishConnection, "reason" | "format_wait">): boolean => pc.reason === "format_pending" && (pc.format_wait === "article" || pc.format_wait === "confirm");
/** Формат ждет не команду, а человека (№1206, замечание 48): причину говорим сразу, а не только в карточке репозитория. */
export const FORMAT_ARTICLE_TEXT = "Статьи сами пока не выйдут: в репозитории сайта нет ни одной статьи, по которой можно проверить адрес. Опубликуйте одну в разделе для статей. Когда она откроется на сайте, владелец кабинета нажимает «Изучить репозиторий заново» в блоке «Доступ к репозиторию сайта» («Другие способы и настройки»).";
export const FORMAT_CONFIRM_TEXT = "Статьи начнут выходить, когда владелец кабинета подтвердит их формат: он показан в блоке «Доступ к репозиторию сайта» («Другие способы и настройки»).";

/**
 * Статус одной строкой (поручение владельца 18.12.2026, пункт 7), раздельно: «Ожидается настройка» (задание передано),
 * «Доступ предоставлен» (настраиваем мы), «Подключено» (канал рабочий, но сами статьи не выйдут),
 * «Автопубликация доступна». «Задание скопировано» говорит панель задания сразу после копирования. Сохраненный только
 * адрес блога никогда не дает успеха: решает state сервера.
 */
export function statusView(pc: PublishConnection, now: number = Date.now(), engine: Engine | null = null, platform: string | null = null): StatusView {
  // подключать сейчас нечего: причину говорит ведущая фраза под статусом, действия от человека не требуем
  const later = platform !== null && engine === "tilda" && pc.tilda_ready !== true && (pc.state === "manual" || pc.state === "action_required");
  if (later) return { tone: "warn", title: "Автопубликация не подключена", text: "" };
  switch (pc.state) {
    case "connected": {
      const limits = autoLimits(pc);
      if (limits.length === 0) return { tone: "ok", title: "Автопубликация доступна", text: "Статьи будут выходить на сайте сами." };
      return { tone: "ok", title: "Подключено", text: limits.join(" ") };
    }
    case "team_pending":
      if (pc.reason === "blog_address")
        return { tone: "info", title: "Настраиваем мы", text: "Домен подтвержден, но блог пока не откроется: адрес не готов с нашей стороны. Записи домена менять не нужно." };
      if (formatNeedsYou(pc))
        return { tone: "warn", title: "Требуется ваше действие", text: pc.format_wait === "article" ? FORMAT_ARTICLE_TEXT : FORMAT_CONFIRM_TEXT };
      return {
        tone: "info",
        title: "Доступ предоставлен",
        text: pc.format_wait === "study" ? "Статьи сами пока не выйдут: кабинет изучает репозиторий, когда этот экран открывает владелец кабинета." : pc.reason === "server_pending" ? "Статьи сами пока не выйдут: мы включаем публикацию в Тильду. От вас ничего не нужно." : "Статьи сами пока не выйдут: мы настраиваем, в каком виде они попадут на сайт. От вас ничего не нужно.",
      };
    case "developer_pending": {
      const who = HANDOFF_WHO[pc.handoff ?? ""] ?? "помощнику";
      const when = pc.handoff_at ? sinceText(pc.handoff_at, now) : "";
      const next = pc.checkable ? "Когда он закончит, нажмите «Проверить подключение»." : "Когда он закончит, нажмите кнопку подключения, которую он назовет в отчете.";
      return { tone: "info", title: "Ожидается настройка", text: `Вы передали задачу ${who}${when}. ${next}` };
    }
    case "manual":
      return { tone: "warn", title: "Автопубликация не подключена", text: manualReason(engine, pc.tilda_ready === true, platform) };
    case "error":
      return { tone: "crit", title: pc.fix === "blog_dns" ? "Блог не откроется" : "Ошибка подключения", text: fixText(pc) };
    default:
      // «нажмите кнопку подключения» говорит ведущая фраза под адресом: второй раз не повторяем
      return { tone: "warn", title: "Требуется ваше действие", text: pc.fix === "place_unknown" || pc.fix === "no_access" || (platform && pc.fix === "dns_pending") ? "" : fixText(pc) };
  }
}

function sinceText(iso: string, now: number): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const d = new Date(t).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" });
  return t <= now ? ` ${d} (МСК)` : "";
}

/** Итог нажатия «Проверить подключение»: что проверили и почему проверка не прошла. null: проверки не было. */
export function checkNote(r: PublishConnectionCheck): string | null {
  const c = r.check;
  if (c.error === "rate_limited") return "Проверять можно не чаще раза в 10 секунд: подождите и нажмите еще раз.";
  if (c.error === "busy") return "Сейчас идет другая проверка: нажмите еще раз через минуту.";
  if (c.problem && c.kind === "wordpress") return WORDPRESS_SILENT;
  if (c.problem) return "Проверить не удалось из-за временной ошибки сервиса: попробуйте позже.";
  if (c.error) return r.kind === "repo" ? repoReasonText(c.error) : r.kind === "wordpress" ? wordpressReasonText(c.error) : "Проверка не выполнилась, статус по последним данным.";
  // кнопку без сохраненного доступа не показываем (checkable), поэтому «проверять нечего» не говорим (пункт 5)
  if (!c.ran) return null;
  if (blogBlocked(r)) return "Проверили только что: помеха осталась, подробности ниже.";
  if (r.state === "connected") return "Проверили только что: доступ работает.";
  // нажатие без единого слова не отличить от сбоя (№1206, замечание 47)
  if (r.reason === "format_pending" && r.format_wait === "article") return "Проверили только что: доступ к репозиторию есть, не хватает одной статьи на сайте.";
  if (r.reason === "format_pending" && r.format_wait === "confirm") return "Проверили только что: доступ к репозиторию есть, осталось подтвердить формат статей.";
  if (r.reason === "format_pending") return "Проверили только что: доступ к репозиторию есть, ждем настройку формата статей.";
  return "Проверили только что: сами статьи пока не выходят, подробности выше.";
}

/** Ведущая фраза под адресом: что мы нашли и что сделать. */
export function leadText(method: ConnectMethod | null, found: boolean, engine: Engine | null = null, platform: string | null = null): string {
  if (platform && primaryAction(method, engine, platform) === "later") return noDomainText(engine, platform);
  if (method === "subdomain" && engine === "tilda")
    return `${found ? "Мы нашли блог на вашем сайте, но публиковать" : "Публиковать"} в Тильду сами мы пока не можем: учетная запись Echo AI для Тильды еще не включена. Подключите блог на поддомене: это отдельный адрес внутри вашего домена, например blog.ваш-сайт.ru. Его ведем мы, статьи будут выходить сами.`;
  if (method === "subdomain") return "Блог будет на поддомене, это отдельный адрес внутри вашего домена, например blog.ваш-сайт.ru. Его ведем мы. Подключите его, чтобы статьи публиковались автоматически.";
  if (method === "section" || method === null) {
    if (engineUnknown(engine)) return found ? "Мы нашли блог на вашем сайте. Чтобы подключить его, скажите, на чем сделан сайт." : "Чтобы подключить блог, скажите, на чем сделан сайт.";
    return "Передайте подключение помощнику: он один раз настроит сайт, и статьи будут выходить сами.";
  }
  if (found) return "Мы нашли блог на вашем сайте. Подключите его, чтобы статьи публиковались автоматически.";
  return "Подключите блог, чтобы статьи публиковались автоматически.";
}
