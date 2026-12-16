import { ApiRequestError } from "./api/types";
import { GOOGLE_MERGE_HINT } from "./google";

// Коды ошибок входа (?auth_error=<код>): denied, oauth_failed, signup_closed, disabled (docs/CABINET.md, раздел 4). Незнакомый код показываем как есть, без догадок.
const AUTH_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Яндексе. Без него войти нельзя: нажмите кнопку еще раз и подтвердите доступ.",
  oauth_failed: "Вход через Яндекс сейчас не сработал. Попробуйте еще раз чуть позже.",
  disabled: "Этот аккаунт отключен. Напишите нам, если это ошибка.",
  access_denied: "Вы не дали доступ в Яндексе. Без него войти нельзя: нажмите кнопку еще раз и подтвердите доступ.",
  consent_required: "Нужно согласие на обработку персональных данных и оферту.",
  signup_closed: "Регистрация сейчас закрыта. Если вам обещали доступ, напишите нам.",
  state_invalid: "Вход не завершился: ссылка устарела. Нажмите кнопку еще раз.",
  state_expired: "Вход не завершился: ссылка устарела. Нажмите кнопку еще раз.",
  account_disabled: "Этот аккаунт отключен. Напишите нам, если это ошибка.",
};

/** Коды ошибок и причин доступа к WordPress (PUT/POST /api/connections/wordpress, поле reason). */
const WP_REASONS: Record<string, string> = {
  bad_input: "Проверьте логин и пароль приложения.",
  not_app_password_format: "Это не похоже на пароль приложения: WordPress выдает его как 24 буквы и цифры группами по 4. Основной пароль сюда не вводите.",
  not_app_password: "WordPress сообщил, что это не пароль приложения. Создайте пароль в разделе Application Passwords профиля.",
  credentials: "Логин или пароль приложения не подошли. Проверьте их и попробуйте еще раз.",
  not_logged_in: "Сайт не принял авторизацию: пароль приложения неверный или отозван, либо хостинг срезает заголовок Authorization, либо пароли приложений выключены плагином защиты.",
  excessive_rights: "У этого пользователя лишние права (администратор или «Редактор» с правом вставлять любой код). Создайте отдельного пользователя с ролью «Автор».",
  insufficient_rights: "У пользователя нет права публиковать записи. Нужна роль «Автор» или выше.",
  forbidden: "Сайт запретил доступ: возможно, это плагин защиты или фаервол.",
  rest_disabled: "REST API WordPress закрыт или адрес не тот. Проверьте адрес сайта и подкаталог.",
  redirect: "Сайт перенаправляет на другой адрес. Проверьте адрес сайта: с www или без.",
  url: "Адрес сайта недопустим для подключения.",
  resolve: "Имя сайта не найдено. Проверьте адрес сайта.",
  tls: "Сертификат https сайта не прошел проверку.",
  network: "Сайт не ответил. Попробуйте позже.",
  unexpected: "Сайт ответил неожиданно. Попробуйте позже или напишите нам.",
  site_changed: "Адрес сайта в кабинете изменился, старый доступ удален. Подключите заново.",
  client: "Доступ отключен вами.",
  no_site: "Сначала укажите адрес сайта на шаге «Сайт».",
  project_exists: "Этот сайт уже добавлен в вашем аккаунте под другим названием.",
  not_connected: "Доступ к WordPress не подключен.",
  rate_limited: "Проверять можно не чаще раза в 10 секунд. Повторите чуть позже.",
  busy: "Сейчас идет много проверок. Повторите через 10 секунд.",
  // кнопка «Разрешить» (Issue #129): ошибка начала и код результата возврата ?wordpress=<код>
  no_authorize: "На вашем сайте кнопка «Разрешить» недоступна: ее мог выключить плагин защиты или администратор. Подключите доступ вручную.",
  rejected: "Вы не разрешили доступ на сайте, поэтому ничего не сохранено. Нажмите кнопку еще раз и подтвердите доступ.",
  state_invalid: "Ссылка устарела или уже использована. Нажмите «Разрешить доступ на сайте» еще раз.",
  session_expired: "Вход в кабинет закончился, пока вы были на сайте. Войдите снова и повторите.",
  owner_only: "Подключать доступ к сайту может только владелец.",
  host_mismatch: "Сайт вернул другой адрес, чем указан в кабинете, поэтому доступ не сохранен. Проверьте адрес сайта и папку, в которой стоит WordPress.",
  bad_response: "Сайт не передал доступ. Нажмите кнопку еще раз или подключите доступ вручную.",
  storage: "Мы не смогли надежно сохранить доступ. Попробуйте позже или напишите нам.",
  failed: "Не получилось сохранить доступ. Попробуйте еще раз или подключите вручную.",
  not_configured: "Подключение кнопкой сейчас недоступно. Подключите доступ вручную.",
  oauth_failed: "Подключение кнопкой сейчас недоступно. Подключите доступ вручную.",
};

