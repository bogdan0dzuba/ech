// Провайдеры домена: где клиент добавляет запись для блога (Issue #498). Данные, а не логика экрана.
// Источник: исследование ChatGPT для #498 от 15.12.2026 по открытым справкам провайдеров. Кабинеты провайдеров не открывались,
// записи на живых доменах не проверялись: названия пунктов взяты из справок и могут отличаться у клиента.
// Дата сверки: 15.12.2026 (CHECKED_ON). Что не подтверждено, помечено полем `unconfirmed` и не выдается за проверенное.
// Запрещено в этом файле и в экранах: просить пароли и ключи, писать запись автоматически, менять серверы имен,
// трогать корень домена и почту.
import type { ProbeDomain } from "./api/types";

export const CHECKED_ON = "15.12.2026";

export type ProviderId = Exclude<ProbeDomain["provider"], "unknown" | "no_data">;

export const PROVIDER_IDS: readonly ProviderId[] = ["beget", "timeweb", "regru", "regru_hosting", "selectel", "nic_ru", "yandex360", "cloudflare"];

export const isProviderId = (x: string): x is ProviderId => (PROVIDER_IDS as readonly string[]).includes(x);

export interface HelpLink {
  title: string;
  url: string;
}

/** Один вариант кабинета: у Timeweb их два (хостинг и облако), у остальных один. */
export interface ProviderVariant {
  id: string;
  label: string;
  /** Короткие шаги. Пусто: путь не подтвержден (см. unconfirmed). Значения полей задает {v}, см. resolveStep. */
  steps: string[];
  help: HelpLink[];
}

export interface ProviderInfo {
  id: ProviderId;
  /** Название для клиента. */
  name: string;
  variants: ProviderVariant[];
  /** Если задан, вариант клиент выбирает сам: по серверам имен их не отличить. */
  choice?: string;
  /** Чего не делать в этой панели. */
  cautions: string[];
  /** Что в инструкции не подтверждено: показывается клиенту прямо. */
  unconfirmed?: string;
}

/**
 * Шаги пишутся один раз; место, где называются значения записи, помечено {v}. В полном режиме (карточка блога, записи уже
 * показаны в ее шаге 2) это «берите из шага 2», в обзорном (карточка «Что мы нашли», записей еще нет) это «покажет кабинет на шаге блога».
 * Шагов «вернитесь в кабинет» в данных нет: их добавляет экран, где есть куда возвращаться.
 */
export const VALUES_PLACEHOLDER = "{v}";
export const VALUES_FULL = "берите из шага 2 ниже";
export const VALUES_PREVIEW = "покажет кабинет Echo AI на шаге блога";
/** Метка {each}: «каждая запись»; записей бывает две (A и TXT) или одна (CNAME), при одной повтор убирает resolveSteps. */
export const EACH_PLACEHOLDER = "{each}";
export const EACH_FULL = "каждой записи из шага 2 (имена у них разные)";
export const EACH_PREVIEW = "каждой записи, которую покажет кабинет";
export const resolveStep = (step: string, mode: "full" | "preview") =>
  step
    .replace(VALUES_PLACEHOLDER, mode === "full" ? VALUES_FULL : VALUES_PREVIEW)
    .replace(EACH_PLACEHOLDER, mode === "full" ? EACH_FULL : EACH_PREVIEW);
/** Шаги варианта. count: сколько записей в шаге 2; запись одна, повторять нечего (№1206, замечание 58). */
export const resolveSteps = (steps: string[], mode: "full" | "preview", count?: number) =>
  (mode === "full" && count === 1
    ? steps.map((s) => s.replace(` и повторите для ${EACH_PLACEHOLDER}`, "")).filter((s) => !s.includes(EACH_PLACEHOLDER))
    : steps
  ).map((s) => resolveStep(s, mode));

/** Вступление полного режима: сколько записей в шаге 2 карточки блога. count неизвестен: без числа, через «каждую запись». */
export function recordsIntro(count: number | undefined): string {
  if (count === 2) return "Нужны две записи (имена у них разные), значения берите из шага 2. Действия ниже повторите для каждой записи.";
  if (count === 1) return "Нужна одна запись, значения берите из шага 2.";
  return "Добавьте каждую запись из шага 2: значения берите оттуда, имена у записей могут быть разные.";
}

const GENERIC_ADD = "Добавьте запись и заполните ее поля. Значения {v}.";

