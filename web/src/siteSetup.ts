// Карточка «Настройка сайта» (Issue #1207): тексты и выбор главного действия. Чистые функции, экран только показывает.
//
// Сервер отдает коды причин, слова здесь. На экране одна главная кнопка: ее дает первая причина, где от человека что-то
// нужно. В тексты для разработчика и ИИ попадают только код счетчика и код подтверждения: после установки они видны
// всем в коде страницы. Паролей, ключей и доступов в них нет.
import { ApiRequestError, type Me, type SiteSetup, type SiteSetupAction, type SiteSetupChannel, type SiteSetupNeed, type SiteSetupOp, type SiteSetupStep } from "./api/types";
import { ACCESS_INVITE_PATH } from "./accessLink";
import { errorText, waitText } from "./errors";
import { GUIDE, guideUrl } from "./guides";
import type { Tone } from "./ui/kit";

/** Отдельное согласие: счетчик создается, хотя на сайте может стоять чужой. */
export const COUNTER_NEW = "counter_new";
export const INSTALL_REPO = "install_repo";
export const INSTALL_BLOG = "install_blog";
/** Сотрудник подтвердил, что доступ по ссылке дал сам клиент. Относится к подключенному сейчас аккаунту, помнит это сервер. */
export const ACCOUNT_CHECKED = "account_checked";

export const STEPS: { id: SiteSetupStep; title: string; wait: string }[] = [
  { id: "counter", title: "Счетчик посещений Яндекс Метрики", wait: "найдем в аккаунте Яндекса или создадим" },
  { id: "webmaster", title: "Сайт подтвержден в Яндекс Вебмастере", wait: "добавим сайт и подтвердим, что он ваш" },
  { id: "code", title: "Счетчик работает на сайте", wait: "поставим сами, если к сайту есть доступ, иначе покажем, что вставить" },
  { id: "data", title: "Данные о посещениях идут", wait: "проверяем сами, обычно в течение суток после установки" },
];

/** Слова этого экрана без терминов (отчет TERO): их видит и сотрудник, которому объяснять клиенту. */
export const WORDS: [string, string][] = [
  ["Яндекс Метрика", "сервис Яндекса, который считает, сколько людей зашло на сайт и откуда"],
  ["Счетчик", "небольшой код Метрики на сайте. Посетители его не видят"],
  ["Яндекс Вебмастер", "сервис Яндекса, который показывает, как сайт виден в поиске"],
  ["Код подтверждения (метатег)", "невидимая строка на сайте, по которой Яндекс понимает, что сайт ваш"],
  ["Поддомен", "отдельный адрес внутри вашего домена, например blog.ваш-сайт.ru. На нем может жить блог"],
];

export type NeedAct =
  | { kind: "yandex"; label: string }
  | { kind: "to"; label: string; to: string }
  | { kind: "href"; label: string; href: string }
  | { kind: "plugin"; label: string }
  | { kind: "start"; label: string; add?: string }
  | { kind: "choose" }
  | { kind: "check"; label: string }
  | { kind: "closed"; label: string; number: number }
  | null;

export interface NeedText {
  title: string;
  text: string;
  act: NeedAct;
  /** Показать готовый код и шаги под движок сайта. */
  code?: boolean;
  /** Показать шаги установки плагина. */
  plugin?: boolean;
  /** Показать номер счетчика и код подтверждения для полей плагина. */
  fields?: boolean;
  /** Ссылка рядом с главной кнопкой. */
  link?: { label: string; href: string };
  /** Вторая кнопка «Запрос закрыт»: номер запроса, который человек закрыл сам. */
  closed?: number;
}

/** Что с номером в блоге: одни слова до запуска и во время настройки. */
export const blogLag = (s: SiteSetup): string => `В блоге стоит прежний счетчик № ${s.blog_counter}, а для сайта выбран № ${s.values.counter_id}. Прежний номер поставили мы: посещения блога пока идут в него.`;

const CHECK: NeedAct = { kind: "check", label: "Проверить сейчас" };
const ACCESS = "/connect?step=access";
/** Карточка «Запросить доступы у клиента»: новый доступ по ссылке дает клиент, а не сотрудник своим аккаунтом. */
const ASK_CLIENT: NeedAct = { kind: "to", label: "Запросить доступ", to: ACCESS_INVITE_PATH };

/** Почему запрос в репозиторий не отправлен: коды сервера, остальное общими словами. */
const REPO_REASON: Record<string, string> = {
  pr_closed: "Запрос с кодом закрыли без принятия, второй раз мы его не отправляем.",
  template_unclear: "Мы не нашли в репозитории один общий шаблон страниц, поэтому менять файлы не стали.",
  template_has_block: "В шаблоне уже есть вставка Echo AI, второй раз мы ее не добавляем.",
  forbidden: "У доступа к репозиторию нет права предлагать изменения.",
};

/** Счетчик на сайте может уже стоять там, где его не видно: код не выдаем, пока человек не посмотрит. */
const MAYBE_THERE: Record<string, string> = {
  not_determined: "На сайте есть тег-менеджер, и счетчик может стоять внутри него: этого снаружи не видно.",
  hidden: "Раньше посещения по этому счетчику шли, хотя его кода на главной странице не было видно: он мог подключаться отдельным файлом. Сейчас посещений нет.",
  truncated: "Главная страница очень большая, и целиком мы ее не прочитали: счетчик может стоять в той части, которую мы не видели.",
};

