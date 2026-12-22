import type { Engine } from "./api/types";

// Идентификаторы инструкций = имена файлов в src/guides/*.md (docs/CABINET.md, раздел 5; пишет задача «инструкции»).
export const GUIDE = {
  yandexLogin: "yandex-login",
  metrikaFind: "metrika-find-counter",
  metrikaCreate: "metrika-create-counter",
  metrikaInstall: "metrika-install-code",
  webmasterVerify: "webmaster-verify",
  foreignAccount: "foreign-account",
  wordpress: "wordpress",
  tilda: "tilda",
  bitrix: "bitrix",
  blogSubdomain: "blog-subdomain",
  neverShare: "never-share",
} as const;

/** Ссылка на инструкцию. counter: номер счетчика, о котором речь (только цифры), подставляется в текст инструкции. site: имя сайта,
 * о котором этот номер: у другого сайта инструкция его не возьмет. */
export const guideUrl = (id: string, opts: { counter?: string | null; site?: string } = {}) =>
  `/guides/${id}${opts.counter && /^[0-9]{1,16}$/.test(opts.counter) ? `?counter=${opts.counter}${opts.site ? `&site=${encodeURIComponent(opts.site)}` : ""}` : ""}`;

export const ENGINE_LABEL: Record<Engine, string> = {
  wordpress: "WordPress",
  tilda: "Тильда",
  bitrix: "Битрикс",
  other: "Другое",
  unknown: "Не знаю",
  static: "Сайт из репозитория GitHub",
};

/** Инструкция доступа под движок сайта. Для «другого» это общий блог на поддомене (Issue #105); для «не знаю» инструкции нет: клиент пишет нам. */
export function accessGuideFor(engine: Engine): string | null {
  switch (engine) {
    case "wordpress":
      return GUIDE.wordpress;
    case "tilda":
      return GUIDE.tilda;
    case "bitrix":
      return GUIDE.bitrix;
    case "other":
      return GUIDE.blogSubdomain;
    default:
      return null;
  }
}