/**
 * Коды ошибок и причин доступа к репозиторию сайта (PUT/POST /api/repo-access, поле reason; решение 131). Тексты не повторяют
 * ответ GitHub: он в причины не копируется, клиент видит только код и наш текст.
 */
const REPO_REASONS: Record<string, string> = {
  service_hold: "Работа с вашим аккаунтом остановлена (заявка на удаление данных или статус аккаунта): сохранить доступ сейчас нельзя. Напишите нам.",
  consent_required: "Отметьте согласие: без него мы не откроем в вашем репозитории ни одного запроса.",
  consent_outdated: "Текст согласия обновился, пока страница была открыта. Обновите страницу, прочитайте его и подтвердите заново.",
  not_fine_grained: "Нужен токен нового вида (fine-grained): он начинается с github_pat_. Токен ghp_ (classic) не подходит: он открывает все ваши репозитории.",
  repo: "Укажите репозиторий как владелец/название, например acme/site, или ссылкой вида https://github.com/acme/site.",
  no_site: "Сначала укажите адрес сайта на шаге «Сайт».",
  site_changed: "Адрес сайта в кабинете изменился, старый доступ удален. Подключите доступ заново.",
  token_invalid: "GitHub не принимает этот токен: он отозван, истек или скопирован с ошибкой. Создайте новый токен и сохраните его заново.",
  repo_not_found: "GitHub не показывает этому токену такой репозиторий. Проверьте адрес и то, что при создании токена выбран именно этот репозиторий. Если он принадлежит организации, токен может ждать одобрения ее администратора.",
  archived: "Репозиторий в архиве: в него нельзя открывать запросы на слияние. Верните его из архива или укажите другой.",
  contents_unreadable: "Токен не читает файлы репозитория. Выдайте разрешение Contents: Read and write и создайте токен заново.",
  pulls_unreadable: "Токен не читает запросы на слияние. Выдайте разрешение Pull requests: Read and write и создайте токен заново.",
  forbidden: "GitHub отказал токену в записи. Нужны разрешения Contents и Pull requests с правом записи (Read and write). Создайте токен с ними и сохраните заново.",
  repo_moved: "Репозиторий переименован или перенесен. Укажите его новый адрес и сохраните токен заново.",
  network: "GitHub не ответил. Попробуйте позже.",
  unexpected: "GitHub ответил неожиданно. Попробуйте позже или напишите нам.",
  not_connected: "Доступ к репозиторию не подключен.",
  reconnect_needed: "Сохраненный токен не читается. Сохраните токен заново.",
  rate_limited: "Проверять можно не чаще раза в 10 секунд. Повторите чуть позже.",
  busy: "Сейчас идет много проверок. Повторите через 10 секунд.",
  owner_only: "Подключать доступ к репозиторию может только владелец.",
  client: "Доступ отключен вами.",
  format: "Формат статьи не подошел к вашему сайту. Мы настроим его заново.",
};

/** Текст причины (поле reason) доступа к репозиторию. Незнакомый код показываем как есть, без догадок. */
export function repoReasonText(code: string | null): string | null {
  if (!code) return null;
  return Object.prototype.hasOwnProperty.call(REPO_REASONS, code) ? REPO_REASONS[code] : `Причина: ${code.slice(0, 40)}.`;
}

/** Текст ошибки запроса к репозиторию: свои коды, остальное как в errorText. */
export function repoErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(REPO_REASONS, e.code)) return REPO_REASONS[e.code];
  return errorText(e);
}