/** Слова и действие для одной причины. Незнакомый код: общий текст без выдумок. */
export function needText(n: SiteSetupNeed, s: SiteSetup): NeedText {
  const offered = (code: string) => s.offer.actions.some((a) => a.code === code);
  const agreed = (code: string) => s.consent?.actions.includes(code) === true;
  switch (n.code) {
    case "connect_yandex":
      if (n.link) return { title: "Ждем, когда клиент подтвердит доступ", text: "Ссылка для клиента действует. Как только он подтвердит доступ к Яндексу, настройка продолжится сама. Как идет подтверждение, видно в карточке «Запросить доступы у клиента».", act: null };
      return { title: "Подключите Яндекс", text: "Без доступа к Яндексу мы не увидим счетчик и сайт в Вебмастере. Если счетчик и сайт на аккаунте другого человека, отправьте ему ссылку для доступа с этого экрана.", act: { kind: "yandex", label: "Подключить Яндекс" } };
    case "check_account":
      return { title: "Проверьте, что доступ дал клиент", text: "Доступ к Яндексу дан по ссылке, но прав на этот сайт у аккаунта не видно, а открыть ссылку мог не только клиент. Спросите его, он ли подтвердил доступ: владелец этого аккаунта получит права на сайт в Вебмастере.", act: { kind: "start", label: "Это аккаунт клиента", add: ACCOUNT_CHECKED } };
    case "reconnect_yandex":
      if (n.link) return { title: "Попросите клиента дать доступ заново", text: "Доступ к Яндексу по ссылке перестал работать. Попросите клиента войти еще раз по прежней ссылке, а если она уже не действует, отправьте новую. Настройка продолжится сама.", act: ASK_CLIENT };
      return { title: "Дайте доступ к Яндексу заново", text: "Яндекс больше не принимает прежний доступ. Настройка продолжится сама, как только вы его вернете.", act: { kind: "yandex", label: "Дать доступ заново" } };
    case "grant_counter_write":
      if (n.link) return { title: "Попросите клиента разрешить счетчик", text: "Счетчика для сайта в аккаунте клиента нет, а создать его клиент пока не разрешил. Отправьте новую ссылку: на ее странице он нажмет «Разрешить и войти» и оставит отметку об изменении Метрики.", act: ASK_CLIENT };
      return { title: "Разрешите создать счетчик", text: "Подходящего счетчика в вашем аккаунте нет, а права создать его у нас пока нет. На странице Яндекса отметьте право на изменение Метрики.", act: { kind: "yandex", label: "Дать это право" } };
    case "grant_webmaster":
      if (n.link) return { title: "Попросите клиента разрешить Вебмастер", text: "Яндекс не дает добавить и подтвердить сайт с доступом, который дал клиент. Отправьте новую ссылку: на ее странице он нажмет «Разрешить и войти», а у Яндекса отметит права Вебмастера.", act: ASK_CLIENT };
      return { title: "Разрешите работать с Вебмастером", text: "Яндекс не дает добавить и подтвердить сайт с текущим доступом. На странице Яндекса отметьте права Вебмастера.", act: { kind: "yandex", label: "Дать это право" } };
    case "write_consent":
      return { title: "Нужно разрешение клиента", text: `Доступ по ссылке дан только на просмотр. Отправьте клиенту новую ссылку: на ее странице он разрешит добавить сайт в свой Вебмастер${offered("counter_create") ? " и создать счетчик" : ""}.`, act: ASK_CLIENT };
    case "choose_counter":
      if (n.reason === "inactive") return { title: "Проверьте, ваш ли это счетчик", text: "В коде сайта есть вставка с этим номером, но она не работает, а в Метрике счетчик заведен для другого адреса. Если сайт считает именно он, выберите его. Если нет, уберите эту вставку с сайта: тогда мы подберем подходящий счетчик или предложим создать новый.", act: { kind: "choose" } };
      return { title: "Выберите счетчик", text: "Подходит несколько счетчиков из подключенного аккаунта. Выберите тот, что стоит на сайте.", act: { kind: "choose" } };
    case "counter_in_other_project":
      return { title: "Этот счетчик уже занят другим вашим сайтом", text: "Один счетчик подключается к одному сайту. Отключите его у другого сайта или укажите здесь другой.", act: { kind: "to", label: "Выбрать другой счетчик", to: "/connect?step=metrika" } };
    case "create_counter":
      if (n.reason === "consent") return { title: "Разрешите создать счетчик", text: "Подходящего счетчика в подключенном аккаунте Яндекса нет. Мы создадим его сами, если вы разрешите это в списке ниже." + (n.link ? " Если клиент еще не дал на это право, следом попросим отправить ему новую ссылку." : ""), act: null };
      if (n.link && n.reason !== "list_full")
        return { title: "Попросите клиента создать счетчик", text: `Счетчика для сайта ${s.host} в аккаунте клиента нет. Отправьте ему инструкцию, адрес сайта пусть укажет такой: ${s.host}. Дальше мы найдем счетчик сами.`, act: { kind: "to", label: "Открыть инструкцию", to: guideUrl(GUIDE.metrikaCreate) } };
      return n.reason === "list_full"
        ? { title: "Укажите счетчик сами", text: "В подключенном аккаунте очень много счетчиков, и весь список мы не видим. Чтобы не создать лишний, выберите нужный.", act: { kind: "to", label: "Указать счетчик", to: "/connect?step=metrika" } }
        : { title: "Создайте счетчик в Яндекс Метрике", text: `Счетчика для сайта ${s.host} в вашем аккаунте нет. Создайте его по инструкции, адрес сайта укажите такой: ${s.host}. Дальше мы найдем его сами.`, act: { kind: "to", label: "Открыть инструкцию", to: guideUrl(GUIDE.metrikaCreate) } };
    case "foreign_counter":
    case "counter_maybe": {
      const text =
        n.code === "foreign_counter"
          ? `На сайте уже стоит счетчик, но в ${n.link ? "аккаунте клиента" : "вашем аккаунте"} его нет: возможно, его завел прежний подрядчик. Попросите его дать доступ или заведите новый счетчик. Старый останется на месте, прошлые данные в новый не перейдут.`
          : "На сайте видны следы Метрики, но номер счетчика мы не прочитали. Возможно, он стоит в другом аккаунте. Найдите его или заведите новый.";
      return offered(COUNTER_NEW)
        ? { title: "На сайте может стоять чужой счетчик", text, act: { kind: "start", label: "Создать новый счетчик", add: COUNTER_NEW } }
        : { title: "На сайте может стоять чужой счетчик", text, act: { kind: "to", label: "Что делать с чужим счетчиком", to: guideUrl(GUIDE.foreignAccount) } };
    }
    case "counter_shared":
      return offered(COUNTER_NEW)
        ? { title: "Сайт уже считает общий счетчик клиента", text: "В аккаунте клиента есть счетчик другого сайта, к которому добавлен и этот. Мы его не берем: в нем данные чужих для проекта страниц. Можно создать для этого сайта отдельный счетчик, общий останется на месте.", act: { kind: "start", label: "Создать новый счетчик", add: COUNTER_NEW } }
        : { title: "Сайт уже считает общий счетчик клиента", text: `В аккаунте клиента есть счетчик другого сайта, к которому добавлен и этот. Мы его не берем: в нем данные чужих для проекта страниц. Попросите клиента создать отдельный счетчик, адрес сайта пусть укажет такой: ${s.host}.`, act: { kind: "to", label: "Открыть инструкцию", to: guideUrl(GUIDE.metrikaCreate) } };
    case "site_closed":
      return { title: "Сайт не открылся для проверки", text: "Мы не смогли прочитать главную страницу, поэтому ничего на нем не меняем. Проверьте, что сайт открывается без пароля и заглушки. Мы зайдем еще раз сами.", act: CHECK };
    case "counter_failed":
      return { title: "Счетчик не создался", text: n.link ? "Яндекс не принял запрос, счетчика нет. Можно повторить или попросить клиента создать счетчик в своем аккаунте." : "Яндекс не принял запрос, счетчика нет. Можно повторить или создать его самому.", act: { kind: "start", label: "Повторить" } };
    case "counter_unknown":
      return { title: "Проверяем, создался ли счетчик", text: "Яндекс не ответил вовремя. Второй счетчик мы не создаем: сначала смотрим, появился ли первый. Делать ничего не нужно.", act: null };
    case "counter_no_access":
      return { title: "Счетчик больше не доступен", text: "Счетчик, выбранный для сайта, не виден в подключенном аккаунте. Верните доступ к нему или выберите другой.", act: { kind: "to", label: "Выбрать счетчик", to: "/connect?step=metrika" } };
    case "webmaster_limit":
      return { title: "В Вебмастере достигнут предел числа сайтов", text: "Уберите лишний сайт в Яндекс Вебмастере, затем вернитесь сюда.", act: CHECK };
    case "webmaster_other_code":
      if (n.empty_tag) return { title: "Уберите пустой код подтверждения", text: "На главной странице есть строка yandex-verification без кода, из-за нее Яндекс может не увидеть нужную. Удалите пустую строку. Если кода ниже на странице нет, вставьте его вместо нее.", act: CHECK, code: true };
      return { title: "На сайте стоит другой код подтверждения", text: "Яндекс ждет новый код, а на главной странице остался прежний. Замените его на этот.", act: CHECK, code: true };
    case "add_webmaster":
      return { title: "Добавьте сайт в Яндекс Вебмастер", text: "Подтвержденного сайта в вашем аккаунте нет. Добавьте его по инструкции, мы увидим это сами.", act: { kind: "to", label: "Открыть инструкцию", to: guideUrl(GUIDE.webmasterVerify) } };
    case "install_code":
      if (n.reason === "other_site")
        return { title: "Счетчик заведен для другого адреса", text: `Счетчик № ${s.values.counter_id} в Метрике относится к другому адресу, а его работающего кода на сайте ${s.host} не видно. Визиты могли прийти с того адреса, поэтому мы их не засчитываем и код сами не ставим. Если сайт считает именно этот счетчик, добавьте в его настройках в Метрике адрес ${s.host}. Если нет, выберите другой.`, act: { kind: "to", label: "Выбрать другой счетчик", to: "/connect?step=metrika" } };
      if (n.reason === "site_unknown")
        return { title: "Укажите адрес сайта у счетчика", text: `Мы не видим, для какого адреса заведен счетчик № ${s.values.counter_id}, поэтому сами его на сайт не ставим и чужие визиты за ваши не принимаем. Откройте в Метрике его настройки и проверьте, что адрес сайта указан: ${s.host}. Если это счетчик другого сайта, выберите другой.`, act: { kind: "to", label: "Выбрать другой счетчик", to: "/connect?step=metrika" } };
      if (n.reason === "inactive" || n.reason === "unread") {
        const tag = !s.steps.webmaster && s.values.verification_tag ? ` Для Вебмастера проверьте еще строку в head: ${s.values.verification_tag}` : "";
        if (n.reason === "unread")
          return { title: "Проверьте счетчик, который уже стоит на сайте", text: `На сайте уже есть код Метрики, но номер счетчика мы прочитать не смогли: он задан не в самом коде. Чтобы не поставить счетчик дважды, сами мы код не добавляем. Посмотрите номер на сайте или спросите того, кто его ведет. Если это № ${s.values.counter_id}, ничего не вставляйте: данные мы увидим сами. Если номер другой, на сайт нужен и счетчик № ${s.values.counter_id}: его код есть в Метрике, раздел «Настройка», вкладка «Счетчик».${tag}`, act: CHECK };
        return { title: "Проверьте, включается ли счетчик", text: `Номер счетчика есть в коде сайта, но работающего скрипта с ним на главной странице не видно: так бывает, когда счетчик включают после согласия посетителя или его первого действия на странице, а также когда он отключен. Второй раз код не вставляйте. Включается позже: данные мы увидим сами после посещения сайта с принятыми cookie. Отключен: включите эту вставку.${tag}`, act: CHECK };
      }
      if (n.reason && MAYBE_THERE[n.reason]) {
        const tag = askTag(s);
        return { title: "Проверьте, стоит ли счетчик на сайте", text: `${MAYBE_THERE[n.reason]} Посмотрите, есть ли на сайте счетчик № ${s.values.counter_id}. Есть: второй раз не ставьте, данные мы увидим сами. Нет: возьмите его код в Метрике, раздел «Настройка», вкладка «Счетчик», и поставьте один раз.${tag ? " Код подтверждения для Вебмастера можно поставить уже сейчас." : ""}${tag && n.empty_tag ? " " + EMPTY_TAG.trim() : ""}`, act: CHECK, code: tag };
      }
      if (n.reason === "in_template")
        return { title: "Опубликуйте изменения сайта", text: "В репозитории уже есть код Метрики или подтверждения Вебмастера, а на сайте его не видно. Второй раз мы его не добавляем. Проверьте, что последняя сборка сайта опубликована и что этот код не отключен. Дальше мы увидим его сами.", act: CHECK };
      if (n.reason === "metrika_silent" && !s.steps.code)
        return { title: "Метрика пока не отвечает", text: `Мы не смогли узнать, идут ли посещения по счетчику № ${s.values.counter_id}, поэтому код счетчика пока не предлагаем: он мог уже стоять. Проверим еще раз сами.${s.steps.webmaster || !s.values.verification_tag ? "" : " Код подтверждения для Вебмастера можно поставить уже сейчас."}`, act: CHECK, code: !s.steps.webmaster && Boolean(s.values.verification_tag) };
      // счетчик на сайте уже работает, не хватает одного метатега: «поставьте счетчик» дало бы второй
      const onlyTag = !counterMissing(s) && !s.steps.webmaster && Boolean(s.values.verification_tag);
      if (s.channel === "repo" && offered(INSTALL_REPO) && !agreed(INSTALL_REPO) && !(n.reason && REPO_REASON[n.reason]))
        return { title: onlyTag ? TAG_TITLE : "Поставьте счетчик на сайт", text: (onlyTag ? (noAccess(s) ? "" : "Счетчик на сайте уже есть, ") + (noAccess(s) ? "Не" : "не") + " хватает только кода подтверждения для Яндекс Вебмастера. " : "") + "Мы можем предложить изменение в репозитории сайта: на сайт оно попадет, только когда вы его примете. Или вставьте код сами.", act: { kind: "start", label: "Отправить запрос в репозиторий", add: INSTALL_REPO }, code: true };
      if (onlyTag)
        return { title: TAG_TITLE, text: (noAccess(s) ? "" : "Счетчик на сайте уже есть, второй раз его не вставляйте. ") + (n.empty_tag ? EMPTY_TAG : "") + "Не хватает только метатега: по этой невидимой строке Яндекс Вебмастер поймет, что сайт ваш. Это работа того, кто ведет сайт. Есть вход в сайт: вставьте строку сами. Нет: отправьте задание. Установку мы заметим сами.", act: CHECK, code: true };
      return { title: "Поставьте счетчик на сайт", text: [n.reason && REPO_REASON[n.reason], n.empty_tag && EMPTY_TAG.trim(), "Это работа того, кто ведет сайт. Есть вход в сайт: вставьте готовый код сами. Нет: отправьте задание. Установку мы заметим сами."].filter(Boolean).join(" "), act: CHECK, code: true };
    case "install_plugin":
      return { title: "Поставьте плагин Echo AI на WordPress", text: n.connected ? "Доступ к сайту есть, не хватает только плагина. Номер счетчика мы передадим ему сами." : "Плагин поставит на сайт счетчик и код подтверждения, менять тему не придется.", act: { kind: "plugin", label: "Скачать плагин" }, plugin: true, fields: !n.connected, code: !n.connected };
    case "allow_plugin":
      return { title: "Разрешите плагину принимать номера", text: "Плагин стоит, но изменения для него закрыты. В админке сайта откройте «Настройки», «Echo AI Connect» и в поле «Кому разрешить заполнять эти поля» выберите пользователя, доступ которого подключен в кабинете.", act: CHECK };
    case "plugin_blocked":
      return { title: "Впишите номера в плагин сами", text: "Сайт не дает нам записать номера в плагин: обычно мешает защита сайта или хостинга. Откройте на сайте «Настройки», «Echo AI Connect» и впишите значения ниже. Мы и сами будем пробовать снова.", act: CHECK, fields: true };
    case "plugin_other_values":
      return { title: "В плагине стоят другие номера", text: "Мы не затираем то, что вписал человек. Откройте на сайте «Настройки», «Echo AI Connect» и замените номера на эти или очистите поля.", act: CHECK, fields: true };
    case "reconnect_wordpress":
      return { title: "Верните доступ к WordPress", text: "Сайт не принял прежний доступ. Подключите его заново, настройка продолжится сама.", act: { kind: "to", label: "Подключить WordPress", to: ACCESS } };
    case "reconnect_repo": {
      const sent = !n.url ? "" : n.outdated ? " Прежний наш запрос уже не нужен: не принимайте его. После подключения мы закроем его сами, а если закроете вы, нажмите «Запрос закрыт»." : " Наш запрос с кодом уже в репозитории. Если он еще открыт, можно принять его, не дожидаясь подключения. Если вы его уже закрыли, нажмите «Запрос закрыт».";
      return { title: "Верните доступ к репозиторию", text: "Сейчас доступа к репозиторию у нас нет. Подключите его заново, настройка продолжится сама." + sent, act: { kind: "to", label: "Подключить репозиторий", to: ACCESS }, link: n.url ? { label: "Открыть запрос", href: n.url } : undefined, closed: n.url ? n.number : undefined };
    }
    case "blog_old_counter":
      return { title: "Разрешите заменить счетчик в блоге", text: `${blogLag(s)} Заменим его, как только вы разрешите.`, act: { kind: "start", label: "Разрешить замену", add: INSTALL_BLOG } };
    case "counter_other_address":
      return { title: "Счетчик заведен для другого адреса", text: `Код счетчика № ${s.values.counter_id} на сайте работает, ставить его еще раз не нужно. Но в Метрике счетчик относится к другому адресу, а посещений с ${s.host} по нему пока не видно. Поэтому в блог мы его не ставим и данные за готовые не считаем. Если сайт считает именно этот счетчик, добавьте в его настройках в Метрике адрес ${s.host}. Если нет, выберите другой.`, act: { kind: "to", label: "Выбрать другой счетчик", to: "/connect?step=metrika" } };
    case "close_repo_pr":
      if (n.lost && n.url && n.number !== undefined)
        return { title: "Закройте ненужный запрос в репозитории", text: "Наш запрос с кодом больше не нужен: код на сайте уже есть или ставится другим способом. Доступа к репозиторию у нас нет, поэтому закрыть запрос сами и увидеть, закрыт ли он, мы не можем. Откройте его и закройте без принятия: иначе счетчик может встать второй раз. Потом нажмите «Запрос закрыт».", act: { kind: "closed", label: "Запрос закрыт", number: n.number }, link: { label: "Открыть запрос", href: n.url } };
      return { title: "Закройте ненужный запрос в репозитории", text: "Наш запрос с кодом больше не нужен: код на сайте уже есть или ставится другим способом. Закрыть его сами мы не смогли. Если он еще открыт, закройте его без принятия: иначе счетчик может встать второй раз.", act: n.url ? { kind: "href", label: "Открыть запрос", href: n.url } : CHECK };
    case "approve_repo_pr":
      return { title: "Примите изменение в репозитории сайта", text: `Мы отправили запрос${n.adds?.length ? `, в нем ${n.adds.map((a) => (a === "counter" ? "счетчик" : "код подтверждения для Вебмастера")).join(" и ")}` : " с нашим кодом"}.${n.adds?.join() === "tag" ? " Второго счетчика в нем нет." : ""}${n.drops ? ` Прежний счетчик № ${n.drops} он убирает.` : ""} Проверьте его и примите: на сайт он попадет после вашей сборки.`, act: n.url ? { kind: "href", label: "Открыть запрос", href: n.url } : null };
    case "code_not_visible":
      return { title: "Код поставлен, но на сайте его не видно", text: "Чаще всего мешает кэш. Очистите кэш сайта и проверьте еще раз.", act: CHECK };
    default:
      return { title: "Настройка ждет вас", text: "Обновите страницу. Если надпись не исчезнет, напишите нам.", act: null };
  }
}

