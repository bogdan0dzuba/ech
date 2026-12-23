import { ApiRequestError, type Api, type Site, type SiteProbe } from "./api/types";
import { engineFromProbe, probeIsFor } from "./wizard";

/** Проба без движка старше этого устарела: страницу могли опубликовать после нее. */
const RETRY_MS = 10 * 60_000;

/** Сколько ждем пробу, начатую не здесь: окно «проба идет» на сервере (`RUNNING_WINDOW`, app/echo_api/site_check.py). */
const RUNNING_MS = 45_000;
const POLL_MS = 3000;
/** Проба закончилась только что: настройку могли прочитать до нее. */
const JUST_MS = 60_000;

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
 * (решение 1446). Смотрим один раз. true: проба новая или могла появиться, показанное пора перечитать.
 * wanted: экран еще открыт и проект тот же, иначе проба ушла бы в другой проект.
 */
export async function firstProbe(api: Api, url: string, looking: (on: boolean) => void, wanted: () => boolean): Promise<boolean> {
  const last = await Promise.resolve().then(() => api.getProbe()).catch(() => undefined);
  if (last === undefined || !wanted()) return false;
  if (last && probeIsFor(last, url)) {
    const age = last.checked_at ? Date.now() - Date.parse(last.checked_at) : Infinity;
    if (last.status === "ok" || !last.checked_at || age < RETRY_MS) return age < JUST_MS; // неудачную повторяем не сразу
  }
  looking(true);
  try {
    await probeOnce(api, url);
    return true;
  } catch (e) {
    // отказ по частоте: сайт смотрят прямо сейчас, запустила соседняя вкладка или эта же до обновления страницы
    if (!(e instanceof ApiRequestError && e.status === 429)) return false; // сбой: ссылку можно выдать и так
    if (await othersProbe(api, url, last, wanted) || !wanted()) return true;
    // не дождались: отказ мог быть и после законченной пробы другого адреса, за это время он истек
    await probeOnce(api, url).catch(() => undefined);
    return true;
  } finally {
    looking(false);
  }
}

/** Ждем чужую пробу. Зависшее чтение предел не продлевает. true: проба появилась. */
async function othersProbe(api: Api, url: string, last: SiteProbe | null, wanted: () => boolean): Promise<boolean> {
  const end = Date.now() + RUNNING_MS;
  while (Date.now() < end) {
    await new Promise((next) => setTimeout(next, POLL_MS));
    if (!wanted()) break;
    const late = new Promise<null>((stop) => setTimeout(() => stop(null), Math.max(0, end - Date.now())));
    const now = await Promise.race([api.getProbe().catch(() => null), late]);
    if (now && probeIsFor(now, url) && now.checked_at !== last?.checked_at) return true;
  }
  return false;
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