/** Проекты (решение 107): свои коды сервера, остальное как в errorText. */
const PROJECT_ERRORS: Record<string, string> = {
  project_limit: "Достигнут предел сайтов в одном аккаунте (10 сайтов, где вы владелец).",
  project_exists: "Этот сайт у вас уже добавлен.",
  bad_name: "Название сайта: от 1 до 200 знаков без служебных символов.",
  bad_url: "Адрес сайта не подходит: нужен домен, например example.ru (без IP-адреса и внутренних имен).",
  project_not_found: "Этот сайт вам недоступен. Выберите другой.",
  owner_only: "Название сайта меняет только его владелец.",
  support_forbidden: "В режиме поддержки сайты не переключаются.",
};

export function projectErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(PROJECT_ERRORS, e.code)) return PROJECT_ERRORS[e.code];
  return errorText(e);
}

/** Текст причины (поле reason) доступа к WordPress. Незнакомый код показываем как есть, без догадок. */
export function wordpressReasonText(code: string | null): string | null {
  if (!code) return null;
  return WP_REASONS[code] ?? `Причина: ${code.slice(0, 40)}.`;
}

/** Код возврата, после которого на сайте клиента точно не осталось выданного нами приложения (клиент нажал отказ). Во всех остальных случаях, в том числе когда state не принят и мы не отзывали пароль сами, просим проверить профиль (решение 125). */
const NO_APP_LEFT = new Set(["rejected"]);
const APP_LEFT_HINT = "Если в профиле WordPress (раздел Application Passwords) осталась запись «Echo AI», удалите ее.";

/** Коды возврата ?wordpress=<код> после кнопки «Разрешить»: ok и тексты WP_REASONS. Незнакомый код: общий текст, значение из адреса не показываем. */
export function wordpressReturnText(code: string): { ok: boolean; text: string } {
  if (code === "ok") return { ok: true, text: "Готово: сайт разрешил доступ, мы проверили его и сохранили." };
  const text = Object.prototype.hasOwnProperty.call(WP_REASONS, code) ? WP_REASONS[code] : "Подключение не завершилось. Попробуйте еще раз или подключите вручную.";
  // сайт мог выдать приложение «Echo AI» еще до сбоя: мы пробуем удалить его сами, но если не вышло, это сделает клиент
  const admin = code === "excessive_rights" ? " Если вы вошли на сайт администратором, выйдите и войдите пользователем с ролью «Автор»." : "";
  return { ok: false, text: NO_APP_LEFT.has(code) ? text : `${text}${admin} ${APP_LEFT_HINT}` };
}

/** Текст ошибки запроса к WordPress: свои коды, остальное как в errorText. */
export function wordpressErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(WP_REASONS, e.code)) return WP_REASONS[e.code];
  return errorText(e);
}

/** Ручная публикация (Issue #317): свои коды сервера, остальное как в errorText. */
const MANUAL_REASONS: Record<string, string> = {
  paused: "Публикации на паузе. Снимите паузу на экране «Обзор», потом повторите.",
  service_hold: "Работа с вашим аккаунтом остановлена (заявка на удаление данных или статус аккаунта): ручная публикация закрыта. Напишите нам.",
  not_approved: "Эта версия статьи не утверждена. Откройте статью и утвердите ее.",
  withdrawn: "Статью сняли: опубликовать ее можно только после нового импорта.",
  not_manual: "Эта статья публикуется автоматически. Сначала выберите ручную публикацию.",
  not_pending: "Статья уже опубликована или не ждет публикации. Обновите страницу.",
  text_shown: "Текст уже выдавали: вернуть статью автоматике нельзя, чтобы не получилось два экземпляра.",
  not_takeable: "Статья уже в работе у автоматики или мы ждем проверки: ручную публикацию включить нельзя. Напишите нам.",
  invalid_url: "Нужен адрес с https:// без логина, пробелов и обратной косой черты. Для сайта: до 400 знаков, без # и utm_.",
  foreign_host: "Адрес должен быть на вашем сайте или его поддомене, а для канала на площадке этого канала.",
  secret_missing: "Текст для этого канала сейчас недоступен. Напишите нам.",
  site_not_published: "Сначала статья должна выйти на сайте.",
  variant_not_approved: "Анонс для этого канала еще не утвержден.",
  text_changed: "Текст изменился после утверждения. Откройте статью и утвердите заново.",
  not_due: "Дата выхода статьи по календарю еще не наступила: опубликовать ее можно в этот день.",
  restore_hold: "Идет проверка после восстановления данных: публикации временно остановлены. Мы напишем, когда можно продолжать.",
  baseline_missing: "Мы еще не сняли исходные показатели вашего сайта: без них первую статью выпускать нельзя. Напишите нам или подождите.",
  baseline_unsealed: "Исходные показатели вашего сайта еще не зафиксированы: первую статью выпускать нельзя. Напишите нам или подождите.",
  variant_invalid: "Анонс нельзя собрать. Напишите нам.",
};
/** Причина, по которой ручное действие сейчас недоступно (поле reason строки): тот же словарь, что у ошибок. */
export function manualReasonText(code: string): string {
  return Object.prototype.hasOwnProperty.call(MANUAL_REASONS, code) ? MANUAL_REASONS[code] : `Сейчас недоступно (код: ${code.slice(0, 40)}).`;
}
export function manualErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(MANUAL_REASONS, e.code)) return MANUAL_REASONS[e.code];
  if (e instanceof ApiRequestError && e.code === "owner_only") return "Публикацию отмечает только владелец кабинета.";
  return errorText(e);
}