/** Карточка «Настройка сайта» на экране «Подключения»: сюда ведет следующий шаг из «Моих сайтов». */
export const SITE_SETUP_PATH = "/connect#site-setup";

/** Шаг настройки одной строкой: сводка «Мои сайты» и карточка клиента. Порядок и причину выбирает сервер (client_stage). */
const STEP_LINE: Record<string, string> = {
  check_account: "Подтвердите, что доступ дал клиент",
  expired: "Настройка остановилась, нажмите «Продолжить»",
  grant_counter_write: "Нет разрешения создать счетчик",
  grant_webmaster: "Нет разрешения работать с Вебмастером",
  write_consent: "Нужно разрешение клиента добавить счетчик и сайт",
  create_counter: "Счетчика Метрики нет, его нужно создать",
  counter_in_other_project: "Счетчик занят другим вашим сайтом",
  foreign_counter: "На сайте стоит чужой счетчик Метрики",
  counter_maybe: "На сайте может стоять чужой счетчик",
  counter_shared: "Сайт считает общий счетчик клиента",
  counter_failed: "Счетчик не создался",
  counter_no_access: "Счетчик больше не доступен",
  site_closed: "Сайт не открылся для проверки",
  webmaster_limit: "В Вебмастере достигнут предел числа сайтов",
  webmaster_other_code: "На сайте стоит другой код подтверждения",
  add_webmaster: "Сайта нет в Яндекс Вебмастере",
  install_code: "Счетчик на сайте не поставлен или не работает",
  install_plugin: "На сайте нет плагина Echo AI",
  allow_plugin: "Плагину на сайте не разрешены изменения",
  plugin_blocked: "Сайт не дает записать номера в плагин",
  plugin_other_values: "В плагине стоят другие номера",
  reconnect_wordpress: "Доступ к WordPress перестал работать",
  reconnect_repo: "Доступ к репозиторию перестал работать",
  close_repo_pr: "Закройте лишний запрос в репозитории",
  approve_repo_pr: "Запрос в репозитории сайта ждет принятия",
  code_not_visible: "Код поставлен, но на сайте его не видно",
  blog_old_counter: "В блоге остался прежний счетчик",
  counter_other_address: "Счетчик в Метрике заведен для другого адреса",
};
export const setupLine = (code: string | null | undefined): string => (code && Object.prototype.hasOwnProperty.call(STEP_LINE, code) ? STEP_LINE[code] : "Настройка сайта ждет вас");

