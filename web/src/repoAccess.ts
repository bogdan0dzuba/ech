// Доступ к репозиторию сайта (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, разделы 2 и 9): чистые функции без
// экрана, чтобы каждый случай проверялся тестом. Правило честности: нет данных = «нет данных», а не «не выдан».
import type { RepoAccess } from "./api/types";

/** Адрес страницы создания токена GitHub. Токен создает только владелец и только на GitHub, мы его не создаем. */
export const GITHUB_TOKEN_URL = "https://github.com/settings/personal-access-tokens/new";

/** За сколько дней до конца срока токена кабинет предупреждает (docs/SITE-REPO.md, раздел 2). */
export const EXPIRY_WARN_DAYS = 14;

// consent-text:begin (хеш этого блока закреплен в app/tests/test_repo_routes.py: правка текста требует новой CONSENT_VERSION)
/** Версия текста ниже: кабинет отправляет ее, а не ту, что отдал сервер (сервер сверяет с CONSENT_VERSION в app/echo_api/repo_access.py). */
export const CONSENT_VERSION = "2026-12-16.4";

/**
 * Риски до выдачи токена (SITE-REPO.md, раздел 2): показываются над галочкой согласия. Изменили текст: поднимите
 * CONSENT_VERSION в app/echo_api/repo_access.py и хеш в app/tests/test_repo_routes.py, иначе открытые вкладки сохранят
 * согласие со старым текстом.
 */
export const CONSENT_RISKS: readonly string[] = [
  "Токен с правом Contents дает нам чтение всех файлов репозитория (в том числе закрытого кода) и запись в любые его ветки. Мы этим пользуемся так: читаем список файлов репозитория, package.json, настройки коллекций и сборки (.github/workflows), папку статей и образцы страниц (по образцам только названия полей), создаем ветки echo/… с коммитами и открываем запросы на слияние. В основную ветку мы не пишем.",
  "Запросы на слияние и коммиты создаются от вашего имени: это ваш токен, GitHub не покажет, что их сделал Echo AI.",
  "Мы пушим в отдельные ветки echo/…. Если сборка вашего сайта выкладывает его при пуше в любую ветку, статья выйдет до слияния: ограничьте сборку основной веткой.",
  "Если в репозитории требуется одобрение не автора, вы не сможете одобрить запрос, созданный вашим же токеном: нужен второй участник или исключение.",
  "Токен с правом записи при утечке может писать и в основную ветку, а также сам открыть и слить запрос. Правило основной ветки «изменения только через pull request» (Settings, Rules, Rulesets) защищает только вместе с обязательным одобрением другим человеком: без одобрения утекший токен откроет запрос и сольет его сам.",
  "Если поля статьи не подойдут схеме вашего сайта, сборка может упасть уже после слияния: статья останется в «Слито, ждем выкладку сайта». Через 48 часов без страницы об этом узнает наша команда, а через 7 суток статья будет отмечена «не вышла». Сообщения вам мы при этом не отправляем: следите за сборкой сайта сами.",
];

export const CONSENT_LABEL = "Разрешаю Echo AI читать файлы этого репозитория, создавать в нем ветки echo/… и открывать запросы на слияние со статьями. В основную ветку Echo AI не пишет. Сливать запросы буду я.";
// consent-text:end

/** Что останется у клиента после отключения (SITE-REPO.md, раздел 2, правило 6): честный текст под кнопкой «Отключить». */
export const DISCONNECT_NOTE =
  "Мы сотрем токен у себя и попросим GitHub его отозвать. Отзыв необратим, а GitHub пришлет владельцу токена письмо об отзыве: это не взлом. Уже открытые запросы на слияние и ветки echo/… останутся в вашем репозитории: слейте или закройте их сами. Статьи, которые ждали слияния, мы дальше проверяем только по адресу страницы, и без доступа новые запросы не откроются. Если страница за 7 суток не появится, статья будет отмечена «не вышла».";

export const REMOTE_OK = "Токен стерт у нас, GitHub принял запрос на отзыв. Отзыв выполняется на стороне GitHub, письмо об отзыве придет владельцу токена.";
export const REMOTE_MANUAL = "У нас токен стерт. GitHub не подтвердил отзыв: удалите токен «Echo AI» на GitHub: Settings, Developer settings, Personal access tokens, Fine-grained tokens.";

export interface Expiry {
  tone: "info" | "warn" | "crit";
  text: string;
}

const DAY = 86_400_000;

/**
 * Срок токена: GitHub сообщил дату (заголовок ответа). Нет даты: токен бессрочный или GitHub срок не сказал, это «нет данных»,
 * а не «действует вечно». Нечитаемая дата не показывается как срок.
 */
export function expiryNote(expiresAt: string | null, now: number = Date.now()): Expiry | null {
  if (expiresAt === null) return { tone: "info", text: "GitHub не сообщил срок токена: следите за ним сами" };
  const t = Date.parse(expiresAt);
  if (Number.isNaN(t)) return null;
  const date = new Date(t).toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "Europe/Moscow" });
  if (t <= now) return { tone: "crit", text: `Срок токена закончился ${date}: создайте новый токен и сохраните его` };
  const days = Math.ceil((t - now) / DAY);
  if (days <= EXPIRY_WARN_DAYS) return { tone: "warn", text: `Токен действует до ${date}, осталось ${days} дн.: создайте новый заранее` };
  return { tone: "info", text: `Токен действует до ${date}` };
}

/** Короткая строка состояния для списков («Подключения», «Обзор»). null-значения чужих полей не подставляются. */
export function repoStateNote(a: RepoAccess): { state: "not_connected" | "in_progress" | "connected" | "action_required"; note: string } {
  switch (a.status) {
    case "active":
      return { state: "connected", note: "Доступ к репозиторию сохранен: статьи выходят запросом на слияние, сливаете их вы" };
    case "no_format":
      return { state: "in_progress", note: "Доступ сохранен, ждем настройки формата статьи командой Echo AI: пока статьи не выходят" };
    case "needs_action":
      return { state: "action_required", note: "Доступ к репозиторию перестал работать: проверьте его или сохраните токен заново" };
    default:
      return a.reason === "site_changed"
        ? { state: "not_connected", note: "Адрес сайта изменился, прежний доступ удален: выдайте доступ к репозиторию заново" }
        : { state: "not_connected", note: "Токен репозитория не выдан: без него статьи на сайт не выйдут" };
  }
}

/** Состояние статьи для клиента на карточке: PR открыт, слит или «вышла с правками». null: ничего особенного. */
export function articleSiteNote(state: { kind: string; merged?: boolean | null; note?: string } | null | undefined): string | null {
  if (!state) return null;
  if (state.kind === "awaiting") return state.merged === true ? "Слито, ждем выкладку сайта" : state.merged === false ? "Ждет слияния в вашем репозитории" : "Состояние запроса на слияние нам неизвестно: проверьте его в репозитории";
  if (state.kind === "published_note") {
    return state.note === "owner_edited"
      ? "Вышла с правками владельца сайта: это не та версия, которую вы согласовали"
      : "Вышла: версию текста на сайте сверить не с чем, проверьте ее сами";
  }
  return null;
}

/** Ссылка на запрос слияния: только github.com и номер запроса, иное не показываем ссылкой. */
export function safePrUrl(url: string | null | undefined): string | null {
  return typeof url === "string" && /^https:\/\/github\.com\/[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}\/pull\/[0-9]{1,9}$/.test(url) ? url : null;
}