export function authErrorText(code: string | null): string | null {
  if (!code) return null;
  return AUTH_ERRORS[code] ?? `Не удалось войти (код: ${code.slice(0, 40)}). Попробуйте еще раз.`;
}

/** Понятный текст ошибки запроса. Секреты и тела ответов не показываем. */
export function errorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "owner_only") return "Подключение и сайт меняет только владелец клиента. Попросите его выполнить это действие.";
    if (e.code === "yandex_unavailable") return "Яндекс сейчас не отвечает. Ваше подключение не изменилось: повторите через минуту.";
    if (e.code === "storage_unavailable") return "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже или напишите нам.";
    if (e.code === "rate_limited") return "Поиск уже запускали пару секунд назад. Подождите 15 секунд и повторите.";
    if (e.code === "webmaster_rate_limited") return "Вебмастер уже запрашивали несколько секунд назад. Подождите 10 секунд и повторите.";
    if (e.code === "yandex_rate_limited") return "Яндекс просит подождать: слишком много запросов. Повторите позже.";
    if (e.code === "webmaster_forbidden") return "Яндекс не разрешил менять Вебмастер с текущим доступом. Подключение работает; нужно отдельное разрешение добавить сайт.";
    if (e.code === "bad_blog_url") return "Адрес раздела не подходит: нужен адрес страницы раздела на вашем сайте, например ваш-сайт.ru/blog/, без знаков ? и #.";
    if (e.code === "blog_url_other_site") return "Раздел должен быть на вашем сайте. Если статьи выходят на поддомене, выберите вариант «На поддомене».";
    if (e.code === "blog_active") return "Сейчас статьи выходят в вашем блоге на поддомене. Чтобы они выходили в разделе сайта, сначала выключите блог: кнопка «Выключить блог» в его карточке.";
    if (e.code === "repo_active") return "Сейчас статьи выходят запросом на слияние в репозиторий сайта. Чтобы они выходили на поддомене, сначала отключите доступ к репозиторию: кнопка «Отключить» в карточке доступа.";
    if (e.code === "place_path") return "Вы ответили, что статьи выходят в разделе сайта, поэтому блог на поддомене не подключаем. Если нужен блог, сначала поменяйте ответ на «На поддомене».";
    if (e.code === "place_blog") return "Вы ответили, что статьи выходят на поддомене, поэтому репозиторий сайта не подключаем. Если статьи выходят в разделе сайта, сначала поменяйте ответ.";
    if (e.code === "blog_url_needed") return "Укажите адрес раздела, например ваш-сайт.ru/blog/.";
    if (e.code === "reason_required") return "Укажите причину паузы.";
    if (e.code === "reason_too_long") return "Причина слишком длинная: до 500 символов.";
    if (e.code === "already_paused") return "Публикации уже на паузе.";
    if (e.code === "not_paused") return "Пауза уже снята.";
    if (e.code === "paused_by_other") return "Паузу поставил другой владелец клиента. Снять ее может он или администратор Echo AI.";
    if (e.code === "paused_by_admin") return "Паузу поставил администратор Echo AI. Снять ее можем только мы: напишите нам.";
    if (e.code === "no_site") return "Сначала сохраните адрес сайта на первом шаге.";
    if (e.code === "no_host") return "Сначала добавьте сайт в Вебмастер или выберите его в списке.";
    if (e.code === "hosts_limit") return "В вашем Вебмастере достигнут предел числа сайтов. Уберите лишний сайт в Вебмастере и повторите.";
    if (e.code === "host_not_found") return "Этого сайта уже нет в вашем Вебмастере. Добавьте его заново.";
    if (e.code === "verification_not_ready") return "Яндекс еще не выдал код подтверждения. Подождите минуту и нажмите «Проверить права».";
    if (e.code === "placement_failed") return "Не получилось разместить код на сайте. Разместите его сами по инструкции и повторите проверку.";
    if (e.code === "bad_url") return "Яндекс не принял адрес сайта. Проверьте адрес на первом шаге.";
    if (e.code === "bad_method") return "Выберите способ подтверждения из списка.";
    if (e.code === "host_mismatch") return "Выбранный сайт Вебмастера не совпадает с адресом вашего сайта. Выберите сайт с тем же адресом.";
    if (e.code === "site_changed") return "Данные сайта изменились, обновите страницу и повторите.";
    // Привязка ресурса аналитики (Issue #494): сервер сверяет ресурс с сайтом клиента и с другими проектами этого же аккаунта.
    if (e.code === "resource_mismatch") return "Этот ресурс относится к другому сайту. Выберите подходящий из списка.";
    if (e.code === "resource_in_other_project") return "Этот ресурс уже подключен к другому вашему сайту. Выберите другой ресурс или сначала отключите его в том проекте.";
    if (e.code === "resource_unverifiable") return "Не удалось проверить принадлежность, попробуйте через минуту.";
    // Постоянная причина (Issue #494): у подключения Google нет права на Analytics, повтор через минуту не поможет.
    if (e.code === "ga4_not_granted") return "Доступ к Google Analytics не выдан. Откройте «Подключения» и дайте доступ заново, отметив Analytics.";
    if (e.code === "yandex_bad_reply") return "Яндекс ответил неожиданно. Повторите позже или напишите нам.";
    if (e.code === "not_connected") return "Яндекс еще не подключен. Подключите его в настройках.";
    if (e.code === "reconnect_needed") return "Доступ к Яндексу нужно выдать заново. Подключите его в настройках.";
    if (e.code === "consent_required") return "Нужно согласие на обработку персональных данных.";
    if (e.code === "busy") return "Сервер сейчас занят. Попробуйте через минуту.";
    if (e.code === "oauth_failed") return "Вход через Яндекс сейчас недоступен. Попробуйте позже.";
    if (e.code === "no_client") return "Для вашего аккаунта не найдено рабочее пространство. Напишите нам.";
    if (e.code === "bad_login_url") return "Сервер вернул неожиданный адрес входа. Мы его не открываем. Напишите нам.";
    if (e.code === "network") return "Нет связи с сервером. Проверьте интернет и повторите.";
    if (e.code === "totp_required") return "Нужен код из приложения. Обновите страницу, чтобы ввести его.";
    if (e.code === "totp_setup_required") return "Сначала подключите приложение для кодов. Обновите страницу.";
    if (e.status === 401) return "Сессия закончилась. Войдите заново.";
    if (e.status === 403) return "Нет прав на это действие.";
    if (e.status === 422 || e.status === 400) return "Проверьте введенные данные.";
    if (e.status >= 500) return "Сервер не смог выполнить запрос. Повторите чуть позже.";
    return `Не получилось (код: ${e.code}).`;
  }
  return "Не получилось. Повторите чуть позже.";
}