/** Где вставить код: точные шаги под движок. Названия пунктов сверены со справкой Тильды и Яндекс Метрики 21.12.2026. */
export function codeSteps(channel: SiteSetupChannel): string[] {
  switch (channel) {
    case "tilda":
      return [
        "Откройте проект в Тильде, затем «Настройки сайта».",
        "В разделе «Вставка кода» найдите «HTML-код для вставки внутрь HEAD» и нажмите «Редактировать код». Если такого раздела нет, посмотрите в разделе «Еще».",
        "Вставьте код в конец, ничего не удаляя, и сохраните.",
        "Опубликуйте все страницы: без этого код на сайте не появится.",
      ];
    case "bitrix":
      return [
        "Откройте админку сайта, затем «Настройки», «Настройки продукта», «Сайты», «Шаблоны сайтов» и шаблон, который стоит на сайте.",
        "В тексте шаблона (файл header.php) найдите строку </head>.",
        "Вставьте код прямо перед ней и сохраните. Прежний текст не удаляйте.",
        "Очистите кэш сайта. Если не уверены, отправьте задание тому, кто ведет сайт: ошибка в шаблоне видна на всех страницах.",
      ];
    case "wordpress":
      return [
        "Откройте настройки темы и найдите поле для своего кода в шапке сайта (его называют «код в шапке» или «код в head»).",
        "Вставьте код в конец поля, прежний не удаляйте, и сохраните.",
        "Если такого поля нет, отправьте задание администратору сайта: он знает, где у вас вставляют код.",
        "Очистите кэш сайта, если на нем стоит плагин кэширования.",
      ];
    case "repo":
    case "static":
      return ["Откройте в исходниках сайта общий шаблон страниц: файл, где есть </head>.", "Вставьте код прямо перед </head>.", "Соберите и выложите сайт как обычно."];
    default:
      return ["Найдите в настройках сайта место для своего кода в шапке страниц (его называют «код в head»).", "Вставьте код и сохраните. Код должен попасть на все страницы.", "Если такого места нет, отправьте задание тому, кто ведет сайт."];
  }
}