/** Есть ли у провайдера хотя бы один вариант с шагами (у RU-CENTER и REG.RU хостинга пути не подтверждены). */
export const providerHasSteps = (id: ProviderId) => PROVIDERS[id].variants.some((v) => v.steps.length > 0);

export const PROVIDERS: Record<ProviderId, ProviderInfo> = {
  beget: {
    id: "beget",
    name: "Beget",
    variants: [
      {
        id: "default",
        label: "Beget",
        steps: [
          "В панели Beget откройте раздел «DNS» и выберите ваш домен.",
          "Для имени записи нужна своя подзона. Если ее в списке нет, добавьте ее.",
          "Откройте эту подзону для редактирования. " + GENERIC_ADD,
          "Повторите два предыдущих шага для {each}.",
          "Примените изменения.",
        ],
        help: [{ title: "Справка Beget: управление записями домена", url: "https://beget.com/ru/kb/manual/dns" }],
      },
    ],
    cautions: ["Не нажимайте восстановление записей по умолчанию: оно меняет записи сайта и почты."],
  },
  timeweb: {
    id: "timeweb",
    name: "Timeweb",
    choice: "Где у вас кабинет Timeweb? По настройкам домена хостинг и облако не отличить, подскажите сами.",
    variants: [
      {
        id: "hosting",
        label: "Хостинг Timeweb",
        steps: [
          "В кабинете откройте «Домены и SSL», затем «Мои домены» и нужный домен.",
          "Откройте «Редактор DNS» и выберите поддомен из имени записи.",
          "Нажмите «Добавить запись» и заполните поля. Значения {v}.",
          "Нажмите «Сохранить» и повторите для {each}.",
        ],
        help: [
          { title: "Справка Timeweb: запись-псевдоним", url: "https://timeweb.com/ru/docs/domeny/resursnye-zapisi-domena-dns-zapisi/nastrojka-dns-zapisej/cname/" },
          { title: "Справка Timeweb: текстовая запись", url: "https://timeweb.com/ru/docs/domeny/resursnye-zapisi-domena-dns-zapisi/nastrojka-dns-zapisej/txt/" },
        ],
      },
      {
        id: "cloud",
        label: "Облако Timeweb Cloud",
        steps: [
          "В кабинете откройте «Домены и SSL» и выберите нужный домен.",
          "Откройте раздел «DNS». " + GENERIC_ADD,
          "Сохраните запись.",
        ],
        help: [{ title: "Справка Timeweb Cloud: управление записями", url: "https://timeweb.cloud/docs/domains/dns-records-management" }],
      },
    ],
    cautions: ["Существующие записи не удаляйте. Если у этого имени уже есть другая запись, напишите нам: запись-псевдоним несовместима с другими записями того же имени."],
  },
  regru: {
    id: "regru",
    name: "REG.RU",
    variants: [
      {
        id: "default",
        label: "REG.RU",
        steps: [
          "В личном кабинете REG.RU откройте ваш домен и выберите «Управление зоной».",
          "Нажмите «Добавить запись».",
          "Заполните поля: имя поддомена (например blog), тип и значение. Значения {v}.",
          "Нажмите «Готово».",
        ],
        help: [
          {
            title: "Справка REG.RU: записи в личном кабинете",
            url: "https://help.reg.ru/support/dns-servery-i-nastroyka-zony/nastroyka-resursnykh-zapisey-dns/nastroyka-resursnykh-zapisey-v-lichnom-kabinete",
          },
        ],
      },
    ],
    cautions: ["Серверы имен домена не меняйте: нужна только новая запись."],
  },
  regru_hosting: {
    id: "regru_hosting",
    name: "REG.RU, хостинг",
    variants: [
      {
        id: "default",
        label: "Хостинг REG.RU",
        steps: [],
        help: [
          {
            title: "Справка REG.RU: записи на хостинге",
            url: "https://help.reg.ru/support/dns-servery-i-nastroyka-zony/nastroyka-resursnykh-zapisey-dns/nastroyka-resursnykh-zapisey-na-hostinge",
          },
        ],
      },
    ],
    cautions: ["Не смешивайте с личным кабинетом домена REG.RU: у хостинга своя панель."],
    unconfirmed:
      "Серверы имен вашего домена принадлежат хостингу REG.RU, поэтому записи добавляются в панели хостинга, а не в личном кабинете домена. Короткий путь в этой панели нам неизвестен: откройте справку REG.RU по ссылке ниже или напишите нам.",
  },
  selectel: {
    id: "selectel",
    name: "Selectel",
    variants: [
      {
        id: "default",
        label: "Selectel",
        steps: [
          "В панели Selectel откройте «Продукты», затем «DNS-хостинг» и «Доменные зоны».",
          "Выберите нужную зону (ваш домен) и нажмите «Добавить».",
          "Заполните поля: имя поддомена (первая часть адреса), тип и значение. Значения {v}. Время жизни оставьте по умолчанию.",
          "Нажмите «Добавить».",
        ],
        help: [{ title: "Справка Selectel: добавление записи", url: "https://docs.selectel.ru/dns-hosting/records/add-record/" }],
      },
    ],
    cautions: ["Если у имени текстовой записи уже есть значения, добавьте новое значение к ним, а не заменяйте."],
  },
  nic_ru: {
    id: "nic_ru",
    name: "RU-CENTER",
    variants: [
      {
        id: "default",
        label: "RU-CENTER",
        steps: [],
        help: [{ title: "Справка RU-CENTER: записи на VDS-хостинге", url: "https://www.nic.ru/help/nastrojka-resursnyh-zapisej-na-vds-hostinge_11468.html" }],
      },
    ],
    cautions: [],
    unconfirmed:
      "Если у вас VDS-хостинг, справка RU-CENTER описывает такой путь: «Управление DNS», ваш домен, «Управлять DNS записями», «Создать запись». Для DNS-хостинга RU-CENTER пути у нас нет: откройте справку или напишите нам, подскажем.",
  },
  yandex360: {
    id: "yandex360",
    name: "Яндекс 360",
    variants: [
      {
        id: "default",
        label: "Яндекс 360",
        steps: [
          "В кабинете организации Яндекс 360 откройте «Общие настройки», затем «Домены».",
          "Выберите ваш домен и нажмите «Управлять DNS-записями».",
          "Добавьте запись и заполните ее поля. Значения {v}.",
          "Сохраните запись.",
        ],
        help: [{ title: "Справка Яндекс 360: записи домена", url: "https://www.yandex.ru/support/yandex-360/business/admin/ru/domains/dns/" }],
      },
    ],
    cautions: ["Записи почты и сайта, которые уже есть, не меняйте и не удаляйте."],
    unconfirmed: "Как выглядит форма добавления записи, открытая справка не показывает: ориентируйтесь на названия полей записи.",
  },
  cloudflare: {
    id: "cloudflare",
    name: "Cloudflare",
    variants: [
      {
        id: "default",
        label: "Cloudflare",
        steps: [
          "В панели Cloudflare выберите ваш домен и откройте «DNS», затем «Records».",
          "Нажмите «Add record».",
          "Заполните поля Type, Name и Target (или Content). Значения {v}.",
          "Режим прокси выключите: оставьте «только DNS» (серое облако, DNS only).",
          "Нажмите «Save».",
        ],
        help: [{ title: "Справка Cloudflare: добавление записи", url: "https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/" }],
      },
    ],
    cautions: [],
  },
};

/** Предупреждение для старых серверов имен Selectel. Дата из документации Selectel (исследование #498, 15.12.2026), мы ее не проверяли. */
export const SELECTEL_LEGACY_WARNING = "По документации Selectel старые серверы должны были прекратить работу с 01.12.2026, проверьте, у кого сейчас домен.";
/** Справка Selectel о переходе на новые серверы имен: единственная ссылка при legacy. */
export const SELECTEL_LEGACY_HELP: HelpLink = { title: "Справка Selectel: серверы имен и переход", url: "https://docs.selectel.ru/dns-hosting/about-dns/" };

export const UNKNOWN_PROVIDER_TITLE = "Не определили, у кого настроен ваш домен";
/** Не отправляем к месту покупки: серверы имен часто принадлежат хостингу, а не продавцу домена (исследование #498). */
export const UNKNOWN_PROVIDER_QUESTION = "Кто управляет настройками домена?";
export const UNKNOWN_PROVIDER_HINT = "Это может быть не тот, у кого домен куплен: например, хостинг сайта или студия, которая его делала.";
export const NO_DATA_PROVIDER_TITLE = "Не удалось проверить";
