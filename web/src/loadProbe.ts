import type { Api, Site, SiteProbe } from "./api/types";
import { engineFromProbe, probeIsFor } from "./wizard";

/** Проба без движка старше этого устарела: страницу могли опубликовать после нее. */
const RETRY_MS = 10 * 60_000;

/** Идущие пробы: ушли с экрана и вернулись, ждем тот же ответ, вторую сервер отклонил бы по частоте. */
const running = new WeakMap<Api, Map<string, Promise<SiteProbe>>>();

function probeOnce(api: Api, url: string): Promise<SiteProbe> {
  const mine = running.get(api) ?? new Map<string, Promise<SiteProbe>>();
  running.set(api, mine);
  const now = mine.get(url) ?? api.probeSite(url).finally(() => mine.delete(url));
  mine.set(url, now);
  return now;
}

/**
 * Сайт только что добавили в «Моих сайтах», и его еще никто не смотрел: без пробы сервер не знает, предлагать ли блог
 * (решение 1446). Смотрим один раз. true: появилась новая проба, показанное пора перечитать.
 */
export async function firstProbe(api: Api, url: string, looking: (on: boolean) => void): Promise<boolean> {
  const last = await Promise.resolve().then(() => api.getProbe()).catch(() => undefined);
  if (last === undefined) return false;
  if (last && probeIsFor(last, url) && (last.status === "ok" || !last.checked_at || Date.now() - Date.parse(last.checked_at) < RETRY_MS)) return false; // неудачную повторяем не сразу
  looking(true);
  try {
    await probeOnce(api, url);
    return true;
  } catch {
    return false; // частота или сбой: ссылку можно выдать и так
  } finally {
    looking(false);
  }
}

/**
 * Проба сайта для экрана блога, где нужен движок. На шаге «Сайт» своя кнопка: фоновая проба заняла бы ее предел частоты. Сайт, заведенный в «Моих сайтах», еще не смотрели, и кабинет спрашивал движок
 * у человека (отчет о проверке TERO, Issue #1206). Движка нет ни у сайта, ни в последней пробе: смотрим сайт сами. Движок,
 * выбранный человеком, пробу не запускает. show получает последнюю пробу сразу, а новую, когда она готова.
 */
export async function loadProbe(api: Api, site: Site | null, canRun: boolean, show: (p: SiteProbe) => void, looking?: (on: boolean) => void): Promise<void> {
  const last = await api.getProbe().catch(() => undefined);
  if (last) show(last);
  if (last === undefined || !canRun || !site || (site.engine && site.engine !== "unknown")) return;
  if (probeIsFor(last, site.url) && (engineFromProbe(last) || (last.checked_at && Date.now() - Date.parse(last.checked_at) < RETRY_MS))) return;
  looking?.(true);
  try {
    show(await probeOnce(api, site.url));
  } catch {
    // частота или сбой: остается вопрос «На чем сделан сайт?»
  } finally {
    looking?.(false);
  }
}