/** Установка плагина. Доступ к сайту подключен: номера передаем сами, иначе человек вписывает их в те же поля. */
export function pluginSteps(connected: boolean): string[] {
  return [
    "Скачайте плагин. Распаковывать файл не нужно.",
    "В админке сайта откройте «Плагины», «Добавить», «Загрузить плагин», выберите файл и нажмите «Установить», затем «Активировать».",
    connected
      ? "Откройте «Настройки», «Echo AI Connect», в поле «Кому разрешить заполнять эти поля» выберите пользователя, доступ которого подключен в кабинете, и сохраните."
      : "Откройте «Настройки», «Echo AI Connect», впишите значения ниже и сохраните.",
  ];
}

const TAG_TITLE = "Добавьте на сайт код подтверждения Вебмастера";
const EMPTY_TAG = "На главной уже есть строка yandex-verification без кода: замените ее, второй такой строки быть не должно. ";
/** Причины, при которых готовый код счетчика не показываем: вставка на сайте уже есть, второй код даст дубль. */
const KEEP_COUNTER = ["inactive", "unread", "other_site", "site_unknown", "metrika_silent", "in_template", ...Object.keys(MAYBE_THERE)];
/** Другие причины, которые сами выдают строку Вебмастера. */
const CODE_NEEDS = ["webmaster_other_code", "install_plugin"];
/** Выбранный счетчик аккаунту не виден: его код никому не предлагаем, пока доступ не вернут. */
const noAccess = (s: SiteSetup): boolean => s.needs.some((n) => n.code === "counter_no_access");
/** Ставить ли еще счетчик. Нет: он работает или вставка уже есть. */
function counterMissing(s: SiteSetup): boolean {
  return !s.steps.code && !noAccess(s) && !s.needs.some((n) => n.code === "install_code" && KEEP_COUNTER.includes(n.reason ?? ""));
}

