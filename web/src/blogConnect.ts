// Экран «Подключение блога» (docs/CONNECT-BLOG.md): чистые правила без экрана, чтобы каждый случай проверялся тестом.
// Что показать: адрес блога, лучший способ подключения, статус одной строкой и что исправить. Правило честности: сохраненный
// адрес блога подключением не считается, «Подключено» только по статусу сервера (/api/publish-connection).
import type { Engine, PublishConnection, PublishConnectionCheck, Site, SiteProbe } from "./api/types";
import type { ConnectContext, ConnectMethod } from "./connectPrompts";
import { placeHint } from "./blogPlace";
import { repoReasonText, wordpressReasonText } from "./errors";
import { engineFromProbe, probeIsFor } from "./wizard";

/** Движок для выбора способа: сохраненный у сайта, а если он не знает ничего (unknown, other, нет), то уверенный ответ пробы. */
export function effectiveEngine(site: Site | null, probe: SiteProbe | null): Engine | null {
  const saved = site?.engine ?? null;
  const fromProbe = site && probe && probeIsFor(probe, site.url) ? engineFromProbe(probe) : null;
  if (saved && saved !== "unknown" && saved !== "other") return saved;
  return fromProbe ?? saved;
}

/** Генератор сайта из файлов по пробе этого сайта (astro, hugo, next...), иначе null. */
export function generatorOf(site: Site | null, probe: SiteProbe | null): string | null {
  if (!site || !probe || !probeIsFor(probe, site.url) || probe.engine !== "static") return null;
  return typeof probe.generator === "string" && probe.generator ? probe.generator : null;
}

/**
 * Лучший способ подключения (первым на экране). Ответ клиента «где выходят статьи» решает между разделом сайта и блогом на
 * поддомене; без ответа решает проба (найденный раздел = раздел сайта). Раздел сайта: WordPress = разрешение WordPress,
 * сайт из файлов или сохраненный доступ к репозиторию = приложение GitHub, Тильда, подключенная у нас = Тильда, иначе
 * «section» (сами в раздел мы пока не ставим: подключает помощник, до тех пор ручная публикация).
 */
export function bestMethod(site: Site | null, probe: SiteProbe | null): ConnectMethod | null {
  if (!site) return null;
  const engine = effectiveEngine(site, probe);
  const place = site.blog_place ?? null;
  if (place === "subdomain" || place === "none") return "subdomain";
  if (engine === "wordpress") return "wordpress";
  if (engine === "static" || site.repo_kept) return "github_app";
  if (engine === "tilda") return "tilda";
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
export function connectContext(site: Site, probe: SiteProbe | null, origin: string): ConnectContext {
  const addr = blogAddress(site, probe);
  return {
    siteUrl: site.url,
    blogUrl: addr?.url ?? null,
    engine: effectiveEngine(site, probe),
    generator: generatorOf(site, probe),
    method: bestMethod(site, probe),
    cabinetUrl: `${origin}/connect?step=access`,
  };
}

/** Есть ли у способа кнопка «Подключить автоматически»: в раздел сайта на чужом движке сами мы пока не ставим. */
export const hasAutoConnect = (m: ConnectMethod | null): boolean => m === "github_app" || m === "wordpress" || m === "subdomain";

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
      return "Нажмите «Подключить автоматически» или укажите, где выходят статьи, в разделе «Другие способы и настройки».";
    case "no_access":
      return "Нажмите «Подключить автоматически» или передайте задачу помощнику.";
    case "dns_pending":
      return "Добавьте запись домена из блока «Подключить автоматически» и нажмите «Проверить подключение». Запись обновляется до нескольких часов.";
    case "place_conflict":
      return "Подключенный способ не совпадает с ответом, где выходят статьи. Поменяйте ответ или отключите лишний способ в разделе «Другие способы и настройки».";
    case "engine_unknown":
      return "Не знаем, на чем сделан сайт, а доступ WordPress сохранен. Укажите, на чем сайт, на первом шаге или отключите доступ WordPress.";
    case "engine_changed":
      return "Доступ WordPress сохранен, а сайт указан не на WordPress. Исправьте это на первом шаге или отключите доступ WordPress.";
    case "repo_needs_action":
      return "Доступ к файлам сайта на GitHub перестал работать: подключите его заново кнопкой «Подключить автоматически».";
    case "wp_needs_attention":
      return "Доступ WordPress перестал работать: подключите его заново кнопкой «Подключить автоматически».";
    case "tilda_needs_attention":
      return "Публикация в Тильду остановилась: напишите нам, мы проверим приглашение соавтора.";
    case null:
      return "";
    default:
      if (pc.kind === "repo") return (repoReasonText(f) ?? "") + " Затем нажмите «Проверить подключение».";
      if (pc.kind === "wordpress") return (wordpressReasonText(f) ?? "") + " Затем нажмите «Проверить подключение».";
      return "Нажмите «Подключить автоматически» или передайте задачу помощнику.";
  }
}