/** Ошибки выбора целей-заявок Метрики (Issue #603): свои коды, остальное как в errorText. */
const LEAD_GOALS_ERRORS: Record<string, string> = {
  counter_not_selected: "Сначала выберите счетчик Метрики в «Подключениях».",
  bad_goals: "Отмечено слишком много целей или список целей испорчен. Обновите страницу.",
  site_changed: "Счетчик или сайт изменились, пока вы выбирали. Обновите список целей и отметьте заново.",
  rate_limited: "Яндекс запрашивали несколько секунд назад (список целей или поиск счетчиков). Подождите 15 секунд и повторите.",
};
export function leadGoalsErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(LEAD_GOALS_ERRORS, e.code)) return LEAD_GOALS_ERRORS[e.code];
  return errorText(e);
}

/** Ошибки запросов к Google: свои коды, остальное как в errorText (его тексты про Яндекс сюда не подходят). */
const GOOGLE_ERRORS: Record<string, string> = {
  not_configured: "Подключение Google сейчас недоступно. Попробуйте позже.",
  oauth_failed: "Подключение к Google сейчас недоступно. Попробуйте позже.",
  google_unavailable: "Google сейчас не отвечает. Ваше подключение не изменилось: повторите через минуту.",
  not_connected: "Google не подключен. Подключите его на этом шаге или в настройках.",
  reconnect_needed: "Доступ к Google нужно выдать заново. Подключите Google заново.",
  rate_limited: "Поиск уже запускали несколько секунд назад. Подождите несколько секунд и повторите.",
  no_site: "Сначала сохраните адрес сайта на первом шаге.",
  host_mismatch: "Выбранный сайт Search Console не совпадает с адресом вашего сайта. Выберите сайт с тем же адресом.",
  bad_gsc_site: "Этот адрес сайта Search Console не подходит. Выберите сайт из списка.",
  bad_property: "Этот номер ресурса GA4 не подходит. Выберите ресурс из списка.",
};
export function googleErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(GOOGLE_ERRORS, e.code)) return GOOGLE_ERRORS[e.code];
  return errorText(e);
}