/** Просить ли строку Вебмастера. Счетчик не проверен (тег-менеджер, страница прочитана не вся): только если ее точно нет. */
function askTag(s: SiteSetup): boolean {
  if (s.steps.webmaster || !s.values.verification_tag) return false;
  const maybe = s.needs.find((n) => n.code === "install_code" && MAYBE_THERE[n.reason ?? ""]);
  return !maybe || maybe.tag === true || s.needs.some((n) => n.code !== "install_code" && CODE_NEEDS.includes(n.code));
}

/** Чего не хватает плагину: работающий счетчик и подтвержденный сайт второй раз вписывать нельзя, счетчик задвоится. */
export function pluginValues(s: SiteSetup): { rows: [string, string][]; keep: boolean } {
  const rows: [string, string][] = [];
  const counter = counterMissing(s);
  if (counter && s.values.counter_id) rows.push(["Номер счетчика Яндекс Метрики", s.values.counter_id]);
  if (!s.steps.webmaster && s.values.verification_code) rows.push(["Код подтверждения Яндекс Вебмастера", s.values.verification_code]);
  return { rows, keep: !counter };
}

/** Весь код одним куском: вставляется один раз. null: вставлять пока нечего. */
export function snippet(s: SiteSetup): string | null {
  const parts = [askTag(s) ? s.values.verification_tag : null, counterMissing(s) ? s.values.counter_code : null].filter((x): x is string => Boolean(x));
  return parts.length ? parts.join("\n") : null;
}

