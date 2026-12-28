import type { GoogleSiteAdd } from "./api/types";
import { ApiRequestError } from "./api/types";
import { googleErrorText } from "./errors";
import { codeSteps } from "./siteSetup";

/** Что показать в карточке «Сайт в Google» (Issue #357). plugin: рядом ссылка на плагин; code: рядом готовый код. */
export interface AddText {
  title: string;
  text: string;
  /** Ждем человека: значок «Нужны вы». Иначе работаем сами. */
  you: boolean;
}

const OWN: AddText = { title: "Добавляем сайт в Google", text: "Берем код подтверждения, ставим его на сайт и просим Google проверить. Обычно это занимает несколько минут. Делать ничего не нужно.", you: false };

const NEEDS: Record<string, AddText> = {
  check_account: { title: "Проверьте, чей это аккаунт Google", text: "Доступ дан по ссылке, а прав на весь этот сайт в аккаунте Google не видно. Подтвержденный сайт будет принадлежать этому аккаунту. Спросите клиента: он сам давал доступ и это его аккаунт?", you: true },
  waiting: { title: "Ждем, пока Google увидит код", text: "Код на сайте стоит. Если на сайте есть кэш, Google увидит его не сразу. Проверяем сами.", you: false },
  restart: { title: "Нужно продолжить", text: "Добавление начал сотрудник, который больше не ведет этот проект. Нажмите «Проверить сейчас», и продолжим.", you: true },
  code_not_visible: { title: "Google не видит код на сайте", text: "Код в плагине стоит, но на страницах его не видно. Очистите кэш сайта или вставьте код вручную.", you: true },
  install_code: { title: "Поставьте код Google на сайт", text: "Google просит подтвердить, что сайт ваш. Вставьте на сайт одну невидимую строку, дальше сделаем сами.", you: true },
  install_plugin: { title: "Нужен плагин Echo AI Connect", text: "Подключите сайт на WordPress и поставьте наш плагин в карточке «Настройка сайта»: тогда код Google поставим сами. Или вставьте его вручную.", you: true },
  allow_plugin: { title: "Разрешите плагину менять настройки", text: "В админке сайта откройте «Настройки», «Echo AI Connect» и выберите пользователя, доступ которого подключен в кабинете. Или вставьте код вручную.", you: true },
  plugin_other_value: { title: "На сайте стоит другой код Google", text: "В плагине Echo AI Connect уже записан другой код подтверждения: другого аккаунта Google или прежнего подключения. Мы его не трогаем. Уберите его, если он не нужен, или вставьте наш код рядом: таких строк может быть несколько.", you: true },
  plugin_blocked: { title: "Сайт не пускает нас записать код", text: "Плагин отвечает отказом. Вставьте код вручную, дальше сделаем сами.", you: true },
  reconnect_wordpress: { title: "Доступ к WordPress не работает", text: "Подключите WordPress заново, и код Google поставим сами. Или вставьте его вручную.", you: true },
  refused: { title: "Google отказал", text: "Google не разрешил добавить сайт с этого аккаунта. Пробуем еще раз сами. Если не поможет, подключите другой аккаунт Google.", you: false },
  app: { title: "Ждем, пока починим у себя", text: "Добавление сайта в Google сейчас недоступно на нашей стороне. От вас ничего не нужно, повторим сами.", you: false },
  too_many: { title: "В аккаунте Google слишком много сайтов", text: "Мы видим не все сайты и не знаем, есть ли среди них этот. Подключите аккаунт Google, где сайтов меньше.", you: true },
  reconnect: { title: "Доступ к Google перестал работать", text: "Дайте его заново, и продолжим.", you: true },
};

export function addText(a: GoogleSiteAdd): AddText {
  if (a.status === "expired") return { title: "Сайт в Google не подтвержден", text: "За 30 дней подтвердить сайт не удалось, и мы перестали проверять. Нажмите «Продолжить», когда будете готовы.", you: true };
  if (a.need === "grant")
    return a.by_link
      ? { title: "Нужно разрешение добавить сайт в Google", text: "Если этого сайта в Search Console нет, мы можем добавить его сами, но клиент такого доступа не давал. Отключите Google в «Настройках» и отправьте клиенту новую ссылку.", you: true }
      : { title: "Нужно разрешение добавить сайт в Google", text: "Если этого сайта в вашем Search Console нет, мы добавим его сами. Для этого подключите Google заново.", you: true };
  if (a.status === "off") return { title: "Сайт в Google не выбран", text: "Нажмите «Добавить»: найдем его в Search Console, а если его там нет, добавим сами.", you: true };
  return (a.need && Object.prototype.hasOwnProperty.call(NEEDS, a.need) && NEEDS[a.need]) || OWN;
}

export const pluginNeed = (need: string | null): boolean => need === "install_plugin" || need === "allow_plugin";

/** Задание тому, кто ведет сайт. */
export function addTask(a: GoogleSiteAdd): string {
  return [`Поставить код на сайт ${a.site ?? ""}`.trim() + ".", "", a.tag, "", ...codeSteps(a.channel).map((s, i) => `${i + 1}. ${s}`), "", "Другие коды и настройки сайта не менять."].join("\n");
}

const ERRORS: Record<string, string> = {
  rate_limited: "Только что проверяли. Повторите через полминуты.",
  not_available: "Сейчас добавить сайт нельзя: проверьте, что Google подключен. Обновите страницу.",
  connection_changed: "Пока экран был открыт, доступ к Google изменился. Проверьте карточку еще раз.",
  service_hold: "Обслуживание сайта остановлено, поэтому сейчас мы ничего не меняем.",
  restore_hold: "Мы восстанавливаем базу и пока ничего не пишем на сайты. Повторите позже.",
};
export function addErrorText(e: unknown): string {
  return e instanceof ApiRequestError && Object.prototype.hasOwnProperty.call(ERRORS, e.code) ? ERRORS[e.code] : googleErrorText(e);
}