/** Ошибки блога на поддомене (/api/blog). Коды блога показываем словами, остальные отдаем общему разбору. */
const BLOG_ERRORS: Record<string, string> = {
  bad_host: "Адрес блога не подходит: нужен адрес вида blog.ваш-сайт.ru (или одно слово латиницей, например blog). Сам адрес сайта, www и адрес с косой чертой нельзя.",
  host_not_subdomain: "Адрес блога должен заканчиваться адресом вашего сайта, например blog.ваш-сайт.ru.",
  host_reserved: "Этот домен занят самим Echo AI. Выберите поддомен своего сайта.",
  host_taken: "Этот адрес уже подтвердил другой клиент. Задайте другой адрес блога или напишите нам, если домен ваш.",
  bad_description: "Описание блога: до 160 знаков, без угловых скобок и управляющих символов.",
  bad_counter: "Номер счетчика Метрики: только цифры, от 4 до 12.",
  bad_indexable: "Выберите, показывать ли блог поисковикам.",
  no_blog: "Блог еще не подключен: сначала нажмите «Подключить блог».",
  conflict: "Настройки блога меняли одновременно. Обновите страницу и повторите.",
};
export function blogErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "rate_limited") return "Проверку уже запускали несколько секунд назад. Подождите 10 секунд и повторите.";
    if (BLOG_ERRORS[e.code]) return BLOG_ERRORS[e.code];
  }
  return errorText(e);
}

/** Возврат с подключения Яндекса: ?connect_error=<код>. Незнакомый код показываем как есть. */
const CONNECT_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Яндексе. Без него мы не увидим Метрику и Вебмастер.",
  scopes_missing: "Яндекс выдал не все права: нужны чтение Метрики и Вебмастера. Подключите еще раз и отметьте оба права.",
  session_expired: "Время подключения вышло. Начните еще раз.",
  storage: "Хранилище доступов временно недоступно. Подключение не изменилось: повторите позже.",
  oauth_failed: "Подключение к Яндексу не удалось. Повторите позже.",
};
export function connectErrorText(code: string | null): string | null {
  if (!code) return null;
  return CONNECT_ERRORS[code] ?? `Не удалось подключить Яндекс (код: ${code.slice(0, 40)}).`;
}

/** Код сбоя одного источника в ответе discover (token_rejected, unavailable) в понятный текст. */
export function sourceErrorText(code: string): string {
  if (code === "token_rejected") return "Яндекс отклонил доступ. Подключите Яндекс заново в настройках.";
  if (code === "unavailable") return "Яндекс не ответил. Повторите поиск через минуту.";
  return `Не удалось получить данные (код: ${code.slice(0, 40)}).`;
}