/** Задание разработчику или ИИ с готовыми значениями. null: вставлять пока нечего. */
export function developerTask(s: SiteSetup): string | null {
  const code = snippet(s);
  if (!code) return null;
  const metrika = counterMissing(s) && Boolean(s.values.counter_code);
  const tag = askTag(s);
  return [
    `Задание: поставить код на сайт ${s.site}`,
    "",
    "Вставь этот код один раз, перед </head>, так, чтобы он был на всех страницах сайта:",
    "",
    code,
    "",
    "Как сделать:",
    ...codeSteps(s.channel).map((x, i) => `${i + 1}. ${x}`),
    "",
    "Чего не делать:",
    "- не удаляй и не меняй другие счетчики, метатеги и настройки сайта;",
    ...(metrika ? [`- если счетчик Яндекс Метрики № ${s.values.counter_id} уже стоит на сайте, второй раз его не ставь;`] : []),
    ...(tag && s.needs.some((n) => n.empty_tag) ? ["- не оставляй на странице строку yandex-verification без кода: замени ее новой, двух таких строк быть не должно;"] : []),
    "- не проси у владельца пароли от Яндекса и Echo AI: для этой работы они не нужны.",
    "",
    "Как проверить:",
    ...(metrika ? [`- открой главную страницу и посмотри ее исходный код: в нем есть номер ${s.values.counter_id};`] : []),
    ...(tag ? [`- в исходном коде главной страницы есть строка ${s.values.verification_tag}.`] : []),
    "Сервис Echo AI увидит установку сам.",
  ].join("\n");
}

/** Общее согласие: предложенное сервером, кроме того, что человек отмечает отдельно. */
export const common = (s: SiteSetup): SiteSetupAction[] => s.offer.actions.filter((a) => !a.separate);

/** На что еще нет согласия (появился блог, доступ к WordPress или изменился текст): просим отдельно, само не включается. */
export function missingConsent(s: SiteSetup): SiteSetupAction[] {
  if (!s.consent) return [];
  return common(s).filter((a) => consentStale(s) || !s.consent!.actions.includes(a.code));
}

/** Текст действий с тех пор изменился: прежнее согласие в новую версию не переносится, список показываем заново. */
export const consentStale = (s: SiteSetup): boolean => s.consent !== null && s.consent.version !== s.offer.version;

/** Что отправляет кнопка: прежнее согласие и add, то есть ровно то, что написано у этой кнопки. Предложенное сервером, но не
 * показанное рядом, сюда не попадает: его разрешают отдельно (missingConsent). Новый счетчик поверх чужого и «это аккаунт
 * клиента» только по своей кнопке: иначе прежнее подтверждение ушло бы и для нового аккаунта. */
export function startActions(s: SiteSetup, add: string[]): string[] {
  const kept = s.consent && !consentStale(s) ? s.consent.actions.filter((a) => a !== COUNTER_NEW && a !== ACCOUNT_CHECKED) : [];
  return [...new Set([...kept, ...add])];
}

/** Состояние Яндекса из /api/me: сменилось, значит карточкам настройки пора перечитать себя. */
export function connectionMark(me: { connections?: Me["connections"] }): string {
  const y = me.connections?.find((c) => c.provider === "yandex");
  return `${y?.status}|${y?.delegated === true}`;
}