/** Статус одной строкой. Сохраненный только адрес блога никогда не дает «Подключено»: решает state сервера. */
export function statusView(pc: PublishConnection, now: number = Date.now()): StatusView {
  switch (pc.state) {
    case "connected":
      return { tone: "ok", title: "Подключено, автоматическая публикация доступна", text: "Согласованные вами статьи будут выходить на сайте сами." };
    case "team_pending":
      return {
        tone: "info",
        title: "Доступ есть, остальное настраиваем мы",
        text: pc.reason === "server_pending" ? "От вас ничего не нужно: мы включаем публикацию в Тильду." : "От вас ничего не нужно: мы настраиваем, в каком виде статьи попадут на сайт.",
      };
    case "developer_pending": {
      const who = HANDOFF_WHO[pc.handoff ?? ""] ?? "помощнику";
      const when = pc.handoff_at ? sinceText(pc.handoff_at, now) : "";
      return { tone: "info", title: pc.handoff === "agent" ? "Ожидается подключение ИИ-агентом" : "Ожидается подключение разработчиком", text: `Вы передали задачу ${who}${when}. Когда он закончит, нажмите «Проверить подключение».${pc.reason === "manual_section" ? " До тех пор статьи на сайт ставите вы." : ""}` };
    }
    case "manual":
      return {
        tone: "neutral",
        title: "Ручная публикация",
        text: "Статьи готовятся и согласуются здесь, на сайт их ставите вы. Чтобы они выходили сами, передайте задачу ИИ-агенту или разработчику.",
      };
    case "error":
      return { tone: "crit", title: "Ошибка подключения", text: fixText(pc) };
    default:
      // «нажмите Подключить» говорит ведущая фраза под адресом: второй раз не повторяем
      return { tone: "warn", title: "Требуется ваше действие", text: pc.fix === "place_unknown" || pc.fix === "no_access" ? "" : fixText(pc) };
  }
}

function sinceText(iso: string, now: number): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const d = new Date(t).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" });
  return t <= now ? ` ${d} (МСК)` : "";
}

/** Итог нажатия «Проверить подключение»: что проверили и почему проверка не прошла. null: добавить нечего. */
export function checkNote(r: PublishConnectionCheck): string | null {
  const c = r.check;
  if (c.error === "rate_limited") return "Проверять можно не чаще раза в 10 секунд: подождите и нажмите еще раз.";
  if (c.error === "busy") return "Сейчас идет другая проверка: нажмите еще раз через минуту.";
  if (c.problem) return "Сервис ответил с временной ошибкой: статус не изменился, попробуйте позже.";
  if (c.error) return r.kind === "repo" ? repoReasonText(c.error) : r.kind === "wordpress" ? wordpressReasonText(c.error) : "Проверка не выполнилась, статус по последним данным.";
  if (!c.ran) {
    if (r.state === "manual") return "Проверять нечего: статьи на сайт ставите вы.";
    if (r.state === "connected" || r.state === "team_pending") return null;
    return "Подключение еще не сохранено: проверять пока нечего.";
  }
  return r.state === "connected" ? "Проверили только что: все работает." : null;
}

/** Ведущая фраза под адресом: что мы нашли и зачем подключать. */
export function leadText(method: ConnectMethod | null, found: boolean): string {
  if (method === "subdomain") return "Блог будет на поддомене вашего домена, его ведем мы. Подключите его, чтобы статьи публиковались автоматически после согласования.";
  if (method === "section") return "Сами ставить статьи в этот раздел мы пока не умеем. Передайте подключение помощнику: он один раз настроит сайт, и статьи будут выходить сами.";
  if (found) return "Мы нашли блог на вашем сайте. Подключите его, чтобы статьи публиковались автоматически после согласования.";
  return "Подключите блог, чтобы статьи публиковались автоматически после согласования.";
}