/** Время ожидания простыми словами: «45 секунд», «2 минуты». */
export function waitText(sec: number): string {
  const s = Math.max(1, Math.ceil(sec));
  if (s < 60) return `${s} ${plural(s, "секунду", "секунды", "секунд")}`;
  const m = Math.ceil(s / 60);
  return `${m} ${plural(m, "минуту", "минуты", "минут")}`;
}
function plural(n: number, one: string, few: string, many: string): string {
  const a = n % 100;
  const b = n % 10;
  if (a >= 11 && a <= 14) return many;
  if (b === 1) return one;
  if (b >= 2 && b <= 4) return few;
  return many;
}

/**
 * Ошибки входа и привязки по почте (docs: контракт /auth/email/* и /api/account/*). Коды сервера: bad_email, bad_code (с attempts_left),
 * code_expired, rate_limited (с retry_after), email_login_disabled, signup_closed, disabled, use_yandex, reauth_required, same_email,
 * merge_needs_support, already_linked.
 */
export function emailErrorText(e: unknown, opts: { googleHint?: boolean } = {}): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "bad_email":
        return "Проверьте адрес почты: он должен быть вида name@example.ru.";
      case "consent_required":
        return "Нужно согласие на обработку персональных данных.";
      case "bad_code": {
        const n = e.data.attempts_left;
        if (n === undefined) return "Код не подошел. Проверьте цифры в письме.";
        if (n <= 0) return "Код не подошел, попытки кончились. Запросите новый код.";
        return `Код не подошел. ${n % 10 === 1 && n % 100 !== 11 ? "Осталась" : "Осталось"} ${n} ${plural(n, "попытка", "попытки", "попыток")}.`;
      }
      case "code_expired":
        return "Код больше не действует: он истек, уже использован, попытки кончились, или письмо запрошено в другом браузере. Запросите новый код.";
      case "rate_limited":
        return e.data.retry_after !== undefined ? `Слишком часто. Повторите через ${waitText(e.data.retry_after)}.` : "Слишком часто. Повторите через минуту.";
      case "email_login_disabled":
        return "Вход по почте сейчас выключен. Войдите через Яндекс ID.";
      case "signup_closed":
        return "Регистрация сейчас закрыта. Если вам обещали доступ, напишите нам.";
      case "disabled":
        return "Этот аккаунт отключен. Напишите нам, если это ошибка.";
      case "use_yandex":
        return "В этот аккаунт входят только через Яндекс ID.";
      case "reauth_required":
        return "Способ входа можно менять только в первые 10 минут после входа. Выйдите, войдите снова и повторите. Если вы админ с приложением для кода, подтвердите вход кодом в «Защите входа».";
      case "same_email":
        return "Эта почта уже привязана к вашему аккаунту.";
      case "merge_needs_support":
        // Подсказку про Google показываем, только если Google в кабинете есть: иначе она сбивает с толку.
        return `Эта почта занята другим аккаунтом, где уже есть данные. Напишите в поддержку, объединим вручную.${opts.googleHint ? ` ${GOOGLE_MERGE_HINT}` : ""}`;
      case "already_linked":
        return "Яндекс ID уже привязан к этому аккаунту.";
    }
  }
  return errorText(e);
}

/** Возврат с привязки Яндекс ID: ?link_error=<код>. Незнакомый код показываем как есть. */
const LINK_ERRORS: Record<string, string> = {
  denied: "Вы не дали доступ в Яндексе. Яндекс ID не привязан.",
  already_linked: "Этот Яндекс ID уже привязан к другому входу. Выберите другой Яндекс ID или напишите нам.",
  merge_needs_support: "Этот Яндекс ID уже используется в аккаунте с данными. Напишите в поддержку, объединим вручную.",
  session_expired: "Время привязки вышло. Начните еще раз.",
  oauth_failed: "Привязать Яндекс ID не получилось. Повторите позже.",
  disabled: "Этот аккаунт отключен. Напишите нам, если это ошибка.",
};
export function linkErrorText(code: string | null, opts: { googleHint?: boolean } = {}): string | null {
  if (!code) return null;
  const text = LINK_ERRORS[code] ?? `Не удалось привязать Яндекс ID (код: ${code.slice(0, 40)}).`;
  return code === "merge_needs_support" && opts.googleHint ? `${text} ${GOOGLE_MERGE_HINT}` : text;
}