/** Настройку запустили или остановили на одной карточке экрана, другая перечитывает состояние. */
export type SetupCard = "setup" | "invite";
const SETUP_CHANGED = "echo:site-setup";
export const setupChanged = (from: SetupCard) => void window.dispatchEvent(new CustomEvent(SETUP_CHANGED, { detail: from }));
export function onSetupChanged(from: SetupCard, load: () => void): () => void {
  const listen = (e: Event) => { if ((e as CustomEvent).detail === from) load(); };
  window.addEventListener(SETUP_CHANGED, listen);
  return () => window.removeEventListener(SETUP_CHANGED, listen);
}

const ACTION: Record<string, string> = {
  counter_create: "Счетчик Яндекс Метрики создан",
  webmaster_add: "Сайт добавлен в Яндекс Вебмастер",
  install_blog: "Счетчик поставлен на блог",
  install_wordpress: "Номера переданы плагину на WordPress",
  install_repo: "Запрос с кодом отправлен в репозиторий сайта",
};
const ACTION_PLAN: Record<string, string> = {
  counter_create: "Создание счетчика Яндекс Метрики",
  webmaster_add: "Добавление сайта в Яндекс Вебмастер",
  install_blog: "Установка счетчика на блог",
  install_wordpress: "Передача номеров плагину на WordPress",
  install_repo: "Запрос с кодом в репозиторий сайта",
};
const OP_STATUS: Record<SiteSetupOp["status"], { label: string; tone?: Tone }> = {
  sent: { label: "Выполняется", tone: "accent" },
  unknown: { label: "Проверяем результат", tone: "warn" },
  done: { label: "Сделано", tone: "ok" },
  failed: { label: "Не сделано" },
  rolling_back: { label: "Отменяем", tone: "accent" },
  rolled_back: { label: "Отменено" },
};
const OP_ERROR: Record<string, string> = {
  changed_since: "После нас это место меняли. Чужие изменения мы не затираем.",
  undo_unavailable: "Отменить не получилось: сайт не ответил. Попробуйте еще раз.",
  plugin_silent: "Плагин не отвечает, а код на сайте остался. Удалите плагин Echo AI Connect в админке сайта и нажмите отмену еще раз.",
  no_access: "Отменить не получилось: доступа к сайту больше нет. Подключите его и повторите.",
  pr_closed: "Запрос закрыли без принятия, на сайт он не попал.",
  outdated: "Запрос больше не нужен: код изменился или ставится другим способом. Мы закрыли его сами.",
  not_created: "Счетчик в аккаунте не появился.",
  not_added: "Сайт в Вебмастере не появился.",
  not_applied: "Сайт не принял изменение, на нем все по-прежнему.",
  account_changed: "Подключен другой аккаунт Яндекса, прежний результат проверить нельзя.",
  forbidden: "Не хватило прав.",
};

export function opView(op: SiteSetupOp): { title: string; label: string; tone?: Tone; note: string | null } {
  const st = OP_STATUS[op.status];
  const note = op.undo_pull !== null ? `Чтобы убрать код с сайта, примите запрос № ${op.undo_pull} в репозитории.` : op.error && op.status !== "rolled_back" ? (OP_ERROR[op.error] ?? null) : null;
  return { title: (op.status === "done" ? ACTION : ACTION_PLAN)[op.action] ?? "Изменение", label: st.label, tone: st.tone, note };
}

/** Коротко о ходе: подпись у заголовка карточки. */
export function badge(s: SiteSetup): { label: string; tone?: Tone } {
  if (s.held) return { label: "Приостановлено" };
  if (s.status === "done" && s.yandex && !s.needs.length) return { label: "Готово", tone: "ok" };
  if (s.status === "expired") return { label: "Остановлено", tone: "warn" };
  if (s.status === "off") return { label: "Не запущено" };
  if (s.busy && s.status === "active") return { label: "Работаем", tone: "accent" };
  if (s.needs.some((n) => needText(n, s).act !== null)) return { label: "Нужен ваш шаг", tone: "warn" };
  // законченная настройка без доступа к Яндексу: ничего не настраиваем, ждем клиента по ссылке
  return s.status === "done" ? { label: "Ждем клиента", tone: "warn" } : { label: "Идет настройка", tone: "accent" };
}

const ERRORS: Record<string, string> = {
  consent_outdated: "Список действий изменился. Обновите страницу, прочитайте его и нажмите кнопку еще раз.",
  service_hold: "Обслуживание сайта остановлено, поэтому настройка недоступна. Напишите нам.",
  not_active: "Настройка сейчас не запущена.",
  owner_only: "Настройку запускает только владелец проекта. Обновите страницу.",
  wrong_state: "Это изменение уже отменено или еще выполняется. Обновите страницу.",
  not_last: "После этого изменения было более новое. Сначала отмените его.",
  not_undoable: "Счетчик и сайт в Вебмастере остаются в аккаунте Яндекса: удалить их может только его владелец.",
  not_found: "Этой записи нет. Обновите страницу.",
  busy: "Сейчас мы уже работаем с сайтом. Повторите через минуту.",
};
export function setupErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "rate_limited") return `Только что проверяли. Повторите через ${waitText(e.data.retry_after ?? 30)}.`;
    if (e.code === "site_changed" && e.status === 409) return "Адрес сайта с тех пор сменился, доступа к прежнему сайту у нас нет.";
    if (ERRORS[e.code]) return ERRORS[e.code];
  }
  return errorText(e);
}
