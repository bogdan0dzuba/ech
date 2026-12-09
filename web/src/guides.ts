import type { Engine } from "./api/types";

// Идентификаторы инструкций = имена файлов в src/guides/*.md (docs/CABINET.md, раздел 5; пишет задача «инструкции»).
export const GUIDE = {
  yandexLogin: "yandex-login",
  metrikaFind: "metrika-find-counter",
  metrikaCreate: "metrika-create-counter",
  webmasterVerify: "webmaster-verify",
  foreignAccount: "foreign-account",
  wordpress: "wordpress",
  tilda: "tilda",
  bitrix: "bitrix",
  neverShare: "never-share",
} as const;

export const guideUrl = (id: string) => `/guides/${id}`;

export const ENGINE_LABEL: Record<Engine, string> = {
  wordpress: "WordPress",
  tilda: "Тильда",
  bitrix: "Битрикс",
  other: "Другое",
  unknown: "Не знаю",
};

/** Инструкция доступа под движок сайта. Для «другого» и «не знаю» инструкции нет: клиент пишет нам. */
export function accessGuideFor(engine: Engine): string | null {
  switch (engine) {
    case "wordpress":
      return GUIDE.wordpress;
    case "tilda":
      return GUIDE.tilda;
    case "bitrix":
      return GUIDE.bitrix;
    default:
      return null;
  }
}
